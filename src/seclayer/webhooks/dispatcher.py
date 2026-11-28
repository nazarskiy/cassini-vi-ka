"""Signed, retried webhook delivery on one background event loop."""

import asyncio
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
from ulid import ULID

from seclayer.models import Event, utcnow
from seclayer.webhooks.deliverylog import DeliveryLog, DeliveryRecord, Outcome
from seclayer.webhooks.signing import sign
from seclayer.webhooks.subscriptions import StoredSubscription, SubscriptionStore

logger = logging.getLogger(__name__)

RETRY_DELAYS_S: tuple[float, ...] = (1.0, 4.0, 16.0)  # 3 retries -> 4 attempts in total
CONNECT_TIMEOUT_S: float = 3.0
READ_TIMEOUT_S: float = 5.0
WRITE_TIMEOUT_S: float = 5.0
POOL_TIMEOUT_S: float = 2.0
ATTEMPT_DEADLINE_S: float = 10.0  # hard cap per attempt (wait_for around the whole request)
MAX_CONCURRENT_ATTEMPTS: int = 8
MAX_RESPONSE_BYTES_READ: int = 1024
USER_AGENT: str = "seclayer-webhooks/0.1"


EventListener = Callable[[Sequence[Event]], None]


@dataclass(frozen=True)
class RetryPolicy:
    delays_s: tuple[float, ...] = RETRY_DELAYS_S

    @property
    def max_attempts(self) -> int:
        return len(self.delays_s) + 1


