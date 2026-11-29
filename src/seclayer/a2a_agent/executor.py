"""A2A executor: deterministic query_events and explain_event skills (watch arrives in T16b)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime

from a2a.helpers.proto_helpers import get_data_parts, new_data_part, new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.tasks import TaskUpdater
from fastapi import FastAPI

from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, parse_message
from seclayer.a2a_agent.watches import WatchLimitReached, WatchRegistry
from seclayer.api.routes_weather import select_weather
from seclayer.api.status import get_status_cached, status_text
from seclayer.api.shared_views import (
    _HAZARD_LABEL,
    compact_event_row,
    compact_facility_row,
    compact_hazard_row,
    dataset_loaded,
    event_context,
    explain_event_text,
    explain_hazards,
    facility_row,
    get_facility_store,
    event_weather,
    get_hazard_store,
    get_weather_store,
    resolve_locator,
    responders_lines,
)
from seclayer.facilities.model import FacilityQuery
from seclayer.hazards import HazardQuery
from seclayer.models import utcnow

logger = logging.getLogger(__name__)


class SeclayerExecutor(AgentExecutor):
    def __init__(self, app: FastAPI, *, registry: WatchRegistry | None = None, watch_ttl_s: float = 3600.0,
                 now: Callable[[], datetime] = utcnow) -> None:
        self._app = app
        self._registry = registry
        self._ttl = watch_ttl_s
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
                def explain_work():
                    ev = store.get(req.event_id)
                    if ev is None:
                        return None, None, None, None
                    fstore = get_facility_store(self._app.state)
                    hazards = explain_hazards(get_hazard_store(self._app.state), ev)
                    weather = event_weather(get_weather_store(self._app.state), ev)
                    return ev, (event_context(fstore, ev) if dataset_loaded(fstore) else None), hazards, weather

                event, ctx, hazards, weather = await asyncio.to_thread(explain_work)
                if event is None:
                    await self._safe_terminal(updater.failed, updater.new_agent_message(
                        [new_text_part(f"event_not_found: no event with id {req.event_id}")]))
                    return
                await updater.add_artifact([new_text_part(explain_event_text(event, ctx, hazards, weather)),
                                            new_data_part({"event": event.model_dump(mode="json")})], name="explanation")
                await self._safe_terminal(updater.complete)
            elif req.skill == "find_facilities":
                await self._find_facilities(updater, req)
            elif req.skill == "find_hazards":
                await self._find_hazards(updater, req)
            elif req.skill == "get_weather":
                await self._get_weather(updater, req)
            elif req.skill == "status":
                # Data-part numbers come back as floats (protobuf Struct), e.g. aircraft_now 31.0.
                status = await asyncio.to_thread(get_status_cached, self._app.state)
                await updater.add_artifact([new_text_part(status_text(status)),
                                            new_data_part(status.model_dump(mode="json"))], name="status")
                await self._safe_terminal(updater.complete)
            elif self._registry is None:
                await self._safe_terminal(updater.requires_input, updater.new_agent_message(
                    [new_text_part("watch is not enabled on this server")]))
            else:
                await self._watch(context, updater, req)
        except Exception:  # CancelledError is a BaseException and propagates
            logger.exception("a2a execute failed")
            await self._safe_terminal(updater.failed, updater.new_agent_message([new_text_part("internal_error")]))

    async def _find_facilities(self, updater: TaskUpdater, req) -> None:
        state = self._app.state

        def work():
            centre = resolve_locator(state, near=req.near, airfield=req.airfield, port=req.port, event_id=req.event_id)
            store = get_facility_store(state)
            if req.kinds is None and not req.speciality and req.emergency is None:
                if req.event_id is not None:
                    ctx = event_context(store, state.event_store.get(req.event_id), req.radius_km)
                    return centre, {"center": list(centre), "radius_km": req.radius_km, "event_id": req.event_id,
                                    "responders": ctx["responders"]}, None
                hits = store.nearest(centre, req.radius_km, per_kind=3)
                return centre, {"center": list(centre), "radius_km": req.radius_km, "event_id": None,
                                "responders": {k: [facility_row(h) for h in v] for k, v in hits.items()}}, None
            kinds = list(req.kinds) if req.kinds else ["hospital", "police", "fire_station"]
            hits, nxt = store.query(FacilityQuery(kinds=kinds, near=centre, radius_km=req.radius_km,
                                                  specialities=list(req.speciality) if req.speciality else None,
                                                  emergency=req.emergency, limit=req.limit))
            rows = [compact_facility_row(h) for h in hits]
            return centre, {"center": list(centre), "radius_km": req.radius_km, "count": len(rows),
                            "truncated": nxt is not None, "facilities": rows}, True

        try:
            centre, data, kind_mode = await asyncio.to_thread(work)
        except ValueError as exc:
            await self._safe_terminal(updater.failed, updater.new_agent_message([new_text_part(str(exc))]))
            return
        r = f"{req.radius_km:g}"
        if kind_mode is None:
            text = "\n".join(responders_lines({"radius_km": req.radius_km, "responders": data["responders"]}))
        elif not data["facilities"]:
            text = f"no facilities within {r} km"
        else:
            label = (req.airfield or req.port or req.event_id) or f"{centre[0]:g},{centre[1]:g}"
            lines = []
            for f in data["facilities"]:
                extra = ""
                if f["emergency"]:
                    extra += "; emergency"
                if f["specialities"]:
                    extra += "; " + ", ".join(f["specialities"])
                lines.append(f"- {f['name']} ({f['kind']}, {f['subtype']}) {f['distance_km']:.1f} km{extra}")
            text = f"{data['count']} facilities within {r} km of {label}, nearest first:\n" + "\n".join(lines)
        await updater.add_artifact([new_text_part(text), new_data_part(data)], name="facilities")
        await self._safe_terminal(updater.complete)

    async def _find_hazards(self, updater: TaskUpdater, req) -> None:
        state = self._app.state

        def work():
            centre = resolve_locator(state, near=req.near, airfield=req.airfield, port=req.port, event_id=req.event_id)
            store = get_hazard_store(state)
            hits, nxt = store.query(HazardQuery(
                kinds=list(req.kinds) if req.kinds else None, statuses=list(req.statuses) if req.statuses else None,
                near=centre, radius_km=req.radius_km, limit=req.limit))
            rows = [compact_hazard_row(h) for h in hits]
            return centre, {"center": list(centre), "radius_km": req.radius_km, "event_id": req.event_id,
                            "count": len(rows), "truncated": nxt is not None, "hazards": rows}

        try:
            centre, data = await asyncio.to_thread(work)
        except ValueError as exc:
            await self._safe_terminal(updater.failed, updater.new_agent_message([new_text_part(str(exc))]))
            return
        r = f"{req.radius_km:g}"
        if not data["hazards"]:
            text = f"no hazards within {r} km"
        else:
            label = (req.airfield or req.port or req.event_id) or f"{centre[0]:g},{centre[1]:g}"
            lines = []
            for h in data["hazards"]:
                status = h["status"] + (f", {h['severity']}" if h["severity"] else "")
                where = "inside the zone" if h["distance_km"] == 0 else f"{h['distance_km']:.1f} km"
                lines.append(f"- {_HAZARD_LABEL.get(h['kind'], 'Hazard')} ({status}) {h['name'] or 'unnamed'}, {where}, "
                             f"observed {h['observed_at'][:16]}Z")
            text = f"{data['count']} hazards within {r} km of {label}, nearest first:\n" + "\n".join(lines)
        await updater.add_artifact([new_text_part(text), new_data_part(data)], name="hazards")
        await self._safe_terminal(updater.complete)

    async def _get_weather(self, updater: TaskUpdater, req) -> None:
        state = self._app.state
        when = datetime.fromisoformat(req.at.replace("Z", "+00:00")) if req.at else None

        def work():
            store = get_weather_store(state)
            if req.event_id is not None:
                event = state.event_store.get(req.event_id)
                if event is None:
                    raise ValueError(f"event_not_found: no event with id {req.event_id}")
                row = event_weather(store, event)
                return [row] if row else []
            if req.near is not None:
                return select_weather(store, near=req.near, radius_km=req.radius_km, at=when)
            return select_weather(store, sites=[req.airfield or req.port], at=when)

        try:
            rows = await asyncio.to_thread(work)
        except ValueError as exc:
            await self._safe_terminal(updater.failed, updater.new_agent_message([new_text_part(str(exc))]))
            return
        if not rows:
            text = "no weather record for this event" if req.event_id else "no weather records match"
        else:
            lines = []
            for w in rows:
                vis = w["visibility_m"]
                lines.append(f"- {w['site']} {w['observed_at'][:16]}Z {w['kind']}: {w['assessment']}"
                             + (f" ({', '.join(w['assessment_reasons'])})" if w["assessment_reasons"] else "")
                             + (f", wind {w['wind_kt']:g} kt" if w["wind_kt"] is not None else "")
                             + (f", visibility {vis:g} m" if vis is not None else ""))
            text = f"{len(rows)} weather record(s):\n" + "\n".join(lines)
        await updater.add_artifact([new_text_part(text), new_data_part({"count": len(rows), "weather": rows})],
                                   name="weather")
        await self._safe_terminal(updater.complete)

    async def _watch(self, context: RequestContext, updater: TaskUpdater, req) -> None:
        registry = self._registry
        try:
            watch = registry.register(context.task_id, req.filter)
        except WatchLimitReached as exc:
            await self._safe_terminal(updater.reject, updater.new_agent_message(
                [new_text_part(f"too_many_watches: the server allows at most {registry.max_watches} concurrent watches; "
                               f"cancel one or retry later")]))
            logger.info("a2a watch rejected: %s", exc)
            return
        try:
            flt = json.dumps(req.filter.model_dump(mode="json", exclude_none=True), separators=(",", ":"))
            await updater.start_work(updater.new_agent_message([new_text_part(
                f"watching {flt}; each new matching event arrives as an artifact named 'event'. Cancel with CancelTask. "
                f"Watches are in memory and end after {self._ttl:g} s or on server restart.")]))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._ttl
            while True:
                try:
                    ev = await asyncio.wait_for(watch.queue.get(), timeout=max(deadline - loop.time(), 0))
                except TimeoutError:
                    await self._safe_terminal(updater.complete, updater.new_agent_message(
                        [new_text_part(f"watch expired after {self._ttl:g} s; open a new watch to continue")]))
                    return
                await updater.add_artifact(
                    [new_text_part(f"{ev.type.value}: {ev.summary}"), new_data_part({"event": ev.model_dump(mode="json")})],
                    artifact_id=ev.id, name="event",
                    metadata={"event_id": ev.id, "type": ev.type.value, "watch": context.task_id})
                watch.delivered += 1
        finally:
            registry.unregister(context.task_id)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        if self._registry is not None:
            self._registry.unregister(context.task_id)
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        if self._registry is not None:
            await self._safe_terminal(updater.cancel, updater.new_agent_message([new_text_part("watch cancelled")]))
        else:
            await updater.cancel()

    @staticmethod
    async def _safe_terminal(fn, message=None) -> None:
        try:
            await (fn(message) if message is not None else fn())
        except RuntimeError:
            logger.debug("a2a: terminal state already set", exc_info=True)
