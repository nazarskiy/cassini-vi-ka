"""Push-notification sender with retries, run in bounded background tasks."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from a2a.server.tasks import BasePushNotificationSender

from seclayer.webhooks.dispatcher import RETRY_DELAYS_S

logger = logging.getLogger(__name__)

MAX_PENDING_PUSHES: int = 1000


class RetryingPushSender(BasePushNotificationSender):
    """At-least-once push: 4 attempts (delays 0, 1, 4, 16 s by default) per config, never blocking the task's event consumer.
    Ordering across events is not guaranteed after a retry; receivers dedupe on the event id."""

    def __init__(self, httpx_client, config_store, *, delays_s: Sequence[float] = RETRY_DELAYS_S,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, **kw) -> None:
        super().__init__(httpx_client, config_store, **kw)
        self._delays_s = tuple(delays_s)
        self._sleep = sleep
        self._tasks: set[asyncio.Task] = set()
        self.dropped = 0

    async def send_notification(self, task_id: str, event) -> None:
        if len(self._tasks) >= MAX_PENDING_PUSHES:
            self.dropped += 1
            logger.warning("a2a push backlog full (%d), dropping notification for task %s", len(self._tasks), task_id)
            return
        task = asyncio.get_running_loop().create_task(self._send_all(task_id, event))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send_all(self, task_id, event) -> None:
        try:
            configs = await self._config_store.get_info_for_dispatch(task_id)
        except Exception:
            logger.exception("a2a push: cannot read push configs for task %s", task_id)
            return
        if not configs:
            return
        await asyncio.gather(*(self._send_one(event, cfg, task_id) for cfg in configs))

    async def _send_one(self, event, cfg, task_id) -> None:
        try:
            for delay in (0.0, *self._delays_s):
                if delay:
                    await self._sleep(delay)
                if await self._dispatch_notification(event, cfg, task_id):
                    return
            logger.warning("a2a push delivery gave up after %d attempts: task %s url %s",
                           len(self._delays_s) + 1, task_id, cfg.url)
        except Exception:  # CancelledError is not an Exception and propagates
            logger.exception("a2a push delivery crashed for task %s", task_id)

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
