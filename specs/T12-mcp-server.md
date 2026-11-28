# T12 MCP server
Status: approved
Brief: Mount the five read-only MCP tools from CLAUDE.md §4.3 at `/mcp` in the existing FastAPI process, using the same event, baseline, and evidence stores and the existing fail-closed API key.

## Goal
- Expose exactly the five approved tools (`query_events`, `get_event`, `explain_event`, `compare_to_baseline`, `get_evidence`) over the official MCP Python SDK's Streamable HTTP transport at `/mcp`.
- Reuse `app.state.event_store`, `app.state.evidence_store`, and `app.state.baselines`; do not create another store, call the REST routes over HTTP, or duplicate filtering semantics.
- Protect all MCP requests with the same `X-API-Key` behavior as protected REST routes.
- Do not change the §4 Contract or dependency declarations; `mcp>=1.8,<2` is already installed and declared.

## Files
- create: `src/seclayer/api/mcp_server.py` (`mount_mcp` extension, SDK tools, MCP request auth)
- modify: `src/seclayer/api/__main__.py` (add `mount_mcp` to `DEFAULT_EXTENSIONS`)
- create: `tests/api/test_api_mcp.py` (actual MCP protocol client tests)

## Interfaces
```python
from fastapi import FastAPI
from mcp.server.fastmcp import FastMCP
from seclayer.filters import EventFilter

MCP_DEFAULT_LIMIT: int = 50
MCP_MAX_LIMIT: int = 100

def mount_mcp(app: FastAPI) -> None:
    """Attach the authenticated FastMCP Streamable HTTP ASGI app at exactly /mcp and register its lifespan hook."""

# Registered tool interfaces. Pydantic-compatible JSON arguments; all filter fields optional.
async def query_events(
    type: list[str] | None = None,
    airfield: list[str] | None = None,
    icao24: list[str] | None = None,
    h3: list[str] | None = None,
    bbox: str | tuple[float, float, float, float] | None = None,
    since: str | None = None,
    until: str | None = None,
    min_score: float | None = None,
    min_confidence: float | None = None,
    limit: int = MCP_DEFAULT_LIMIT,
) -> list[dict]: ...
async def get_event(id: str) -> dict: ...
async def explain_event(id: str) -> str: ...
async def compare_to_baseline(airfield: str, metric: str, since: str, until: str) -> dict: ...
async def get_evidence(event_id: str, evidence_id: str) -> list[TextContent | ImageContent]: ...
```

`query_events` constructs the exact shared `EventFilter` (`type` is passed as `type`, not `type_`); list values may be arrays or comma-separated strings per `EventFilter`. `bbox` accepts the contract string form (`"minLon,minLat,maxLon,maxLat"`) and a four-number tuple/JSON array, both supported by `EventFilter`. It returns the compact contract fields only: `id`, `type`, `time.start`, `subject`, `score`, `confidence`, `summary`. `get_event` returns `Event.model_dump(mode="json")`, preserving null fields. `compare_to_baseline` returns `{metric, window_days, series:[{t, observed, expected, ratio}]}`. `get_evidence` returns a text block with evidence metadata and decoded JSON/GeoJSON text, or an image block with PNG bytes (base64-encoded per MCP `ImageContent.data`) and `mimeType="image/png"`; include a metadata text block for either media type.