class WebhookDispatcher:
    def __init__(
        self,
        subscriptions: SubscriptionStore,
        log_dir: Path,
        *,
        policy: RetryPolicy = RetryPolicy(),
        sleep: Callable[[float], Awaitable[None]] | None = None,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._subs = subscriptions
        self._log = DeliveryLog(Path(log_dir))
        self._policy = policy
        self._sleep = sleep
        self._now = now
        self._loop = asyncio.new_event_loop()  # caller side, so run_coroutine_threadsafe works at once
        self._start_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stopping = False  # guarded by _start_lock: no thread may start after close
        self._cond = threading.Condition()
        self._pending = 0
        self._closed = False
        self._client: httpx.AsyncClient | None = None  # loop thread only
        self._sem: asyncio.Semaphore | None = None  # loop thread only
        self._listeners: list[EventListener] = []  # replaced, never mutated in place

    # ---- public API --------------------------------------------------
    @property
    def pending(self) -> int:
        with self._cond:
            return self._pending

    def add_listener(self, listener: EventListener) -> None:
        """Register a callback run for every non-empty dispatch (must not block; exceptions are logged)."""
        with self._cond:
            self._listeners = [*self._listeners, listener]

    def dispatch(self, events: Sequence[Event]) -> int:
        """Match + schedule. Non-blocking, thread-safe, never raises. Returns deliveries scheduled."""
        try:
            if events:
                for fn in tuple(self._listeners):
                    try:
                        fn(events)
                    except Exception:
                        logger.exception("event listener failed")
            scheduled = 0
            snapshot = self._subs.snapshot()
            for event in events:
                for sub in snapshot:
                    try:
                        if not sub.filter.matches(event):
                            continue
                    except Exception:
                        logger.exception("webhook filter matching failed for subscription %s", sub.id)
                        continue
                    if self._schedule(sub, event):
                        scheduled += 1
            return scheduled
        except Exception:
            logger.exception("webhook dispatch failed")
            return 0

    def drain(self, timeout_s: float = 5.0) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._pending == 0, timeout=timeout_s)

    def close(self, drain_timeout_s: float = 5.0) -> None:
        with self._cond:
            if self._closed:
                return  # idempotent
            self._closed = True  # a racing dispatch either got pending += 1 in before, or is dropped
        self.drain(drain_timeout_s)
        with self._start_lock:
            self._stopping = True
            thread = self._thread
        if thread is not None:
            cancelled = 0
            try:
                cancelled = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(timeout=5.0)
            except Exception:
                logger.exception("webhook dispatcher shutdown failed")
            if cancelled:
                logger.warning("webhook dispatcher closed with %d cancelled deliveries", cancelled)
            self._loop.call_soon_threadsafe(self._loop.stop)  # only after the cancel-all has finished
            thread.join(5.0)
        if thread is None or not thread.is_alive():
            self._loop.close()

    # ---- scheduling --------------------------------------------------
    def _record(self, **fields) -> None:
        self._log.write(DeliveryRecord(ts=self._now(), **fields))

    def _dropped(self, delivery_id: str, sub: StoredSubscription, event: Event, reason: str) -> None:
        self._record(delivery_id=delivery_id, subscription_id=sub.id, event_id=event.id, attempt=0,
                     outcome=Outcome.dropped, error=reason)

    def _ensure_started(self) -> bool:
        with self._start_lock:
            if self._stopping:
                return False
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._loop.run_forever, name="webhook-dispatcher", daemon=True
                )
                self._thread.start()
            return True

    def _schedule(self, sub: StoredSubscription, event: Event) -> bool:
        delivery_id = "dlv_" + str(ULID())
        with self._cond:
            if self._closed:
                dropped = True
            else:
                dropped = False
                self._pending += 1
        if dropped:
            self._dropped(delivery_id, sub, event, "closed")
            return False
        try:
            if not self._ensure_started():
                raise RuntimeError("dispatcher is stopping")
            asyncio.run_coroutine_threadsafe(self._run(sub, event, delivery_id), self._loop)
        except Exception:
            logger.exception("could not schedule webhook delivery for subscription %s", sub.id)
            with self._cond:
                self._pending -= 1
                self._cond.notify_all()
            self._dropped(delivery_id, sub, event, "scheduling_failed")
            return False
        return True

    # ---- loop thread -------------------------------------------------
    async def _shutdown(self) -> int:
        me = asyncio.current_task()
        tasks = [t for t in asyncio.all_tasks() if t is not me]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        return len(tasks)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S,
                                      write=WRITE_TIMEOUT_S, pool=POOL_TIMEOUT_S),
                follow_redirects=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                headers={"User-Agent": USER_AGENT},
            )
        return self._client

    async def _run(self, sub: StoredSubscription, event: Event, delivery_id: str) -> None:
        state = {"attempt": 1}
        try:
            await self._deliver(sub, event, delivery_id, state)
        except Exception:
            logger.exception("webhook delivery %s crashed", delivery_id)
            self._record(delivery_id=delivery_id, subscription_id=sub.id, event_id=event.id,
                         attempt=state["attempt"], outcome=Outcome.gave_up, error="internal")
        finally:  # also on cancellation: pending can never leak
            with self._cond:
                self._pending -= 1
                self._cond.notify_all()

    async def _post(self, client: httpx.AsyncClient, url: str, body: bytes, headers: dict[str, str]) -> int:
        async with client.stream("POST", url, content=body, headers=headers) as resp:
            status = resp.status_code
            read = 0
            try:
                async for chunk in resp.aiter_bytes():  # only to release the connection
                    read += len(chunk)
                    if read >= MAX_RESPONSE_BYTES_READ:
                        break
            except httpx.HTTPError:
                pass  # the status line was already received
            return status

    async def _attempt(self, url: str, body: bytes, headers: dict[str, str]) -> tuple[int | None, str | None]:
        """One HTTP attempt: (status, None) or (None, short error code)."""
        client = await self._get_client()
        if self._sem is None:
            self._sem = asyncio.Semaphore(MAX_CONCURRENT_ATTEMPTS)
        async with self._sem:  # held only during the request, never during a retry sleep
            try:
                return await asyncio.wait_for(self._post(client, url, body, headers), ATTEMPT_DEADLINE_S), None
            except TimeoutError:
                return None, "deadline"
            except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
                return None, type(exc).__name__

    async def _deliver(self, sub: StoredSubscription, event: Event, delivery_id: str, state: dict) -> None:
        body_obj = {"subscription_id": sub.id, "delivery_id": delivery_id, "event": event.model_dump(mode="json")}
        body = json.dumps(body_obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        signature = sign(sub.secret, body)
        policy = self._policy
        common = dict(delivery_id=delivery_id, subscription_id=sub.id, event_id=event.id)
        for attempt in range(1, policy.max_attempts + 1):
            state["attempt"] = attempt
            if self._subs.get(sub.id) is None:  # deleted meanwhile
                self._record(**common, attempt=attempt, outcome=Outcome.cancelled)
                return
            headers = {
                "Content-Type": "application/json",
                "X-Signature": signature,
                "X-Delivery-Id": delivery_id,
                "X-Attempt": str(attempt),
                "User-Agent": USER_AGENT,
            }
            started = time.monotonic()
            status, error = await self._attempt(sub.url, body, headers)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if status is not None and 200 <= status < 300:
                self._record(**common, attempt=attempt, outcome=Outcome.delivered,
                             http_status=status, elapsed_ms=elapsed_ms)
                return
            error = error or f"http_{status}"
            if attempt == policy.max_attempts:
                self._record(**common, attempt=attempt, outcome=Outcome.gave_up,
                             http_status=status, error=error, elapsed_ms=elapsed_ms)
                return
            delay = policy.delays_s[attempt - 1]
            self._record(**common, attempt=attempt, outcome=Outcome.will_retry, http_status=status,
                         error=error, elapsed_ms=elapsed_ms, retry_in_s=delay)
            await (self._sleep or asyncio.sleep)(delay)
