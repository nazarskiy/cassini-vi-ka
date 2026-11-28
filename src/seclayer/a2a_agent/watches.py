"""Registry of active A2A watches: thread-safe publish, per-watch filter, dedupe and bounded queues."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from seclayer.filters import EventFilter
from seclayer.models import Event, utcnow

logger = logging.getLogger(__name__)

QUEUE_MAX = 1000
SEEN_MAX = 2048


class WatchLimitReached(Exception):
    """The configured number of concurrent watches is already open."""


@dataclass
class Watch:
    task_id: str
    filter: EventFilter
    queue: asyncio.Queue[Event]  # loop thread only
    created_at: datetime
    delivered: int = 0
    dropped: int = 0
    seen: OrderedDict[str, None] = field(default_factory=OrderedDict)  # event ids queued for this watch (bounded)


class WatchRegistry:
    def __init__(self, max_watches: int) -> None:
        self._max = max_watches
        self._watches: dict[str, Watch] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def max_watches(self) -> int:
        return self._max

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def register(self, task_id: str, flt: EventFilter) -> Watch:
        """Loop thread only. Raises WatchLimitReached when the cap is hit (re-registering a known task is allowed)."""
        if task_id not in self._watches and len(self._watches) >= self._max:
            raise WatchLimitReached(f"at most {self._max} concurrent watches")
        watch = Watch(task_id=task_id, filter=flt, queue=asyncio.Queue(maxsize=QUEUE_MAX), created_at=utcnow())
        self._watches[task_id] = watch
        return watch

    def unregister(self, task_id: str) -> None:
        self._watches.pop(task_id, None)

    def active(self) -> int:
        return len(self._watches)

    def publish(self, events: Sequence[Event]) -> None:
        """Any thread. Never blocks, never raises."""
        try:
            loop = self._loop
            if loop is None or loop.is_closed():
                logger.debug("a2a watches: no running loop, dropping %d event(s)", len(events))
                return
            try:
                loop.call_soon_threadsafe(self._deliver, tuple(events))
            except RuntimeError:
                logger.debug("a2a watches: loop closed, dropping events")
        except Exception:
            logger.exception("a2a watches: publish failed")

    def _deliver(self, events: tuple[Event, ...]) -> None:
        for watch in list(self._watches.values()):
            for event in events:
                try:
                    if event.id in watch.seen or not watch.filter.matches(event):
                        continue
                    watch.seen[event.id] = None
                    if len(watch.seen) > SEEN_MAX:
                        watch.seen.popitem(last=False)
                    watch.queue.put_nowait(event)
                except asyncio.QueueFull:
                    watch.dropped += 1
                    logger.warning("a2a watch %s queue full, dropped event %s", watch.task_id, event.id)
                except Exception:
                    logger.exception("a2a watch %s delivery failed", watch.task_id)