## Behaviour
1. `mount_mcp(app)` creates a FastMCP server named `seclayer`, registers the five tools, and exposes the SDK ASGI app at exactly `/mcp`. Configure the SDK with its internal `streamable_http_path="/mcp"`. Do not use ordinary `app.mount("/mcp", sdk_app)`: Starlette strips the mount prefix before dispatch, while the SDK expects `/mcp`, causing `/mcp/mcp` (or a redirect). Instead wrap `mcp.streamable_http_app()` with an ASGI auth callable object and register an exact Starlette `Route("/mcp", endpoint=authenticated_asgi_app, methods=None)` on the FastAPI router; the ASGI endpoint must receive the original `/mcp` scope path unmodified. `Route` with `methods=None` must pass POST, GET, and DELETE through. Use Streamable HTTP only; do not expose stdio or legacy SSE endpoints. Use the SDK supported by the installed environment: `mcp.server.fastmcp.FastMCP`, `FastMCP.streamable_http_app()`, and `StreamableHTTPSessionManager` lifecycle (`run()` entered/exited through `app.state.lifespan_hooks`). No slash redirect is allowed.
2. Wrap the exact-route ASGI app in an auth check for every HTTP request received at `/mcp`. Compare the supplied `X-API-Key` with `app.state.settings.api_key` using constant-time comparison. Missing/unconfigured/blank key returns 503 when server config is absent; missing or incorrect supplied key returns 401. Keep the REST error shape `{"detail":{"code":"auth_not_configured|invalid_api_key","message":"..."}}`. Auth must happen before MCP protocol handling, including initialize, POST, GET, and DELETE session requests. `/v1/health` remains the existing public exception.
3. SDK handler closures access `app.state` for every call so independently created apps never share storage. Event queries use `event_store.query(flt, limit=limit, cursor=None)` and newest-first ordering from the real store. Validate `1 <= limit <= 100`; no cursor is part of this tool. Use the existing `EventFilter` for validation and semantics, including H3 parent-cell matching and inclusive overlap of `since`/`until`.
4. `get_event` reads `event_store.get(id)`; `explain_event` reads the same event and returns plain text covering event type/summary, score and confidence, baseline observed vs expected/ratio/window when present, each evidence item's kind/source/time/hash/URI, and limits: event evidence supports the stated detection and does not establish attribution or intent. Unknown ID returns an MCP tool error with a concise `event_not_found` message (not a successful null result).
5. Baseline reads use the configured `app.state.baselines`; when it is `None`, lazily call `default_baseline_source(app.state.settings.data_dir)` exactly as REST does, cache a successful result on `app.state.baselines`, and return a tool error if unavailable. Share the REST baseline validation/serialization logic (extract a pure helper usable by both routes if necessary): airfield must be a monitored ICAO, metric must match `^[a-z][a-z0-9_]{0,63}$`, timestamps must be timezone-aware UTC, `since <= until`, missing `until` defaults to now and missing `since` defaults to `until - 48 hours`, and range must not exceed 31 days. Empty query returns an empty `series`; normalize naive Polars row timestamps as REST does, filter to requested range, map null/NaN ratio to null, and sort ascending by `t`.
6. `get_evidence` first gets the event, then selects its evidence by `evidence_id`, then calls the actual `EvidenceStore.open(evidence)` to verify digest and read the bytes. Do not synthesize evidence from event metadata. For `application/json` and `application/geo+json`, decode UTF-8 and return the full content as MCP text only when its UTF-8 size is at most 100 KiB. For larger JSON/GeoJSON, return metadata with `content_truncated: true` and the authenticated same-process REST evidence path `/v1/events/{event_id}/evidence/{evidence_id}`; do not return a partial or invalid JSON fragment. This path is fetched by the caller using `X-API-Key` and returns the full integrity-checked bytes. For `image/png`, return the actual PNG as an MCP image content block (PNG remains within the evidence store 20 MiB cap). Preserve metadata (`id`, `kind`, `uri`, `sha256`, `source`, `captured_at`). Unknown event/evidence and absent/corrupt evidence map to tool errors with stable concise codes; never return unverified bytes.
7. Tools are read-only: no writes, no network access, no subscription management, no implicit state changes. Let FastMCP expose JSON arguments/results using its normal protocol schemas.

## Data examples
Input tool call:
```json
{"name":"query_events","arguments":{"type":["airport_disruption"],"airfield":["EKCH"],"since":"2026-09-22T18:00:00Z","until":"2026-09-22T22:00:00Z","limit":10}}
```
Compact result (example):
```json
[{"id":"evt_01JD...","type":"airport_disruption","time":{"start":"2026-09-22T19:00:00Z"},"subject":{"kind":"airfield","airfield":"EKCH"},"score":0.93,"confidence":0.68,"summary":"0 movements at EKCH vs 43 expected"}]
```

## Errors and edge cases
- Auth errors use HTTP 401/503 and the REST `detail` envelope; requests without valid auth do not initialize a session or invoke a tool.
- Invalid filters, limits, time ranges, baseline parameters, or unknown airfields produce MCP tool errors with concise useful messages; do not leak stack traces or local paths.
- Unknown event/evidence returns `event_not_found` / `evidence_not_found`; missing evidence file returns `evidence_file_missing`; hash mismatch returns `evidence_integrity_error`.
- Missing configured baseline source returns `baseline_unavailable`.
- Empty event/evidence content is not fabricated; missing or corrupt data is an error.
- `query_events` caps at 100 and defaults to 50. All filter criteria combine with AND, while values within one list combine with OR, matching `EventFilter` / REST.

