"""Authenticated Streamable HTTP MCP tools for the read-only event API."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ImageContent, TextContent

from seclayer.api.asgi_auth import AuthenticatedASGI as _AuthenticatedASGI
from seclayer.api.routes import _baseline_series
from seclayer.api.status import get_status_cached
from seclayer.api.shared_views import (
    DEFAULT_RADIUS_KM,
    HAZARD_DEFAULT_RADIUS_KM,
    HAZARD_KINDS,
    HAZARD_MAX_RADIUS_KM,
    HAZARD_STATUSES,
    RESPONDER_KINDS,
    WEATHER_DEFAULT_RADIUS_KM,
    WEATHER_MAX_RADIUS_KM,
    compact_event_row,
    compact_facility_row,
    compact_hazard_row,
    dataset_loaded,
    event_context,
    explain_event_text,
    event_weather,
    explain_hazards,
    get_facility_store,
    get_hazard_store,
    get_weather_store,
    parse_lonlat,
    resolve_locator,
)
from seclayer.api.routes_weather import select_weather
from seclayer.facilities.model import FacilityQuery
from seclayer.hazards import HazardQuery
from seclayer.evidence.store import EvidenceIntegrityError, EvidenceNotFound, InvalidEvidenceUri, find_evidence
from seclayer.filters import EventFilter

MCP_DEFAULT_LIMIT = 50
MCP_MAX_LIMIT = 100
_JSON_LIMIT = 100 * 1024


def _tool_error(code: str, message: str | None = None) -> ToolError:
    return ToolError(f"{code}: {message or code.replace('_', ' ')}")


def _as_list(value: list[str] | str | None) -> list[str] | None:
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    out = [p.strip().lower() for v in items for p in v.split(",") if p.strip()]
    return out or None


def mount_mcp(app: FastAPI) -> None:
    """Attach the authenticated SDK Streamable HTTP app at exactly /mcp."""
    hosts = app.state.settings.mcp_allowed_hosts
    security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(hosts), allowed_hosts=list(hosts or []))
    mcp = FastMCP("seclayer", streamable_http_path="/mcp", stateless_http=True, json_response=True,
                  transport_security=security)

    @mcp.tool()
    async def query_events(
        type: list[str] | str | None = None, airfield: list[str] | str | None = None,
        icao24: list[str] | str | None = None, h3: list[str] | str | None = None,
        domain: list[str] | str | None = None, port: list[str] | str | None = None,
        mmsi: list[str] | str | None = None, imo: list[str] | str | None = None,
        bbox: str | tuple[float, float, float, float] | None = None,
        since: str | None = None, until: str | None = None,
        min_score: float | None = None, min_confidence: float | None = None,
        limit: int = MCP_DEFAULT_LIMIT,
    ) -> Annotated[CallToolResult, list[dict]]:
        """Query events with the shared event filters."""
        if not 1 <= limit <= MCP_MAX_LIMIT:
            raise _tool_error("invalid_limit", "limit must be in 1..100")
        try:
            flt = EventFilter(type=type, airfield=airfield, icao24=icao24, h3=h3, bbox=bbox,
                              domain=domain, port=port, mmsi=mmsi, imo=imo,
                              since=since, until=until, min_score=min_score, min_confidence=min_confidence)
        except (ValueError, TypeError) as exc:
            raise _tool_error("invalid_filter", str(exc).splitlines()[0]) from None
        page = app.state.event_store.query(flt, limit=limit, cursor=None)
        rows = [compact_event_row(e) for e in page.items]
        if not rows:
            return CallToolResult(content=[TextContent(type="text", text="no events match the filter")],
                                  structuredContent={"result": []})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(r, separators=(",", ":"))) for r in rows],
                              structuredContent={"result": rows})

    @mcp.tool()
    async def get_event(id: str) -> dict:
        """Return one complete event by ID."""
        event = app.state.event_store.get(id)
        if event is None:
            raise _tool_error("event_not_found", "event not found")
        return event.model_dump(mode="json")

    @mcp.tool()
    async def explain_event(id: str) -> str:
        """Explain an event and its evidence limits."""
        def work():
            event = app.state.event_store.get(id)
            if event is None:
                return None
            store = get_facility_store(app.state)
            ctx = event_context(store, event) if dataset_loaded(store) else None
            return explain_event_text(event, ctx, explain_hazards(get_hazard_store(app.state), event),
                                      event_weather(get_weather_store(app.state), event))

        text = await asyncio.to_thread(work)
        if text is None:
            raise _tool_error("event_not_found", "event not found")
        return text

    @mcp.tool()
    async def compare_to_baseline(airfield: str, metric: str, since: str | None = None, until: str | None = None) -> dict:
        """Compare an airfield metric against its configured baseline."""
        try:
            result = _baseline_series(app.state, airfield, metric, since, until)
        except ValueError as exc:
            msg = str(exc)
            code = msg.split(":", 1)[0] if ":" in msg else "invalid_range"
            raise _tool_error(code, msg) from None
        return result.model_dump(mode="json")

    @mcp.tool()
    async def get_evidence(event_id: str, evidence_id: str) -> list[TextContent | ImageContent]:
        """Return verified event evidence content."""
        event = app.state.event_store.get(event_id)
        if event is None:
            raise _tool_error("event_not_found", "event not found")
        ev = find_evidence(event, evidence_id)
        if ev is None:
            raise _tool_error("evidence_not_found", "evidence not found")
        try:
            data, media = app.state.evidence_store.open(ev)
        except EvidenceNotFound:
            raise _tool_error("evidence_file_missing", "evidence file is missing") from None
        except (EvidenceIntegrityError, InvalidEvidenceUri):
            raise _tool_error("evidence_integrity_error", "evidence failed its integrity check") from None
        metadata = {"id": ev.id, "kind": ev.kind.value, "uri": ev.uri, "sha256": ev.sha256,
                    "source": ev.source, "captured_at": ev.captured_at.isoformat()}
        blocks: list[TextContent | ImageContent] = [TextContent(type="text", text=json.dumps(metadata, separators=(",", ":")))]
        if media == "image/png":
            blocks.append(ImageContent(type="image", data=__import__("base64").b64encode(data).decode("ascii"), mimeType="image/png"))
        elif media in {"application/json", "application/geo+json"}:
            if len(data) > _JSON_LIMIT:
                metadata.update(content_truncated=True, rest_path=f"/v1/events/{event_id}/evidence/{evidence_id}")
                blocks[0] = TextContent(type="text", text=json.dumps(metadata, separators=(",", ":")))
            else:
                blocks.append(TextContent(type="text", text=data.decode("utf-8")))
        return blocks

    @mcp.tool()
    async def find_facilities(
        kind: list[str] | str | None = None, near: str | list[float] | None = None,
        airfield: str | None = None, port: str | None = None, event_id: str | None = None,
        radius_km: float = DEFAULT_RADIUS_KM, speciality: list[str] | str | None = None,
        emergency: bool | None = None, limit: int = 10,
    ) -> Annotated[CallToolResult, list[dict]]:
        """Find hospitals, police stations and fire stations near a point, airfield, port or event. OpenStreetMap data; no capacity or live availability."""
        if not 1 <= limit <= 50:
            raise _tool_error("invalid_limit", "limit must be in 1..50")
        if not (0 < radius_km <= 100):  # also rejects NaN
            raise _tool_error("invalid_radius", "radius_km must be greater than 0 and at most 100")
        kinds = _as_list(kind)
        if kinds and any(k not in RESPONDER_KINDS for k in kinds):
            raise _tool_error("invalid_kind", "kind must be one of hospital, police, fire_station")
        specs = _as_list(speciality)

        def work():
            centre = resolve_locator(app.state, near=near, airfield=airfield, port=port, event_id=event_id)
            store = get_facility_store(app.state)
            hits, _ = store.query(FacilityQuery(kinds=kinds, near=centre, radius_km=radius_km, specialities=specs,
                                                emergency=emergency, limit=limit))
            return [compact_facility_row(h) for h in hits]

        try:
            rows = await asyncio.to_thread(work)
        except ValueError as exc:
            msg = str(exc)
            code = msg.split(": ", 1)[0] if ": " in msg else "invalid_parameter"
            raise _tool_error(code, msg.split(": ", 1)[-1]) from None
        if not rows:
            return CallToolResult(content=[TextContent(type="text", text="no facilities match")],
                                  structuredContent={"result": []})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(r, separators=(",", ":"))) for r in rows],
                              structuredContent={"result": rows})

    @mcp.tool()
    async def find_hazards(
        kind: list[str] | str | None = None, near: str | list[float] | None = None,
        airfield: str | None = None, port: str | None = None, event_id: str | None = None,
        radius_km: float = HAZARD_DEFAULT_RADIUS_KM, status: list[str] | str | None = None,
        limit: int = 10,
    ) -> Annotated[CallToolResult, list[dict]]:
        """Find fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near a point, airfield, port or event. Not an official warning; burnt areas show what has already burned."""
        if not 1 <= limit <= 50:
            raise _tool_error("invalid_limit", "limit must be in 1..50")
        if not (0 < radius_km <= HAZARD_MAX_RADIUS_KM):  # also rejects NaN
            raise _tool_error("invalid_radius", "radius_km must be greater than 0 and at most 500")
        kinds = _as_list(kind)
        if kinds and any(k not in HAZARD_KINDS for k in kinds):
            raise _tool_error("invalid_kind", f"kind must be one of {', '.join(HAZARD_KINDS)}")
        statuses = _as_list(status)
        if statuses and any(x not in HAZARD_STATUSES for x in statuses):
            raise _tool_error("invalid_status", f"status must be one of {', '.join(HAZARD_STATUSES)}")

        def work():
            centre = resolve_locator(app.state, near=near, airfield=airfield, port=port, event_id=event_id)
            store = get_hazard_store(app.state)
            hits, _ = store.query(HazardQuery(kinds=kinds, statuses=statuses, near=centre, radius_km=radius_km,
                                              limit=limit))
            return [compact_hazard_row(h) for h in hits]

        try:
            rows = await asyncio.to_thread(work)
        except ValueError as exc:
            msg = str(exc)
            code = msg.split(": ", 1)[0] if ": " in msg else "invalid_parameter"
            raise _tool_error(code, msg.split(": ", 1)[-1]) from None
        if not rows:
            return CallToolResult(content=[TextContent(type="text", text="no hazards match")],
                                  structuredContent={"result": []})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(r, separators=(",", ":"))) for r in rows],
                              structuredContent={"result": rows})

    @mcp.tool()
    async def get_weather(
        airfield: str | None = None, port: str | None = None, event_id: str | None = None,
        near: str | list[float] | None = None, at: str | None = None,
        radius_km: float = WEATHER_DEFAULT_RADIUS_KM,
    ) -> Annotated[CallToolResult, list[dict]]:
        """Weather at a monitored airfield or port, near a point, or at an event's time (METAR, Open-Meteo, ERA5 reanalysis). Gives a benign/marginal/severe assessment; not an aviation weather briefing."""
        if sum(x is not None for x in (airfield, port, event_id, near)) != 1:
            raise _tool_error("invalid_parameter", "give exactly one of airfield, port, event_id, near")
        if not (0 < radius_km <= WEATHER_MAX_RADIUS_KM):  # also rejects NaN
            raise _tool_error("invalid_parameter", "radius_km must be greater than 0 and at most 100")
        when = None
        if at is not None:
            try:
                when = datetime.fromisoformat(at.replace("Z", "+00:00"))
            except ValueError:
                raise _tool_error("invalid_parameter", "at must be an ISO 8601 time with Z or an offset") from None
            if when.tzinfo is None:
                raise _tool_error("invalid_parameter", "at must include a timezone (Z or an offset)")

        def work():
            store = get_weather_store(app.state)
            if event_id is not None:
                event = app.state.event_store.get(event_id)
                if event is None:
                    raise ValueError("event_not_found: event not found")
                row = event_weather(store, event)
                return [row] if row else []
            if near is not None:
                return select_weather(store, near=parse_lonlat(near), radius_km=radius_km, at=when)
            return select_weather(store, sites=[(airfield or port).strip().upper()], at=when)

        try:
            rows = await asyncio.to_thread(work)
        except ValueError as exc:
            msg = str(exc)
            code = msg.split(": ", 1)[0] if ": " in msg else "invalid_parameter"
            raise _tool_error(code, msg.split(": ", 1)[-1]) from None
        if not rows:
            text = "no weather record for this event" if event_id is not None else "no weather records match"
            return CallToolResult(content=[TextContent(type="text", text=text)], structuredContent={"result": []})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(r, separators=(",", ":"))) for r in rows],
                              structuredContent={"result": rows})

    @mcp.tool()
    async def get_event_context(id: str) -> dict:
        """Nearby hospitals, police stations and fire stations for an event (25 km; OpenStreetMap, no live availability), plus fire and flood hazards within 50 km."""
        def work():
            event = app.state.event_store.get(id)
            if event is None:
                return None
            return event_context(get_facility_store(app.state), event, DEFAULT_RADIUS_KM,
                                 hazard_store=get_hazard_store(app.state),
                                 weather_store=get_weather_store(app.state))

        ctx = await asyncio.to_thread(work)
        if ctx is None:
            raise _tool_error("event_not_found", "event not found")
        return ctx

    @mcp.tool()
    async def get_status() -> Annotated[CallToolResult, dict]:
        """Live snapshot of monitored airfields and ports: feed health, counts, baseline ratio, watchlisted vessels."""
        status = await asyncio.to_thread(get_status_cached, app.state)
        dump = status.model_dump(mode="json")
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(dump, separators=(",", ":")))],
                              structuredContent=dump)

    sdk_app_inner = mcp.streamable_http_app()
    manager = mcp.session_manager
    @asynccontextmanager
    async def lifespan_hook(_app):
        async with manager.run():
            yield
    app.state.lifespan_hooks.append(lifespan_hook)
    sdk_app = _AuthenticatedASGI(app, sdk_app_inner)
    app.router.routes.append(Route("/mcp", endpoint=sdk_app, methods=None))
