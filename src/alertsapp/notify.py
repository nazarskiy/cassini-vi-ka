"""SSE broadcasting and best-effort Slack notification."""

import asyncio
import html
import json
import logging
from typing import AsyncIterator, Awaitable, Callable

import httpx

from .models import Alert
from .storage import AlertStore

logger = logging.getLogger(__name__)
KEEPALIVE_S = 15.0


class AlertBroker:
    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[Alert]] = set()

    def subscribe(self) -> asyncio.Queue[Alert]:
        queue: asyncio.Queue[Alert] = asyncio.Queue(maxsize=100)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, q: asyncio.Queue[Alert]) -> None:
        self._queues.discard(q)

    def publish(self, alert: Alert) -> None:
        for queue in tuple(self._queues):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(alert)
            except asyncio.QueueFull:
                pass


def _frame(alert: Alert) -> str:
    payload = json.dumps(alert.model_dump(mode="json"), separators=(",", ":"))
    return f"id: {alert.id}\nevent: alert\ndata: {payload}\n\n"


async def sse_frames(
    broker: AlertBroker,
    alerts: AlertStore,
    *,
    last_event_id: str | None,
    keepalive_s: float = KEEPALIVE_S,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    queue = broker.subscribe()
    emitted: set[str] = set()
    try:
        yield "retry: 3000\n\n"
        replay = alerts.newer_than(last_event_id, 101) if last_event_id else []
        if last_event_id:
            # Include every alert in Last-Event-ID's timestamp bucket.
            bucket = last_event_id[4:14]
            replay = [item for item in alerts.list(limit=2000)[0]
                      if item.id[4:14] >= bucket]
            replay.sort(key=lambda item: item.id)
            if len(replay) > 100:
                replay = replay[:100]
        for alert in replay:
            emitted.add(alert.id)
            yield _frame(alert)
        while True:
            try:
                alert = await asyncio.wait_for(queue.get(), timeout=keepalive_s)
            except asyncio.TimeoutError:
                if is_disconnected and await is_disconnected():
                    break
                yield ": keepalive\n\n"
                continue
            if alert.id not in emitted:
                yield _frame(alert)
    finally:
        broker.unsubscribe(queue)


def format_alert_line(alert: Alert) -> str:
    event = alert.event
    summary = str(event.get("summary", ""))
    summary = html.escape(summary, quote=False).replace("\n", " ").replace("\r", " ")
    score = float(event.get("score", 0.0))
    confidence = float(event.get("confidence", 0.0))
    line = f"[{alert.rule_name}] {summary} (score {score:.2f}, confidence {confidence:.2f})"
    return line[:300]


class SlackNotifier:
    def __init__(
        self,
        webhook_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        self._url = webhook_url
        self._client = client or httpx.AsyncClient(timeout=timeout_s, follow_redirects=False)
        self._owns_client = client is None
        self._tasks: set[asyncio.Task[None]] = set()

    def __repr__(self) -> str:
        return "SlackNotifier()"

    def schedule(self, alert: Alert) -> None:
        task = asyncio.create_task(self._send(alert))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, alert: Alert) -> None:
        for attempt in range(2):
            try:
                response = await self._client.post(self._url, json={"text": format_alert_line(alert)})
                if response.status_code >= 500:
                    raise httpx.HTTPStatusError("Slack server error", request=response.request, response=response)
                response.raise_for_status()
                return
            except Exception:
                if attempt == 0:
                    await asyncio.sleep(1)
                else:
                    logger.warning("Slack notification failed for alert %s", alert.id)

    async def aclose(self) -> None:
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        if self._owns_client:
            await self._client.aclose()
