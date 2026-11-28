"""A2A executor: deterministic query_events and explain_event skills (watch arrives in T16b)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime

from a2a.helpers.proto_helpers import get_data_parts, new_data_part, new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.tasks import TaskUpdater
from fastapi import FastAPI

from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, parse_message
from seclayer.api.shared_views import compact_event_row, explain_event_text
from seclayer.models import utcnow

logger = logging.getLogger(__name__)


class SeclayerExecutor(AgentExecutor):
    def __init__(self, app: FastAPI, *, now: Callable[[], datetime] = utcnow) -> None:
        self._app = app
        self._now = now

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        msg = context.message
        text = context.get_user_input(" ")
        parts = get_data_parts(msg.parts)
        data = parts[0] if parts and isinstance(parts[0], dict) else None
        if context.current_task is None:
            try:
                await event_queue.enqueue_event(new_task_from_user_message(msg))
            except ValueError:
                await event_queue.enqueue_event(new_text_message("Empty request.\nExamples:\n- " + "\n- ".join(EXAMPLES)))
                return
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        try:
            try:
                req = parse_message(text, data, self._now())
            except NeedInput as exc:
                await self._safe_terminal(updater.requires_input, updater.new_agent_message([new_text_part(str(exc))]))
                return
            store = self._app.state.event_store
            if req.skill == "query_events":
                page = await asyncio.to_thread(store.query, req.filter, limit=req.limit, cursor=None)
                rows = [compact_event_row(e) for e in page.items]
                n = len(rows)
                if n == 0:
                    summary = "no events match the filter"
                else:
                    summary = f"{n} event(s), newest first:\n" + "\n".join(
                        f"- {r['id']} {r['type']} {r['time']['start']} score={r['score']} confidence={r['confidence']}: {r['summary']}"
                        for r in rows)
                payload = {"count": n, "limit": req.limit, "truncated": page.next_cursor is not None,
                           "filter": req.filter.model_dump(mode="json", exclude_none=True), "events": rows}
                await updater.add_artifact([new_text_part(summary), new_data_part(payload)], name="events")
                await self._safe_terminal(updater.complete)
            elif req.skill == "explain_event":
                event = await asyncio.to_thread(store.get, req.event_id)
                if event is None:
                    await self._safe_terminal(updater.failed, updater.new_agent_message(
                        [new_text_part(f"event_not_found: no event with id {req.event_id}")]))
                    return
                await updater.add_artifact([new_text_part(explain_event_text(event)),
                                            new_data_part({"event": event.model_dump(mode="json")})], name="explanation")
                await self._safe_terminal(updater.complete)
            else:  # watch: T16b
                await self._safe_terminal(updater.requires_input, updater.new_agent_message(
                    [new_text_part("watch is not enabled on this server")]))
        except Exception:  # CancelledError is a BaseException and propagates
            logger.exception("a2a execute failed")
            await self._safe_terminal(updater.failed, updater.new_agent_message([new_text_part("internal_error")]))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()

    @staticmethod
    async def _safe_terminal(fn, message=None) -> None:
        try:
            await (fn(message) if message is not None else fn())
        except RuntimeError:
            logger.debug("a2a: terminal state already set", exc_info=True)