## Tests
Use the installed SDK's real client protocol (`mcp.client.streamable_http.streamablehttp_client` + `mcp.ClientSession`), not direct calls to Python tool functions. Start the FastAPI app in-process with an ASGI-backed HTTPX client factory for the SDK so MCP initialize, `tools/list`, and `tools/call` traverse the mounted Streamable HTTP ASGI app. Use a temporary `Settings.data_dir`, actual `EventStore` and `EvidenceStore`, and a stub `BaselineSource` only for deterministic baseline rows.
- `test_mcp_streamable_http_mount_and_lifecycle`: use SDK client with `follow_redirects=False`; actual initialize/list/call requests succeed directly at `/mcp` with no redirect; assert `/mcp/mcp` returns 404; SDK reports exactly five tool names; lifespan starts and closes the session manager; legacy `/sse` path is absent.
- `test_mcp_rejects_missing_wrong_and_unconfigured_api_key`: unauthenticated and wrong-key initialize fail with 401; absent server key fails closed with 503; valid `X-API-Key` succeeds.
- `test_query_events_uses_shared_filter_and_store`: append multiple real events; protocol call filters by type, airfield, H3, score and inclusive overlap; compact keys/order match contract; limit 101 fails.
- `test_get_event_and_explain_event_from_store`: full serialized event preserves nulls; explanation includes baseline, evidence details and caveat; unknown ID is a tool error.
- `test_compare_to_baseline_uses_app_baseline_source`: inject deterministic Polars rows and assert JSON shape/window/order; unavailable source and invalid date range are tool errors.
- `test_get_evidence_returns_verified_json_geojson_and_png`: save actual JSON/GeoJSON/PNG evidence through `EvidenceStore`; protocol result contains metadata and actual content/image; unknown evidence and modified on-disk bytes fail with the documented tool error.
- `test_get_evidence_omits_oversized_json_fragment`: save JSON/GeoJSON over 100 KiB; MCP result contains metadata, `content_truncated: true`, and the authenticated REST path, with no JSON/GeoJSON content fragment; fetching that path with the same key returns the complete bytes and sha256 header.

## Out of scope
- Any change to CLAUDE.md §4.3 contract, REST endpoints or event schema.
- MCP writes, resources/prompts beyond the five tools, OAuth, alternate transports, a separate MCP process, new storage or HTTP calls back into the REST server.

## Review
APPROVE

Reviewer: independent review, round 2, 28 Nov 2026. Rechecked the revised 100 KiB evidence behavior against T09 and inspected the installed SDK (`mcp` 1.30.0) using `/tmp/cassini-venv/bin/python`. The evidence cap, authenticated REST fallback path, and oversized-content test resolve round 1. The SDK exposes the specified `FastMCP.streamable_http_app()` and `StreamableHTTPSessionManager.run()` APIs; the returned Starlette app's lifespan is `self.session_manager.run()`, so entering the manager through T11's outer `lifespan_hooks` is appropriate when mounted as a sub-application.

1. **(High, endpoint path) The default SDK route creates `/mcp/mcp`, not `/mcp`.** In installed SDK 1.30.0, `FastMCP.streamable_http_app()` registers its handler at `FastMCP.settings.streamable_http_path`, whose default is `/mcp`. Mounting that Starlette app at FastAPI `/mcp` therefore requires an additional inner path segment. This contradicts §4.3 and the spec's “exactly `/mcp`” requirement. Set `streamable_http_path="/"` when constructing `FastMCP` (and ensure the mounted app's root route accepts the SDK client's POST/GET/DELETE requests), or provide another implementation detail that makes the externally visible endpoint exactly `/mcp`; retain the test that connects there and assert `/mcp/mcp` is absent.

Auth semantics, tool names/arguments, compact result fields, shared filtering/stores, baseline validation, evidence verification, and PNG-as-`ImageContent` requirements otherwise align with the contract and reviewed code. Approve after the route-path correction is specified.

Orchestrator resolution, 28 Nov 2026: the implementation registers an ASGI `Route("/mcp", ...)` that preserves the original scope for the SDK's internal `/mcp` path. The protocol test connects to exact `/mcp`, checks the nested path is absent, and passes. The shared FastAPI lifespan runs the SDK session manager.

## Deviations
None.
