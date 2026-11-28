"""Authenticated Streamable HTTP MCP tools for the read-only event API."""

from __future__ import annotations

import hmac
import json
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI
from starlette.responses import JSONResponse
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ImageContent, TextContent

from seclayer.api.routes import _baseline_series
from seclayer.evidence.store import EvidenceIntegrityError, EvidenceNotFound, InvalidEvidenceUri, find_evidence
from seclayer.filters import EventFilter

MCP_DEFAULT_LIMIT = 50
MCP_MAX_LIMIT = 100
_JSON_LIMIT = 100 * 1024


def _tool_error(code: str, message: str | None = None) -> ToolError:
    return ToolError(f"{code}: {message or code.replace('_', ' ')}")


class _AuthenticatedASGI:
    def __init__(self, app: FastAPI, inner: Any):
        self.app, self.inner = app, inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            supplied = headers.get(b"x-api-key")
            setting = self.app.state.settings.api_key
            configured = None if setting is None else setting.get_secret_value()
            if not configured or not configured.strip():
                response = JSONResponse({"detail": {"code": "auth_not_configured", "message": "server API key is not configured"}}, status_code=503)
                await response(scope, receive, send)
                return
            if supplied is None or not hmac.compare_digest(supplied, configured.encode("utf-8")):
                response = JSONResponse({"detail": {"code": "invalid_api_key", "message": "missing or invalid X-API-Key"}}, status_code=401)
                await response(scope, receive, send)
                return
        await self.inner(scope, receive, send)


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
                              since=since, until=until, min_score=min_score, min_confidence=min_confidence)
        except (ValueError, TypeError) as exc:
            raise _tool_error("invalid_filter", str(exc).splitlines()[0]) from None
        page = app.state.event_store.query(flt, limit=limit, cursor=None)
        rows = [{"id": e.id, "type": e.type.value, "time": {"start": e.time.model_dump(mode="json")["start"]},
                 "subject": e.subject.model_dump(mode="json"), "score": e.score,
                 "confidence": e.confidence, "summary": e.summary} for e in page.items]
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
        event = app.state.event_store.get(id)
        if event is None:
            raise _tool_error("event_not_found", "event not found")
        lines = [f"{event.type.value}: {event.summary}", f"Score: {event.score}; confidence: {event.confidence}."]
        if event.baseline is not None:
            b = event.baseline
            lines.append(f"Baseline {b.metric}: observed {b.observed}, expected {b.expected}, ratio {b.ratio}, window {b.window_days} days.")
        for ev in event.evidence:
            lines.append(f"Evidence {ev.id}: kind={ev.kind.value}, source={ev.source}, captured_at={ev.captured_at}, sha256={ev.sha256}, uri={ev.uri}.")
        lines.append("Event evidence supports the stated detection and does not establish attribution or intent.")
        return "\n".join(lines)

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

    sdk_app_inner = mcp.streamable_http_app()
    manager = mcp.session_manager
    @asynccontextmanager
    async def lifespan_hook(_app):
        async with manager.run():
            yield
    app.state.lifespan_hooks.append(lifespan_hook)
    sdk_app = _AuthenticatedASGI(app, sdk_app_inner)
    app.router.routes.append(Route("/mcp", endpoint=sdk_app, methods=None))
