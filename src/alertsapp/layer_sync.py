"""Subscription ownership and resilient event backfill."""

import asyncio
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .engine import AlertEngine
from .layer_client import LayerClient, LayerError
from .settings import AlertsSettings
from .storage import StateStore, StoreError, SubscriptionFile, normalize_layer_base_url

logger = logging.getLogger(__name__)
SUBSCRIPTION_FILTER = {"type": ["airport_disruption", "watchlist_flight", "watchlist_vessel"], "min_score": 0}
BACKFILL_PAGE_LIMIT = 100
BACKFILL_MAX_EVENTS = 1000
RETRY_DELAYS_S = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
ZERO_ID = "evt_00000000000000000000000000"


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class BackfillResult:
    fetched: int
    processed: int
    new_alerts: int
    truncated: bool


@dataclass(frozen=True)
class SyncStatus:
    connected: bool
    last_webhook_at: datetime | None
    last_backfill_at: datetime | None
    last_error: str | None


class LayerSync:
    def __init__(
        self,
        settings: AlertsSettings,
        client: LayerClient,
        engine: AlertEngine,
        state: StateStore,
        subscription_path: Path,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.settings = settings
        self.client = client
        self.engine = engine
        self.state = state
        self.subscription_path = Path(subscription_path)
        self.sleep = sleep
        self.now = now
        self._backfill_lock = asyncio.Lock()
        self._subscription = SubscriptionFile.load(self.subscription_path)
        self.connected = False
        self.last_webhook_at: datetime | None = None
        self.last_backfill_at: datetime | None = None
        self.last_error: str | None = None

    @property
    def secret(self) -> str | None:
        if not self._subscription:
            return None
        if self._subscription.layer_base_url != normalize_layer_base_url(self.settings.layer_url):
            return None
        if self._subscription.url != self.settings.callback_url:
            return None
        return self._subscription.secret

    @property
    def subscription_id(self) -> str | None:
        return self._subscription.id if self.secret is not None else None

    def status(self) -> SyncStatus:
        return SyncStatus(self.connected, self.last_webhook_at, self.last_backfill_at, self.last_error)

    def note_webhook(self) -> None:
        self.last_webhook_at = self.now()

    @staticmethod
    def _filter_current(listed_filter: dict | None) -> bool:
        """True if the layer-side subscription filter covers SUBSCRIPTION_FILTER."""
        if not isinstance(listed_filter, dict):
            return False
        types = listed_filter.get("type")
        if not isinstance(types, list) or not types:
            return False
        listed_types = {str(getattr(item, "value", item)) for item in types}
        if listed_types != set(SUBSCRIPTION_FILTER["type"]):
            return False
        return (listed_filter.get("min_score") or 0) == 0

    async def ensure_subscription(self) -> None:
        stored = self._subscription
        callback = self.settings.callback_url
        layer_base = normalize_layer_base_url(self.settings.layer_url)
        subs = await self.client.list_subscriptions()
        listed = {(str(item.get("id")), item.get("url")): item.get("filter") for item in subs}
        stored_listed = bool(stored and stored.layer_base_url == layer_base
                             and (stored.id, stored.url) in listed)
        if stored_listed and stored.url == callback:
            if self._filter_current(listed[(stored.id, stored.url)]):
                self.connected = True
                self.last_error = None
                return
            logger.info("Layer subscription filter changed; re-creating")
        secret = secrets.token_urlsafe(32)
        try:
            response = await self.client.create_subscription(callback, SUBSCRIPTION_FILTER, secret)
        except LayerError as exc:
            if stored_listed:
                message = getattr(exc, "message", None) or str(exc)
                logger.warning("Could not re-create layer subscription, keeping the old one: %s", message)
                self.last_error = f"{type(exc).__name__}: {str(message)[:200]}"
            raise
        try:
            saved = SubscriptionFile(response["id"], callback, secret,
                                    self.now(), self.subscription_path,
                                    layer_base_url=layer_base)
            saved.save()
        except Exception as exc:
            try:
                current = await self.client.list_subscriptions()
                if any(item.get("id") == response.get("id") and item.get("url") == callback for item in current):
                    await self.client.delete_subscription(response["id"])
            except Exception:
                logger.warning("Could not clean up an unsaved layer subscription")
            if isinstance(exc, StoreError):
                raise
            raise StoreError("cannot persist layer subscription") from exc
        self._subscription = saved
        self.connected = True
        self.last_error = None
        stale_ids = [sub_id for (sub_id, url) in listed
                     if sub_id != response["id"] and (url == callback or (stored_listed and sub_id == stored.id))]
        for sub_id in stale_ids:
            try:
                await self.client.delete_subscription(sub_id)
            except (LayerError, httpx.HTTPError):
                logger.warning("Could not delete superseded layer subscription %s", sub_id)

    @staticmethod
    def _timestamp(event_id: str) -> str:
        return event_id[4:14]

    async def backfill(self, *, max_events: int = BACKFILL_MAX_EVENTS) -> BackfillResult:
        async with self._backfill_lock:
            return await self._backfill(max_events=max_events)

    async def _backfill(self, *, max_events: int) -> BackfillResult:
        watermark = self.state.backfill_watermark
        since = None
        first_run = watermark is None
        ignore_history = first_run and self.settings.first_run_backfill_hours == 0
        if first_run and not ignore_history:
            since = self.now() - timedelta(hours=self.settings.first_run_backfill_hours)
            watermark = ZERO_ID
        cursor = None
        cursors_seen: set[str] = set()
        fetched_events: list[dict] = []
        newest = None
        truncated = False
        try:
            while True:
                page = await self.client.list_events(limit=BACKFILL_PAGE_LIMIT, cursor=cursor, since=since)
                if not page.items:
                    break
                for index, event in enumerate(page.items):
                    event_id = event.get("id")
                    if not isinstance(event_id, str):
                        continue
                    if newest is None:
                        newest = event_id
                    if ignore_history:
                        if self._timestamp(event_id) != self._timestamp(newest):
                            break
                        self.state.mark_seen(event_id)
                        continue
                    if watermark and self._timestamp(event_id) < self._timestamp(watermark):
                        break
                    if watermark == ZERO_ID or self._timestamp(event_id) > self._timestamp(watermark):
                        fetched_events.append(event)
                    elif (self._timestamp(event_id) == self._timestamp(watermark)
                          and not self.state.seen(event_id)):
                        fetched_events.append(event)
                    if len(fetched_events) >= max_events:
                        remaining_in_page = any(
                            isinstance(remaining.get("id"), str)
                            and (watermark == ZERO_ID
                                 or self._timestamp(remaining["id"]) > self._timestamp(watermark)
                                 or (self._timestamp(remaining["id"]) == self._timestamp(watermark)
                                     and not self.state.seen(remaining["id"])))
                            for remaining in page.items[index + 1:]
                        )
                        truncated = remaining_in_page or page.next_cursor is not None
                        break
                if ignore_history and newest and page.next_cursor and any(
                    self._timestamp(item.get("id", "")) != self._timestamp(newest) for item in page.items
                ):
                    break
                if truncated or not page.next_cursor:
                    break
                if watermark and any(self._timestamp(item.get("id", "")) < self._timestamp(watermark) for item in page.items):
                    break
                if page.next_cursor == cursor or page.next_cursor in cursors_seen:
                    raise LayerError("layer repeated a pagination cursor")
                cursors_seen.add(page.next_cursor)
                cursor = page.next_cursor
            if ignore_history:
                self.state.set_watermark(newest or ZERO_ID)
                result = BackfillResult(0, 0, 0, False)
            else:
                total_alerts = 0
                for event in reversed(fetched_events):
                    result = self.engine.handle_event(event, source="backfill")
                    total_alerts += len(result.alerts)
                if newest:
                    current = self.state.backfill_watermark
                    if current is None or self._timestamp(newest) > self._timestamp(current):
                        self.state.set_watermark(newest)
                    elif self._timestamp(newest) == self._timestamp(current) and newest > current:
                        self.state.set_watermark(newest)
                result = BackfillResult(len(fetched_events), len(fetched_events), total_alerts, truncated)
            self.connected = True
            self.last_error = None
            self.last_backfill_at = self.now()
            return result
        except (LayerError, StoreError, httpx.HTTPError) as exc:
            self.connected = False
            self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            raise

    async def run_forever(self) -> None:
        attempt = 0
        while True:
            try:
                await self.ensure_subscription()
                break
            except (LayerError, StoreError, httpx.HTTPError) as exc:
                self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                logger.warning("Layer subscription bootstrap failed: %s", self.last_error)
                await self.sleep(RETRY_DELAYS_S[min(attempt, 5)])
                attempt += 1
        cycle = 0
        while True:
            try:
                if cycle % 10 == 0:
                    await self.ensure_subscription()
                await self.backfill()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Layer sync cycle failed")
            cycle += 1
            await self.sleep(self.settings.backfill_interval_s)
