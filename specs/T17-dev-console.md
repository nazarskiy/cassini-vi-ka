# T17 Dev/Customer console (`python -m devconsole`)
Status: done
Brief: One standalone web page with a Dev | Customer mode switch. Dev mode is a developer console for the whole platform (REST, webhooks, MCP, A2A, data layer, live traffic recorder). Customer mode is a shallow alert view. It is a new process (`src/devconsole`) with a same-origin recording reverse proxy; it changes nothing in `src/seclayer` or `src/alertsapp`.

## Goal
- A developer can, from one page, exercise and inspect everything the platform offers today: events + evidence (with in-browser SHA-256 check), baselines, airfields, webhook subscriptions and signed deliveries, MCP tools, the A2A agent (card, skills, streaming, push), the layer's data directory, and every request/response/stream frame that passes through the console.
- A2A communication is trackable end to end: every JSON-RPC request, response, SSE frame and push notification (token check, dedupe) shown as a timeline per task.
- Customer mode is intentionally shallow: alert feed, read-only rules, an "Ask the layer" box, a link to the full alerts UI. No dev jargon.
- Zero build step: vanilla JS ES modules + one CSS file. Leaflet from unpkg is optional (fallback if it fails to load).
- Hard constraint: **no file under `src/seclayer`, `src/alertsapp`, `pyproject.toml`, `CLAUDE.md` or `specs/T16-a2a.md` is modified by this task.** The orchestrator adds `"src/devconsole"` to the wheel packages and force-includes `src/devconsole/static` in `pyproject.toml` (same pattern as `src/alertsapp/static`), and updates CLAUDE.md.
- The A2A tab targets the wire format that T16 verified for `a2a-sdk` 1.3.1 (JSON-RPC 2.0, protobuf JSON: PascalCase method names, `A2A-Version: 1.0` header, enum names like `TASK_STATE_WORKING`, parts without `kind`). It also supports the A2A 0.3 wire format through a selectable profile (the wording in CLAUDE.md §4.4 and the first brief used `message/send`). Unknown result shapes always render as raw JSON.

### How to run
```
export S=/tmp/claude-501/demo-smoke      # as in docs/demo/RUNBOOK.md (layer on 8210, alerts on 8211)
CONSOLE_LAYER_URL=http://127.0.0.1:8210 CONSOLE_LAYER_API_KEY=demo-key \
CONSOLE_ALERTS_URL=http://127.0.0.1:8211 CONSOLE_LAYER_DATA_DIR=$S/layer \
  .venv/bin/python -m devconsole          # http://127.0.0.1:8300/
```
For the real demo data use `CONSOLE_LAYER_DATA_DIR=./data`. Use `127.0.0.1`, not `localhost`, in `CONSOLE_LAYER_URL` (the layer's MCP Host allowlist may be set via `SECLAYER_MCP_ALLOWED_HOSTS`; httpx sends `Host: <host of CONSOLE_LAYER_URL>`, so that value must be in the allowlist if it is configured).

### Known limits (state them in the UI "About" line of Overview)
Recorded request bodies have `secret` and push `token` values replaced by `***` (the UI keeps its own copies in `localStorage`), so "Copy as curl" bodies need those re-entered.


Only traffic that goes through the console is recorded. Clients that talk to the layer directly (the scripted customer agent T16c, the alerts app, a direct `curl`) are invisible, except layer-to-console callbacks (webhooks and A2A push sent to console URLs). The Agent Card's interface URL points at the layer directly; to record a client, point it at `http://127.0.0.1:8300/proxy/layer` (the proxy forwards `/a2a`, `/mcp`, `/v1/**`).

## Files
Three parts, implemented in parallel. File sets do not overlap.

### T17a server (Python)
- create: `src/devconsole/__init__.py`, `__main__.py`, `settings.py`, `app.py`, `proxy.py`, `traffic.py`, `hooks.py`, `datainspect.py`
- create: `tests/devconsole/conftest.py` (no `__init__.py`, like other test dirs), `tests/devconsole/test_*.py` (names below)
- Does not create `src/devconsole/static/**` (owned by T17b/T17c). `app.py` mounts the directory if it exists.

### T17b UI shell + layer tabs + customer (JS/HTML/CSS)
Scope after review: Airfields is a table only, Baselines has no ratio panel, `dev-data.js` stays here.
- create: `src/devconsole/static/index.html`, `styles.css`
- create: `src/devconsole/static/js/core.js`, `dev-overview.js`, `dev-events.js`, `dev-baselines.js`, `dev-airfields.js`, `dev-webhooks.js`, `dev-data.js`, `customer.js`
- create: `tests/devconsole_js/core.test.mjs` (`node --test`)

### T17c agents tabs (JS)
- create: `src/devconsole/static/js/dev-a2a.js`, `dev-mcp.js`, `dev-traffic.js`, `jsonrpc.js`, `sse.js`
- create: `tests/devconsole_js/sse.test.mjs`, `tests/devconsole_js/jsonrpc.test.mjs` (`node --test`)

### Not touched by implementers
`pyproject.toml`, `CLAUDE.md`, `docs/**` (orchestrator adds a RUNBOOK section after verification), all of `src/seclayer`, `src/alertsapp`.

## Interfaces

### 1. Settings (`settings.py`, pydantic-settings, `env_prefix="CONSOLE_"`)
```python
class Settings(BaseSettings):
    layer_url: str = "http://127.0.0.1:8000"          # CONSOLE_LAYER_URL (strip trailing "/")
    layer_api_key: SecretStr | None = None            # CONSOLE_LAYER_API_KEY
    alerts_url: str = "http://127.0.0.1:8100"         # CONSOLE_ALERTS_URL
    public_url: str = "http://127.0.0.1:8300"         # CONSOLE_PUBLIC_URL: base the layer calls back on
    layer_data_dir: Path | None = None                # CONSOLE_LAYER_DATA_DIR (resolved at load; read-only use)
    host: str = "127.0.0.1"                           # CONSOLE_HOST
    port: int = 8300                                  # CONSOLE_PORT
    traffic_buffer: int = 500                         # CONSOLE_TRAFFIC_BUFFER (ge=10, le=5000)
```
URL validators: scheme http/https and a host, else `ValueError`. `__main__.py`: `uvicorn.run(create_app(Settings()), host, port)`; if `host` is not loopback (`127.0.0.1`, `::1`, `localhost`) log a WARNING "devconsole has no authentication and injects the layer API key; bind only to localhost".

### 2. `create_app(settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI`
`transport` is for tests (respx or `httpx.MockTransport`); both upstream clients are built with it. App state: `settings`, `traffic: TrafficRecorder`, `layer_client`, `alerts_client` (`httpx.AsyncClient(base_url=..., timeout=httpx.Timeout(10.0, read=None), follow_redirects=False)`), closed in lifespan. Static dir `src/devconsole/static` (via `Path(__file__).parent / "static"`) mounted at `/` with `StaticFiles(html=True)` **last**, only if it exists.

**Host/Origin guard** (middleware, applies to `/proxy/**` and `/console/api/**`, not to `/console/hooks/**`): the `Host` header's hostname (extracted with `urlsplit("//" + host).hostname`, which handles bracketed IPv6 such as `[::1]:8300`) must be one of `127.0.0.1`, `localhost`, `::1`, `settings.host`, or the hostname of `public_url`; else `421 {"code":"bad_host"}`. For non-GET/HEAD requests carrying an `Origin` header, its netloc must equal the `Host` header; else `403 {"code":"bad_origin"}`. (Stops DNS-rebinding and cross-site POSTs against a tool that injects the layer key.)

### 3. Proxy (`proxy.py`)
`/proxy/layer/{path:path}` and `/proxy/alerts/{path:path}`, any method (GET, POST, DELETE, PUT, HEAD, OPTIONS not needed). `path` is the string after the prefix `/proxy/<upstream>/`, percent-decoded once. Reject with 404 (`not_proxied`) when the decoded path: is empty, starts with `/`, contains any empty segment (`//`), a `.` or `..` segment, a backslash, any control character (code < 32 or 127, including `\n` and NUL), or a `:` in the first segment (scheme). Then match the allowlist with `re.fullmatch` (never `match`/`$`). The upstream URL is built as `base + "/" + "/".join(urllib.parse.quote(seg, safe="") for seg in decoded.split("/"))`, i.e. each decoded segment is re-percent-encoded, so a decoded `%3F`/`%23` (`v1/a%3Fb`) stays inside the path and cannot become a query or fragment. The query string is forwarded raw and unchanged (`request.url.query`).

| Upstream | Allowlist (regex on the path without leading slash) |
|---|---|
| layer | `^v1(/.*)?$`, `^mcp$`, `^a2a(/.*)?$`, `^\.well-known/agent-card\.json$`, `^openapi\.json$`, `^docs$` |
| alerts | `^api(/.*)?$` |

Anything else: `404 {"code":"not_proxied","message":"path not allowed"}` (still recorded as a TrafficEntry, `state:"error"`, `status:404`). Nothing in the request can choose another host.

Request headers forwarded (case-insensitive allowlist): `Accept`, `Content-Type`, `Mcp-Session-Id`, `Mcp-Protocol-Version`, `Last-Event-ID`, `A2A-Version`, `A2A-Extensions`, `X-API-Key` (layer only, see below). Everything else (Cookie, Origin, Referer, Host, Authorization, Accept-Encoding, hop-by-hop) is dropped; httpx sets `Host` from the upstream URL; send `Accept-Encoding: identity` so SSE and recording are not compressed.

**Key injection (layer only):** if the browser request has `X-API-Key`, forward that value. Else, if `layer_api_key` is set, set `X-API-Key` to it. Else send none (the layer answers 401/503; pass it through). The alerts upstream never gets a key. The key is never logged and never returned by any console endpoint.

Request body: read fully (cap 8 MiB, else `413 {"code":"body_too_large"}`), sent as bytes. Response: `client.send(request, stream=True)`; status and headers returned; headers returned are only `Content-Type`, `Content-Disposition`, `Content-Length` (when upstream is not SSE), `Mcp-Session-Id`, `X-Sha256`, `Location` (rewritten to a `/proxy/<upstream>` path if it is an absolute URL of that upstream, otherwise as is), `Cache-Control`, `Retry-After`, `WWW-Authenticate`, `ETag`, `Last-Modified`, `X-Content-Type-Options`. Body is streamed through a `StreamingResponse` chunk by chunk without buffering (`aiter_raw`), with `X-Accel-Buffering: no` and `Cache-Control: no-cache` added when `Content-Type` starts with `text/event-stream`. If the browser disconnects, the upstream response is closed (`aclose()` in `finally`) and the entry is finalised `state:"done"` with `note:"client_closed"`.

Upstream connect or read failure before the response starts: `502 {"code":"upstream_unavailable","message":"<upstream> at <url> not reachable: <ExceptionClass>"}` (entry `state:"error"`, `status:502`). Failure mid-stream: stream ends, entry `state:"error"`, `error:"<ExceptionClass>"`.

Recording happens by a tee around the upstream byte iterator (`traffic.py`, below). The proxy never parses or alters bodies except for recording.

### 4. TrafficEntry (shared by `traffic.py`, `hooks.py`, `dev-traffic.js`, `dev-a2a.js`)
```jsonc
{
  "id": "tr_00000042",          // "tr_" + 8-digit zero-padded seq; sortable
  "seq": 42,                    // monotonic int, starts at 1 per process
  "ts": "2026-11-28T12:30:01.120Z",   // request start (outbound) or receipt (inbound), UTC ISO 8601 with ms
  "direction": "outbound",      // "outbound" console->upstream | "inbound" upstream->console
  "upstream": "layer",          // "layer" | "alerts" | "console"  (inbound hooks: the sender, "layer")
  "channel": "a2a",             // "rest" | "mcp" | "a2a" | "webhook" | "a2a_push" | "other"
  "tag": null,                  // inbound hooks: the {tag} path segment; else null
  "method": "POST",
  "path": "/a2a",               // upstream path as forwarded ("/v1/events"); inbound: "/console/hooks/a2a-push/<tag>"
  "query": "limit=50",          // raw query string, "" if none
  "status": 200,                // int; null while "open" before headers are known
  "duration_ms": 12,            // null while open; for streams: total time until close
  "state": "done",              // "open" (streaming, not finished) | "done" | "error"
  "error": null,                // string when state == "error"
  "note": null,                 // e.g. "client_closed"
  "request_headers": {"content-type": "application/json", "x-api-key": "***"},   // headers AS FORWARDED upstream (after key injection), lower-case; x-api-key and authorization -> "***". x-api-key is present iff it was forwarded.
  "key_injected": true,         // true when the console added the configured layer key (browser sent none)
  "request_body": "{\"jsonrpc\":...}",   // text, capped 64 KiB (inbound hooks: 256 KiB); null if no body. Secrets redacted, see below
  "request_body_truncated": false,
  "request_body_size": 211,     // true size in bytes
  "request_body_b64": null,     // inbound hooks only, when the body is not valid UTF-8
  "response_headers": {"content-type": "application/json"},   // lower-case; set-cookie dropped; same redaction rule
  "response_content_type": "application/json",
  "response_body": "...",       // text, cap 64 KiB; null for binary (image/*, application/octet-stream) and when streaming SSE (frames carry it)
  "response_body_truncated": false,
  "response_body_size": 1024,   // bytes seen so far (grows while open)
  "binary": false,              // true when the response body was not stored (only size)
  "sse": false,                 // true when the response is text/event-stream
  "frames": [                   // SSE only; at most 500 frames kept (then "frames_dropped" counts the rest)
    {"i": 0, "t_offset_ms": 3, "event": "message", "id": null, "data": "{\"result\":...}", "raw": "data: {...}\n\n", "comment": false}
  ],
  "frames_dropped": 0,
  "jsonrpc": {"method": "SendMessage", "id": "1"},   // parsed from the request JSON when channel is a2a or mcp and the body is a JSON-RPC object (batch: first item); else null
  "jsonrpc_response": {"error": null}  // optional: for non-SSE JSON responses on a2a/mcp: {"error": {code,message}|null, "result_keys": [...]}; else null
}
```
Channel derivation: upstream layer: path `v1/**`, `openapi.json`, `docs` -> `rest`; `mcp` -> `mcp`; `a2a` or `.well-known/agent-card.json` -> `a2a`; upstream alerts -> `rest`; hooks: `webhook` (layer webhook receiver), `a2a_push`; anything blocked -> `other`.
Truncation: text is cut on a UTF-8 boundary at the cap; `*_truncated` set; `*_size` stays the true size. SSE `data` is the joined `data:` lines of one frame (spec: lines joined with `\n`). A comment-only frame (`: keepalive`) has `comment:true`, `event:null`, `data:""`.
Redaction. Headers: `x-api-key`, `authorization`, `proxy-authorization`, `cookie`, `set-cookie` -> `"***"`; **not** `x-a2a-notification-token` on inbound hooks (the UI compares it to the token it registered). Recorded **outbound request bodies** (channel `rest` or `a2a`, JSON that parses): recursively replace the value of any key named `secret` (for `/v1/subscriptions`) and any key named `token` (A2A push-notification config, in `configuration.taskPushNotificationConfig`/`pushNotificationConfig`/params of the push methods) with `"***"`, then re-serialise compactly; unparseable bodies are stored as is. This applies to the stored copy only; the bytes sent upstream are unchanged. "Copy as curl" therefore uses the redacted body (secrets must be re-entered); the UI keeps its own copies of secrets and tokens in `localStorage`. Inbound hook bodies are not redacted. Response bodies are not redacted (the layer never returns secrets).

### 5. `traffic.py`
```python
class TrafficRecorder:
    def __init__(self, capacity: int = 500) -> None: ...
    def start(self, **fields) -> TrafficEntryHandle      # creates the entry (state "open"), publishes "entry"
    def get(self, entry_id: str) -> dict | None
    def list(self, *, channel: str | None = None, upstream: str | None = None, tag: str | None = None,
             q: str | None = None, limit: int = 100) -> list[dict]     # newest first, summaries (see below)
    def clear(self) -> int                                # returns number removed; publishes "cleared"
    def subscribe(self) -> asyncio.Queue                  # SSE fan-out; maxsize 1000, drop-oldest when full
    def unsubscribe(self, q) -> None

class TrafficEntryHandle:
    def set_response(self, status: int, headers: Mapping[str, str]) -> None   # sets sse/binary flags from content-type
    def add_chunk(self, data: bytes) -> None              # stores text up to the cap, counts size; for SSE feeds the frame parser, appends frames, publishes "frame"
    def finish(self, *, error: str | None = None, note: str | None = None) -> None   # state, duration_ms, publishes "entry"
```
`list()` summaries are the entry **without** `request_body`, `response_body`, `request_body_b64`, `frames` (keep `frames_count`); `list(..., include_body=True)` returns full entries instead. `q` is a case-insensitive substring match on `path`, `query`, `method`, `jsonrpc.method`, `request_body` and `response_body`. Ring buffer: `collections.deque(maxlen=capacity)` plus an id->entry dict kept in sync when entries fall off. All access happens on the event loop (no locks); `add_chunk` is called from the proxy's async generator.

SSE frame parser (server side): incremental, per the SSE spec (`\n`, `\r\n`, `\r` line ends; a frame ends at a blank line; `field: value` with one optional leading space stripped; `event`, `id`, `data` (multiple joined by `\n`), `retry`, comment lines starting with `:`). A frame split across chunks is held until complete. `t_offset_ms` is measured from the entry start with `time.monotonic()`.

Endpoints (registered in `app.py`):
- `GET /console/api/traffic?channel=&upstream=&tag=&q=&limit=100&include=` -> `{"items": [...]}` newest first, `limit` 1..500. Default items are summaries. `include=body` returns full entries (adds `request_body`, `request_body_b64`, `request_body_truncated`, `response_body`, `frames`); use it with a small `limit` (<= 100 enforced when `include=body`, else 422).
- **Consumer rule (pinned for server and UI):** live `entry` SSE events and default list items carry summaries only. A UI consumer that needs bodies (Webhooks HMAC verification, A2A push matching, Traffic detail) fetches `GET /console/api/traffic/{id}` when it receives an `entry` event (state `done`) for a relevant channel, or uses `?include=body` for its initial list load. Subscribe-before-list: open `/console/api/traffic/stream` first, then do the initial list fetch, and upsert by `id` (`seq` breaks ties). A `frame` event for an `id` the client does not know is ignored.
- `GET /console/api/traffic/{id}` -> full entry (404 `{"code":"not_found"}`).
- `DELETE /console/api/traffic` -> `{"removed": n}`.
- `GET /console/api/traffic/stream` -> `text/event-stream`. Frames: `event: entry` + `data: <summary JSON>` when an entry is created and again when it finishes (clients upsert by `id`); `event: frame` + `data: {"id": "tr_..", "frame": <frame object>}` for each SSE frame of an open stream; `event: cleared` + `data: {}`; `: keepalive` every 15 s. Sends `retry: 3000` first. Route order: register `/traffic/stream` **before** `/traffic/{id}`.

### 6. Callback receivers (`hooks.py`)
- `POST /console/hooks/a2a-push/{tag}`: `tag` matches `^[A-Za-z0-9_-]{1,64}$` (else 404). Reads the raw body (cap 2 MiB; larger -> `413 {"code":"body_too_large"}` and the entry is still recorded with `request_body:null`). Records an inbound entry: `direction:"inbound"`, `upstream:"layer"`, `channel:"a2a_push"`, `tag`, all request headers lower-cased (nothing redacted except `authorization`, `cookie`), body text (cap 256 KiB; `request_body_b64` when not UTF-8), `status:200`, `state:"done"`. Returns `200 {"ok": true}`. No auth (the layer must be able to call it); it only stores.
- `POST /console/hooks/layer/{tag}`: same, `channel:"webhook"`. The server **does not verify** the signature. `request_body` is the exact received text so that `HMAC_SHA256(secret, utf8(request_body))` reproduces the layer's `X-Signature: sha256=<hex>`; when the body exceeds 256 KiB or is not UTF-8 the entry has `request_body_truncated:true` / `request_body_b64` and the UI marks it "not verifiable". Returns `200 {"ok": true}`.
- Hook paths are exempt from the Host/Origin guard.

### 7. Data inspector (`datainspect.py`; only when `layer_data_dir` is set, else every endpoint returns `{"configured": false}` with status 200)
Never writes; every path is resolved with `Path.resolve()` and must satisfy `is_relative_to(data_dir.resolve())` (symlinks pointing outside are skipped); file counting stops at 20 000 files per store (`"truncated": true`).
- `GET /console/api/data/summary` ->
```jsonc
{"configured": true, "data_dir": "/…/layer",
 "stores": [{"name":"events","path":"events","exists":true,"files":3,"bytes":48211,"newest_mtime":"2026-11-28T12:30:01Z","rows":42}, ...],
 "watchlist_meta": { ...content of watchlist.meta.json or null... }}
```
Stores in this order: `events/` (rows = sum of Parquet row counts via `pl.scan_parquet(glob).select(pl.len()).collect()`, lazily; `rows:null` on error or when the scan exceeds a 2 s budget for that store, `rows_timeout:true`), `evidence/`, `states/`, `cache/`, `baselines/` (rows likewise), `deliveries/` (rows = line count of the newest file, cheap), `backtest/`, plus the single files `watchlist.parquet` (rows) and `watchlist.meta.json`. Unknown store dirs are not listed. `newest_mtime` is ISO UTC.
- `GET /console/api/data/deliveries?event_id=&subscription_id=&limit=200` -> `{"configured":true,"items":[DeliveryRecord...]}` newest first, from `deliveries/deliveries-YYYY-MM-DD.jsonl`; files read newest first, from the end, at most 8 MiB scanned in total; lines that are not valid JSON are skipped; `limit` 1..1000. A `DeliveryRecord` is `{ts, delivery_id, subscription_id, event_id, attempt, outcome: delivered|will_retry|gave_up|cancelled|dropped, http_status, error, elapsed_ms, retry_in_s}` (see `src/seclayer/webhooks/deliverylog.py`; the log never contains secrets or URLs).
- `GET /console/api/data/backtest` -> `{"configured":true,"runs":[{"name":"final","files":[{"name":"summary.json","bytes":286886,"mtime":"…"}], "summary": {...}|null, "docs": [{"name":"README.md","text":"…(cap 64 KiB)"}]}]}`. One run per direct sub-directory of `backtest/`, sorted by name with `final` first. `summary` is built from `summary.json` (cap 5 MiB parsed) as `{run_id, schema_version, config, metrics, limitations, events: [{event_id, airfield, kind, status, hit, signed_onset_offset_minutes, truth_start, truth_end, archive_covered_hours, baseline_eligible_hours}]}`; `controls` and `data_manifest` are omitted (large). Missing/invalid summary -> `null`. `*.md` files in the run dir are returned in `docs`.

### 8. Config endpoint
`GET /console/api/config` ->
```json
{"layer_url":"http://127.0.0.1:8210","alerts_url":"http://127.0.0.1:8211","public_url":"http://127.0.0.1:8300",
 "layer_key_configured":true,"data_dir_configured":true,
 "push_url_base":"http://127.0.0.1:8300/console/hooks/a2a-push/",
 "webhook_url_base":"http://127.0.0.1:8300/console/hooks/layer/","version":"0.1.0"}
```
Never any secret; `layer_key_configured` is a bool. Static assets do not need to be present for this to work.

### 9. Frontend module contract (owned by T17b `core.js`; T17c imports from it)
All JS files are ES modules, no top-level access to `document`/`window`/`localStorage` at import time (guard with `typeof document !== "undefined"`) so that `node --test` can import them. They use `textContent`/DOM nodes only, never `innerHTML` with data. Every file must pass `node --check`.

```js
// ---- js/core.js exports ----
export const CONSOLE_VERSION = "0.1.0";

// HTTP. upstream: "layer" -> /proxy/layer{path}; "alerts" -> /proxy/alerts{path}; "console" -> /console{path}.
// path starts with "/", e.g. "/v1/events", "/api/alerts", "/api/traffic" (console).
// opts: { method="GET", query?: {k: v | v[]} (null/undefined skipped; arrays repeated), json?: any (sets Content-Type, JSON.stringify),
//         body?: BodyInit, headers?: Record<string,string>, signal?: AbortSignal,
//         as?: "json"|"text"|"blob"|"arraybuffer"|"none" (default: json when content-type is JSON, else text) }
// Adds X-API-Key from store "apiKey" when set and upstream is "layer". NEVER throws. No streaming mode (POST streams use js/sse.js postStream);
// with as:"arraybuffer" `data` is an ArrayBuffer, as:"blob" a Blob.
export async function api(upstream, path, opts = {}) -> {
  ok: boolean, status: number /*0 on network error*/, headers: Headers|null, data: any, ms: number,
  url: string, error: string|null /*network or JSON parse error text*/ }
export function proxyUrl(upstream, path, query)        // string URL (for links/EventSource); no key attached
export function parseJsonSafe(text) -> {ok, value, error}

// Server-Sent Events over GET (EventSource); POST streams use js/sse.js instead.
export function sseConnect(url, { onOpen, onEvent, onError }, opts = {}) -> { close() }
//   onEvent(name, dataParsed /*JSON if parseable else string*/, rawMessageEvent); `names`: opts.events = ["entry","frame",...] required (EventSource needs explicit names); "message" always included.

// Local storage (prefix "console.")
export const store = { get(key, dflt=null), set(key, value), remove(key), getJson(key, dflt=null), setJson(key, value) };
//   keys used: "mode" ("dev"|"customer"), "apiKey", "subs" (JSON {subscriptionId: {secret, tag, url, createdAt}}),
//   "a2a.tasks" (JSON array), "a2a.profile", "events.filter", "mcp.session" (not persisted across reload)

// Routing. Hash format:  #<mode>/<tab>?k=v&k2=v2   e.g. "#dev/a2a?explain=evt_01M8…", "#customer".
export function registerTab(def)       // def: { id, title, group: "dev"|"customer", order: number,
                                       //        mount(el, params), update?(params), unmount?() }
export function navigate(hash, params = {})   // sets location.hash; params merged into the query part; same-tab navigation calls def.update(params)
export function currentRoute() -> { mode, tab, params }
export function onRoute(fn) -> unsubscribe
export function start()                // called once by index.html after tab modules are imported: builds nav, header, pills, router
// Fixed tab ids/order: overview 10, events 20, baselines 30, airfields 40, webhooks 50, mcp 60, a2a 70, traffic 80, data 90; customer: id "customer", group "customer".

// UI helpers (pure DOM)
export function h(tag, attrs = {}, ...children) -> HTMLElement   // attrs: class, id, text, on{Click}, aria-*, data-*, value, hidden, … children: Node|string|null|array
export function renderJson(value, { collapsed = false, maxDepth = 6, copy = true } = {}) -> HTMLElement   // <details>-based tree in a <pre class="json">, with a Copy button
export function toast(message, kind = "info" /*info|ok|error*/, ms = 4000)
export function announce(message)      // writes to #live-region (aria-live polite)
export function copyText(text) -> Promise<boolean>
export function injectStyle(id, css)   // idempotent <style id="style-<id>"> in <head>, for tab-specific CSS
export function poll(fn, ms, { immediate = true } = {}) -> stop()   // pauses while document.hidden; fn may be async
export function loadLeaflet() -> Promise<any|null>   // resolves window.L after loading unpkg leaflet@1.9.4 css+js once; null on failure/timeout (8 s)
export function pill(state /*ok|warn|bad|muted*/, text) -> HTMLElement
export async function getConfig() -> object          // /console/api/config, fetched once and cached; includes push_url_base, webhook_url_base, layer_url, alerts_url, public_url
export function parseHash(hash) -> { mode, tab, params }     // "" -> {mode:"dev", tab:"overview", params:{}}; "#customer" -> {mode:"customer", tab:"customer", params:{}}
export function buildHash(mode, tab, params = {}) -> string  // inverse of parseHash
export function hasSubtle() -> boolean               // crypto.subtle available (secure context); sha256Hex/hmacSha256Hex reject with Error("crypto.subtle unavailable") otherwise

// Formatting
export function fmtTime(iso) -> "2026-11-28 12:30:01Z"  (UTC, seconds; "-" for null)
export function fmtAge(iso, now = Date.now()) -> "12 s ago" | "3 min ago" | "2 h ago" | "5 d ago" | "-"
export function fmtBytes(n) -> "1.2 KiB"; export function fmtMs(n) -> "12 ms"|"1.4 s"; export function fmtNum(x, digits = 2)
export function shortId(id) -> "evt_01M8GT…YC"

// Crypto (WebCrypto; localhost is a secure context)
export function randomToken(bytes = 16) -> hex string
export async function sha256Hex(data /*string|ArrayBuffer|Uint8Array*/) -> hex
export async function hmacSha256Hex(secret /*string*/, message /*string|Uint8Array*/) -> hex
export function timingSafeEqualHex(a, b) -> boolean
```

**WebCrypto needs a secure context** (localhost/127.0.0.1 qualify; a LAN IP over http does not). When `hasSubtle()` is false, the Events evidence check, Webhooks HMAC badge and token generation fall back as follows: `randomToken` uses `crypto.getRandomValues` (always available), SHA-256/HMAC badges show "unavailable (open the console on http://127.0.0.1:<port>)", and a one-line `.notice.warn` is shown on Overview.

**Tab registration:** each tab module calls `registerTab(...)` at import time and exports nothing else that other modules rely on, except where this spec says so. `mount(el, params)` receives the `#view` element (already emptied) and renders into it; it may return a cleanup function (also called after `unmount`). Core calls `unmount()` before mounting another tab and moves focus to the `#view` heading. `update(params)` is called when only the params change on the current tab (e.g. a second "Explain" click); if absent, core remounts.

**index.html loads tabs resiliently** (so parts can land independently):
```html
<script type="module">
  import { start } from "./js/core.js";
  const mods = ["dev-overview","dev-events","dev-baselines","dev-airfields","dev-webhooks","dev-mcp","dev-a2a","dev-traffic","dev-data","customer"];
  await Promise.allSettled(mods.map(m => import(`./js/${m}.js`).catch(e => console.error("tab failed", m, e))));
  start();
</script>
```
A missing tab gets a nav entry only if registered; core shows "This tab failed to load" for a hash that names an unregistered tab.

**Cross-tab navigation params** (the only inter-tab protocol):
| Target | Params | Meaning |
|---|---|---|
| `#dev/events` | `id` (event id), `ev` (optional evidence id) | open event detail (and evidence) |
| `#dev/a2a` | `explain=<event id>` | prefill composer with skill `explain_event`, id set; does not send |
| `#dev/a2a` | `text=<free text>` or `watch=<icao24>` | prefill free-text composer |
| `#dev/a2a` | `task=<task id>` | select that task's conversation |
| `#dev/mcp` | `tool=<name>`, `id`/`event_id`/`airfield`/… (any tool argument) | select tool and prefill argument form; does not call |
| `#dev/webhooks` | `event_id` | filter delivery log by event |
| `#dev/data` | `event_id` | filter delivery log by event |
| `#dev/traffic` | `id=<tr_…>` or `q=<text>` | select entry / set text filter |
Events detail "Explain via MCP" calls `navigate("#dev/mcp", {tool:"explain_event", id})`; "Explain via A2A" calls `navigate("#dev/a2a", {explain: id})`. Artifact tables in the A2A and MCP tabs link rows with `navigate("#dev/events", {id})`.

**DOM ids provided by `index.html` (T17b); other modules may rely on exactly these:**
`#app-header`, `#brand`, `#mode-switch` containing `button#mode-dev` and `button#mode-customer` (`aria-pressed`), `#pill-layer`, `#pill-alerts`, `#pill-a2a`, `#pill-mcp`, `button#btn-settings`, `dialog#settings-dialog` with `input#input-api-key` (type password, label "Layer API key override"), `button#btn-save-settings`, `button#btn-clear-key`, `button#btn-clear-traffic`, `button#btn-close-settings`, `nav#dev-nav` (core fills one `<a href="#dev/<id>" data-tab="<id>">` per registered dev tab; `aria-current="page"` on the active one; hidden in customer mode), `main#view` (`tabindex="-1"`), `#toast-region` (`role="status"`), `#live-region` (`aria-live="polite"`, visually hidden), `#boot-error` (hidden noscript-style message). `<html lang="en">`, a skip link to `#view`.

**CSS vocabulary (`styles.css`, T17b) available to all tabs:** layout `.view-head` (h1 + toolbar), `.toolbar`, `.panel` (+ `.panel-head`), `.grid` (+ `.cols-2/.cols-3`), `.split` (two panes, left list, right detail; stacks under 900 px), `.stack`; controls `.btn` (+ `.primary/.quiet/.danger`), `.field` (label above input/select/textarea), `.chips`, `.check`; data `table.data`, `.kv` (definition grid), `.mono`, `.muted`, `.pre` (wrapped monospace block), `pre.json`; status `.pill` (+ `.ok/.warn/.bad/.muted`), `.badge` (+ `.ok/.bad`), `.empty` (empty state), `.notice` (+ `.warn/.bad`); timeline `.timeline`, `.tl-item` (+ `.out/.in/.err`), `.tl-time`; `.visually-hidden`. Light theme tokens match `src/alertsapp/static/styles.css` (navy `#142638`, ink `#1b2938`, amber `#bd7918`, paper `#fff`, line `#dce2e7`, system font stack); the console is its own file, not an import of the alerts CSS. Tab-specific CSS goes through `injectStyle`. All controls have labels, visible `:focus-visible` outline (3 px amber), WCAG AA text contrast, `prefers-reduced-motion` respected, live regions (`aria-live="polite"`) on the traffic list, the A2A timeline and the customer alert feed, tables with `<th scope>` and `<caption class="visually-hidden">`.

### 10. `js/sse.js` and `js/jsonrpc.js` (T17c)
```js
// sse.js — pure, no DOM
export class SseParser { constructor(); push(textChunk) -> Frame[]; flush() -> Frame[] }
//   Frame = {event: string|null, id: string|null, data: string, retry: number|null, comment: boolean, raw: string}
//   Spec-compliant incremental parser (\n, \r\n, \r; multi-line data joined by "\n"; comment lines; frames split across chunks).
export async function postStream(url, { method="POST", headers, body, signal, onOpen, onFrame, onError, onClose })
//   fetch() + ReadableStream + TextDecoder({stream:true}) + SseParser. onOpen({status, headers}); onFrame(frame, tOffsetMs);
//   resolves when the stream ends; if the response is not text/event-stream it reads the body and calls onFrame once with a synthetic frame {event:"json", data:text}.

// jsonrpc.js — wire profiles and helpers; the A2A tab and customer.js depend on it
export const PROFILES = { v1: {...}, "v0.3": {...} };
//   profile = { id, methods: {send, stream, get, list, cancel, subscribe, pushSet, pushGet, pushList, pushDelete, extendedCard},
//               headers: {"A2A-Version":"1.0"} | {}, userRole, text(t), data(d), message(parts), sendConfig({push, returnImmediately}),
//               unwrap(result) -> {kind:"task"|"message"|"status"|"artifact"|"unknown", ...}, normalizeState(s), isTerminal(state) }
export function detectProfile(card) -> "v1" | "v0.3"      // v1 when card.supportedInterfaces is a non-empty array; else v0.3
export function buildRequest(profile, kind /*"send"|"stream"|…*/, params, id = randomId()) -> {jsonrpc:"2.0", id, method, params}
export function buildUserMessage(profile, { text, data }) -> message object (fresh messageId)
export function normalizeState(raw) -> "submitted"|"working"|"input-required"|"completed"|"canceled"|"failed"|"rejected"|"auth-required"|"unknown"
export function artifactSummary(artifact) -> {name, id, texts: string[], datas: any[], eventRows?: any[]}   // parts shape {text} | {data} (v1) or {kind:"text"|"data"} (v0.3)
export async function mcpProbe({ signal } = {}) -> { ok, status, serverInfo, protocolVersion, toolCount, sessionId, error }
//   the ONE implementation of MCP initialize (+ notifications/initialized + tools/list); used by the header pill (core.js), dev-overview.js and dev-mcp.js through `import("./jsonrpc.js")` (dynamic; a failed import shows the pill/panel as muted "unavailable")
export async function askLayer(text, { signal } = {}) -> { ok, state, text, taskId, error, raw }
//   One-shot SendMessage (non-streaming) via api("layer","/a2a") using the auto-detected profile (card fetched once and cached);
//   Errors become plain language in `error`: HTTP 401 -> "The layer rejected the console's key", JSON-RPC -32009 -> "The layer needs a newer agent protocol version", 502 -> "The layer is not reachable".
//   `text` = joined text parts of the artifacts, else of status.message, else of a Message result; used by customer.js through dynamic import().
```
Exact profile tables:

| | `v1` (T16, a2a-sdk 1.3.1) | `v0.3` |
|---|---|---|
| send / stream | `SendMessage` / `SendStreamingMessage` | `message/send` / `message/stream` |
| get / list / cancel | `GetTask` / `ListTasks` / `CancelTask` | `tasks/get` / `tasks/list` / `tasks/cancel` |
| subscribe | `SubscribeToTask` | `tasks/resubscribe` |
| push set/get/list/delete | `CreateTaskPushNotificationConfig` / `GetTaskPushNotificationConfig` / `ListTaskPushNotificationConfigs` / `DeleteTaskPushNotificationConfig` | `tasks/pushNotificationConfig/set` / `…/get` / `…/list` / `…/delete` |
| extended card | `GetExtendedAgentCard` | `agent/getAuthenticatedExtendedCard` |
| extra headers | `A2A-Version: 1.0` (required for stream and cancel) | none |
| message | `{messageId, role:"ROLE_USER", parts:[{text}|{data}]}` | `{messageId, role:"user", kind:"message", parts:[{kind:"text",text}|{kind:"data",data}]}` |
| send config, push | `configuration:{returnImmediately:true, taskPushNotificationConfig:{url, token}}` | `configuration:{blocking:false, pushNotificationConfig:{url, token}}` |
| result of send | `result.task` or `result.message` | `result` is the Task or Message itself (`kind` tells) |
| stream result | exactly one of `result.task`, `result.message`, `result.statusUpdate`, `result.artifactUpdate` | `result` with `kind` = `task`/`message`/`status-update`/`artifact-update` |
| states | `TASK_STATE_SUBMITTED, _WORKING, _INPUT_REQUIRED, _COMPLETED, _CANCELED, _FAILED, _REJECTED, _AUTH_REQUIRED` | `submitted, working, input-required, completed, canceled, failed, rejected, auth-required` |
| terminal | completed, canceled, failed, rejected | same |
| push body | unwrapped StreamResponse: one of `task`, `statusUpdate`, `artifactUpdate`, `message` | the Task/status/artifact event object with `kind` |
| push token header | `X-A2A-Notification-Token` | same |
| push set (existing task) params | best guess `{taskId, url, token}` (T16 does not pin the proto field layout; the raw editor template is editable) | `{taskId, pushNotificationConfig:{url, token}}` |
Notes the UI shows next to the profile selector: protobuf numbers in data parts arrive as floats (`5` is shown as `5.0`); a push is sent for every task event, only `artifactUpdate` carries events; `SendMessage` for a watch blocks until terminal unless `returnImmediately` is true (the composer sets it automatically for skill `watch` in non-streaming mode).

### 11. Module ownership (no overlap)
| File | Owner | Role |
|---|---|---|
| `index.html`, `styles.css`, `js/core.js` | T17b | shell, header, router, shared helpers |
| `js/dev-overview.js`, `dev-events.js`, `dev-baselines.js`, `dev-airfields.js`, `dev-webhooks.js`, `dev-data.js`, `customer.js` | T17b | one tab each |
| `js/dev-a2a.js`, `dev-mcp.js`, `dev-traffic.js`, `jsonrpc.js`, `sse.js` | T17c | agents tabs + wire helpers |
| `src/devconsole/*.py`, `tests/devconsole/**` | T17a | server |
| `tests/devconsole_js/core.test.mjs` | T17b | |
| `tests/devconsole_js/sse.test.mjs`, `jsonrpc.test.mjs` | T17c | |
Dependencies between parts: T17c imports `core.js` (T17b); `customer.js` (T17b) calls `import("./jsonrpc.js").then(m => m.askLayer(text))` and shows "Ask is unavailable" if the import fails; `dev-overview.js` and the core.js MCP pill call `import("./jsonrpc.js").then(m => m.mcpProbe())` (single MCP implementation, in T17c; a failed import shows "MCP check unavailable"); the agent-card fetch there is a plain `api()` call. T17b/T17c develop against the server contract above (mock with `python -m http.server` or by waiting for T17a); nobody edits another part's file.

## Behaviour

### T17a server
1. `create_app` builds the clients, recorder, guard middleware, routers (`/proxy`, `/console/api`, `/console/hooks`) and mounts static last. `GET /console/api/health` -> `{"ok":true}` (used by the UI to detect the console itself).
2. Proxy flow for each request: resolve upstream and allowlist (404 else) -> `handle = traffic.start(direction="outbound", upstream, channel, method, path, query, request_headers (redacted copy of what the browser sent), request_body …)` -> build upstream request (header allowlist, key rule) -> `send(stream=True)` -> `handle.set_response` -> stream via generator that calls `handle.add_chunk(chunk)` for each chunk and `handle.finish()` in `finally` (with `error=` on exception, `note="client_closed"` when the generator was cancelled).
3. JSON-RPC parsing (`channel` in `a2a`, `mcp`; request `Content-Type` JSON): `json.loads` of the body, tolerate failure (jsonrpc null). Also fill `jsonrpc_response` on `finish()` for non-SSE JSON responses (cap parse at 1 MiB).
4. Binary responses (`image/*`, `application/octet-stream`, anything not text, JSON, `application/geo+json`, `application/xml`, `text/*`): `binary:true`, body not stored, size counted. The bytes still stream to the browser.
5. Recorder SSE fan-out and endpoints as in §5. Hooks and data endpoints as in §6, §7. Config as in §8.
6. Logging: one INFO line per proxied request without headers or bodies; never log keys.
7. Startup log: the URLs, whether a key and a data dir are configured (booleans only), and the loopback warning.

### T17b UI shell + layer tabs + customer
**Header (core.js `start()`).** Brand "Security Event Layer · Console". Mode switch (`#mode-dev`/`#mode-customer`): sets `store "mode"` and the hash (`#dev/<last tab>` or `#customer`); initial mode comes from the hash, else the stored mode, else dev. Pills, refreshed every 10 s with `poll`, each with text and `aria-label`: `#pill-layer` from `GET /v1/health` (via `api("layer","/v1/health")`: ok -> "layer ok · N events", status `degraded` -> warn, no response -> bad "layer unreachable"); `#pill-alerts` from `/api/status` (`layer_connected` false -> warn); `#pill-a2a` from `GET /.well-known/agent-card.json` (200 -> ok "A2A card v<version>", 404 -> muted "A2A not available yet", other -> bad); `#pill-mcp` from `mcpProbe()` (ok -> "MCP ok · N tools"; Dev mode only; hidden in Customer mode). Settings dialog: password input for the layer API key override saved to `store "apiKey"` (sent as `X-API-Key` by `api()` and then used by the proxy instead of the configured key), clear-key button, "Clear recorded traffic" (`DELETE /console/api/traffic`, toast). Config is fetched once from `/console/api/config` into `core` state; exported getter `getConfig()` (add to exports: `export async function getConfig() -> object`). If `/console/api/config` fails, `#boot-error` is shown.

**Overview tab (`dev-overview.js`, id `overview`).** Auto-refresh every 10 s. Panels: (1) Layer: `/v1/health` (status, `last_ingest_at` with `fmtAge`, `events_total`), link to `/proxy/layer/docs` (OpenAPI); (2) Alerts app: `/api/status` (connected, `last_webhook_at`, `last_backfill_at`, `alerts_new`, `rules_total`, `last_error`), link to the alerts UI (`alerts_url`); (3) A2A: card name, version, interface URL, `capabilities.streaming/pushNotifications`, skill ids; 404 -> "A2A not available yet"; (4) MCP: `mcpProbe()` result (server name/version, protocol, tool count); (5) Data: `/console/api/data/summary` as tiles (name, files, size, rows, newest age), "not configured" when `configured:false`; (6) Endpoints: the config values and the push/webhook base URLs, plus the "only traffic through the console is recorded" note. Each panel shows its own error state and does not block the others.

**Events tab (`dev-events.js`, id `events`).** Left pane: filter form with every `EventFilter` field: `type` (checkboxes airport_disruption, watchlist_flight), `airfield` (comma list), `icao24` (comma list), `h3` (comma list), `bbox` (one input `minLon,minLat,maxLon,maxLat`), `since`/`until` (datetime-local interpreted as UTC, plus a "last 24 h" shortcut), `min_score`, `min_confidence`, `limit` (1..100, default 50). Submit -> `GET /v1/events` (arrays as repeated params, `bbox` as given); result table (time.start UTC, type, subject airfield/icao24/registration, score, confidence, summary) newest first; "Load more" uses `next_cursor`. Errors (401, 422 with `{detail:{code,message}}`) are shown inline in a `.notice.bad`. Filter persisted in `store "events.filter"`. Right pane detail (`GET /v1/events/{id}` or the clicked row): summary; score and confidence as two separate meters; `time` start/end/detected_at; `subject`; `location` (h3, point); baseline block (metric, observed, expected, ratio, window_days) when present; provenance (detector, run_id, sources with licence); `related` ids as links to detail; collapsible raw JSON via `renderJson`. Evidence list (kind, source, captured_at, declared sha256 short, "Open"): fetches `api("layer", "/v1/events/{id}/evidence/{ev_id}", {as:"arraybuffer"})`; shows header `X-Sha256`, the event's declared `sha256`, and the SHA-256 computed in the browser (`sha256Hex`) with a badge "match" (all three equal) or "MISMATCH" (`.badge.bad`). Rendering by content type: `application/geo+json` or JSON with `type:"FeatureCollection"` and `track` kind -> Leaflet map (`loadLeaflet()`; OpenStreetMap tiles `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with attribution; polylines for LineString, circle markers for Points, fit bounds; fallback when Leaflet is null: an inline SVG polyline plot with the label "schematic, no basemap" plus the coordinate list; same as the alerts UI). `coverage` kind (schema `airport_disruption_coverage@1`) is **never** drawn as a track: show formatted JSON and the note "Coverage evidence, not a flight track". `image/png` -> `<img>` from a blob URL (revoked on change). Other JSON -> `renderJson`. Buttons: "Explain via MCP", "Explain via A2A" (navigation protocol above), "Show webhook deliveries" (`#dev/webhooks?event_id=`). `update(params)` with `id` opens that event (fetching it when it is not in the list).

**Baselines tab (`dev-baselines.js`, id `baselines`).** Airfield `<select>` from `GET /v1/airfields`; metric `<select>` with `movements_per_hour`, `holds_per_hour` (default), `diversions_per_hour`, `go_arounds_per_hour` plus a free-text option (the server validates `^[a-z][a-z0-9_]{0,63}$`; `/v1/baselines` serves only these four from `data/baselines/series`); `since`/`until` (datetime-local UTC; default last 7 days; max 31 days, validated client side, the server returns 422 `invalid_range`). Load -> `GET /v1/baselines?airfield&metric&since&until` -> `{metric, window_days, series:[{t, observed, expected, ratio}]}`. Inline SVG chart (width 100 %, viewBox 960x300; no ratio sub-panel, ratio is in the table): expected as a line, observed as bars or points, time axis in UTC with ticks every N hours, y axis ticks, legend (no tooltips; the table below is the accessible equivalent), `<title>` and `<desc>` for accessibility. Table below: t, observed, expected, ratio (hours with ratio >= 3 highlighted). Empty series -> "No baseline series for this airfield/metric (baseline not built for this data dir)".

**Airfields tab (`dev-airfields.js`, id `airfields`).** `GET /v1/airfields` -> table only (icao, name, lon/lat, h3, and per row links "Events" -> `#dev/events` with the airfield filter set via `store "events.filter"` and "Baselines" -> `#dev/baselines?airfield=<icao>`). No map (Leaflet is used only for the evidence track map in the Events tab).

**Webhooks tab (`dev-webhooks.js`, id `webhooks`).** Sections: (1) Layer subscriptions: `GET /v1/subscriptions` table (id, url, filter summary, created_at, "has local secret" badge from `store "subs"`), delete with confirm (`DELETE /v1/subscriptions/{id}` -> 204); create form (url, filter editor = the same fields as the Events filter, secret >= 16 chars with a "generate" button using `randomToken(16)`) -> `POST /v1/subscriptions` body `{url, filter, secret}`; the secret is stored in `store "subs"` keyed by the returned id (the layer never returns it). (2) "Create test subscription to this console": url = `webhook_url_base + <tag>` where `tag = "t" + randomToken(6)`, secret = `randomToken(16)`, filter from the editor (default empty = all events); stores `{secret, tag, url}`; then the Received list filters on that tag. Warns when `public_url` is not reachable from the layer (they run on one machine in the demo; the layer must be able to POST to it). (3) Received deliveries: subscribe to `/console/api/traffic/stream` first, then `GET /console/api/traffic?channel=webhook&limit=100&include=body`; on each `entry` event of channel `webhook` (state done) fetch `GET /console/api/traffic/{id}` to get the body (consumer rule, §5); table: received time, tag, subscription_id, delivery_id, event.id, type, **signature badge**, **duplicate badge**. Verification: parse `request_body` JSON (`{subscription_id, delivery_id, event}`), look up the secret from `store "subs"` by `subscription_id` (else by tag), compute `hmacSha256Hex(secret, request_body)` and compare (`timingSafeEqualHex`) with the header `x-signature` after `sha256=`; badge `verified` / `INVALID signature` / `no local secret` / `not verifiable (body truncated or not UTF-8)`. Duplicate = the same `event.id` seen earlier in this list (shows count "x2", expected: at-least-once). Row click shows headers, raw body, parsed event (with a link to Events detail). (4) Delivery log (server side): `GET /console/api/data/deliveries?event_id=&subscription_id=&limit=200` as a table (ts, subscription, event, attempt, outcome, http_status, error, elapsed_ms) with filter inputs; "not configured" state when `configured:false`. `update({event_id})` sets the filter.

**Data tab (`dev-data.js`, id `data`).** Summary tiles from `/console/api/data/summary` (store, exists, files, size, rows, newest age) and `watchlist_meta` as a key-value list (entities, entities_with_icao24, built_at, opensanctions_version, licences); delivery log (same component as the Webhooks section; implemented in this file and re-implemented small in `dev-webhooks.js`, no shared import to keep files independent: either file may import `core.js` only); backtest: `GET /console/api/data/backtest`, run selector (default `final`), config block (`control_start/end`, `events`, `match_tolerance_seconds`), `metrics` rendered as key-value pairs (nested objects via `renderJson`), events table (event_id, airfield, kind, status, hit, signed_onset_offset_minutes, truth window, archive_covered_hours, baseline_eligible_hours) with status badges, `limitations` as a list, docs as preformatted text. `configured:false` -> explanatory empty state with the env var name.

**Customer mode (`customer.js`, id `customer`, group `customer`).** One calm page, plain language ("alerts", "rules", "Ask"). Sections: (1) Alerts feed: `GET /proxy/alerts/api/alerts?limit=50` (`AlertsPage {items, next_cursor, new_total}`; Alert: `{id, rule_id, rule_name, event_id, created_at, status:"new"|"ack", acked_at, event}`), filter New/All (`status=new`), each card shows rule name, event summary (`event.summary`), airfield/aircraft, time, score and confidence, state; "Acknowledge" -> `POST /api/alerts/{id}/ack` (update from the returned Alert; refresh counts from a fresh list); "Load more" via `next_cursor`. Live: `EventSource` on `/proxy/alerts/api/stream`; frames are `retry: 3000`, then per alert `id: alr_…`, `event: alert`, `data: <Alert JSON>`, and `: keepalive` comments; listen on the named event `alert`, upsert by `alert.id` (never overwrite an acknowledged REST row with a `new` snapshot), reconcile via REST on open/reopen and every 30 s while visible; connection indicator "Live"/"Reconnecting". New alerts announced through `announce()`. (2) Rules: `GET /api/rules` read-only list (name, target `{kind,value}`, event types, min score/confidence, enabled). (3) "Ask the layer": a text box and a button; sends the text through `askLayer(text)` (A2A `SendMessage`); shows the reply text, or the "input required" guidance text, or a short error; example chips ("events at EKCH last 24h", "watch icao24 4b1814" is NOT offered here because it opens a long-running task; use query examples only). (4) Link "Open the full alerts app" to `alerts_url`. No raw JSON, no ids shown except in a collapsed "details" element.

### T17c agents tabs
**MCP tab (`dev-mcp.js`, id `mcp`).** Minimal streamable-HTTP MCP client against `/proxy/layer/mcp` (the layer's MCP is slashless `/mcp`, stateless (`stateless_http=True`) and `json_response=True`, so replies are JSON and `Mcp-Session-Id` is usually absent; the client must still handle SSE replies and a returned session id). Steps in order, each logged in a small "Session" panel and visible in Traffic: `POST` JSON-RPC `initialize` (`protocolVersion:"2025-06-18"`, `capabilities:{}`, `clientInfo:{name:"devconsole",version}`) with headers `Content-Type: application/json`, `Accept: application/json, text/event-stream`; remember `Mcp-Session-Id` response header if present and send it, plus `Mcp-Protocol-Version: <negotiated>`, on later requests; `POST notifications/initialized` (no id; expects 202/200); `tools/list`; `tools/call` `{name, arguments}`. A response with `Content-Type: text/event-stream` is read with `postStream` and the JSON-RPC response matching the request id is taken from the frames; otherwise `application/json`. Tool picker (select) lists tools with description; the argument form is generated from `inputSchema`: `string` -> text, `integer`/`number` -> number, `boolean` -> checkbox, `array` of string -> comma list, `enum` -> select, `anyOf`/`oneOf` of simple types -> text with the first non-null type, required marked, defaults prefilled; unsupported shape or on user toggle -> raw JSON editor (textarea, validated). Empty optional fields are omitted. Result view for `CallToolResult`: `isError` shown as a red notice with the text; each content block: `text` -> if it parses as JSON then `renderJson` else preformatted text; `image` -> `<img src="data:<mimeType>;base64,<data>">`; `structuredContent` shown collapsed. `query_events` text blocks (one JSON row per block) additionally render as a table linking to Events detail. "Re-initialize" resets the session. Errors: network, JSON-RPC `error`, HTTP 401/403/421 (421 = MCP Host allowlist: show the hint "use 127.0.0.1 in CONSOLE_LAYER_URL or add the host to SECLAYER_MCP_ALLOWED_HOSTS"). `update({tool, ...args})` selects the tool and prefills the form (initializes lazily).

**A2A tab (`dev-a2a.js`, id `a2a`; the centrepiece).** Layout: left column (Card, Composer, Tasks), right column (Conversation), bottom (Raw editor).
1. **Agent Card viewer:** `GET /proxy/layer/.well-known/agent-card.json` (no key needed; sent anyway). Shows name, description, version, interface URL(s) and protocol binding/version (`supportedInterfaces` for v1, `url`/`protocolVersion` for 0.3), `capabilities` (streaming, pushNotifications as badges), `securitySchemes` (apiKey: header name), `securityRequirements`, input/output modes, skills (id, name, description, tags, examples as click-to-fill chips), raw card collapsible. 404 or network error -> `.empty` "A2A not available yet: the layer does not serve an Agent Card (T16 not deployed in this layer process)" and the Composer/Raw editor stay usable but disabled-by-default with a "try anyway" toggle. Profile selector (`auto`/`v1`/`v0.3`, `store "a2a.profile"`), "auto" uses `detectProfile(card)` (default `v1` when no card).
2. **Composer:** mode tabs "Structured" and "Free text". Structured: skill picker (`query_events`: EventFilter form (type checkboxes, airfield, icao24, h3, bbox, since, until, min_score, min_confidence as in the Events tab; fields empty -> omitted) + `limit` 1..100; `explain_event`: event id input (with a "pick from recent events" select filled from `GET /v1/events?limit=20`); `watch`: EventFilter form) builds the data part `{skill, filter?, id?, limit?}`; shown live as JSON preview. Free text: textarea with example chips `watch icao24 4b1814`, `events at EKCH last 24h`, `explain evt_…`, `registration XX-SYN01` (expected `input-required`, shows the guardrail). Delivery: radio `message send (one-shot)` / `message stream (SSE)`; checkbox "Push to this console": adds the profile's push config `{url: push_url_base + tag, token}` with `tag = "a" + randomToken(6)` and `token = randomToken(16)` stored with the task record; with push and skill `watch` in non-streaming mode `returnImmediately` is set. "Send" builds the JSON-RPC request with `buildRequest`, sends via `api("layer","/a2a", {json, headers: profile.headers})` (send) or `postStream("/proxy/layer/a2a", …)` (stream, header `Accept: text/event-stream`, profile headers, `X-API-Key` from store when set). Existing-task actions: "Set push config for this task" (profile `pushSet`; labelled **experimental** for v1 because the params layout is a guess), "Cancel" (`cancel`), "Refresh" (`get`), "Resubscribe" (`subscribe`, streams again).
3. **Tasks panel:** list of tasks known to this browser (`store "a2a.tasks"`: `{id, contextId, createdAt, label, mode, tag, token, lastState}`, max 50) plus tasks learned from any response/stream/push. Columns: short id, label, state badge (`normalizeState`), last update age. Selecting shows its conversation. State changes announced via `announce`. Buttons per row: Refresh, Cancel, "Resubscribe".
4. **Conversation view (per task):** a vertical timeline (`.timeline`, `aria-live="polite"`) of items in time order, each with relative time `+0.42 s` from the first item, a direction arrow, a kind label and a one-line summary; click expands raw JSON (`renderJson`):
   - `request` (console -> layer): method, id, redacted params summary;
   - `response`: result kind (task/message), state, or JSON-RPC `error` (code, message) in red; HTTP errors (401 `invalid_api_key`, 503 `auth_not_configured`, 502 `upstream_unavailable`) shown with their `{detail|code,message}`;
   - `stream frame` (one per SSE frame): `task` / `statusUpdate` (state, status message text) / `artifactUpdate` (artifact name, id) / `message`; with `final`/terminal marked;
   - `push received` (layer -> console): taken live from `/console/api/traffic/stream` (channel `a2a_push`) and initial `GET /console/api/traffic?channel=a2a_push&tag=<tag>`; matched to a task by the registered `tag` or the body's task id (`task.id`, `statusUpdate.taskId`, `artifactUpdate.taskId`, or v0.3 `taskId`/`id`); shows the body kind, a **token badge** (`token ok` when header `x-a2a-notification-token` equals the stored token, `token MISMATCH`, `no token`), and for artifact updates a **dedupe indicator** keyed by `artifact.artifactId` / `metadata.event_id` / `data.event.id` (`new` first time, `duplicate xN` after; also across stream and push of the same task, labelled by channel).
   - Artifacts rendering (`artifactSummary`): text parts as preformatted text; data parts: an `events` array of compact rows as a table (id, type, time.start, subject, score, confidence, summary) whose rows link to `#dev/events?id=`, a `{event:{…}}` data part as an event card (summary, type, score, confidence, link to Events detail), anything else via `renderJson`. Numbers like `1.0` are shown as received.
   Conversation items are kept in memory per task (cap 1000 per task) for the lifetime of the page; after a reload the Tasks list (from `store`) remains but timelines start empty (only pushes still in the server buffer are re-read via `GET /console/api/traffic?channel=a2a_push&tag=<tag>&include=body`). Push handling follows the consumer rule in §5: subscribe to `/console/api/traffic/stream` first, then list, and on each `entry` event of channel `a2a_push` (state done) fetch `GET /console/api/traffic/{id}` for the body.
5. **Raw JSON-RPC editor:** method `<select>` of templates for every method of the active profile (`send`, `stream`, `get`, `list`, `cancel`, `subscribe`, `pushSet`, `pushGet`, `pushList`, `pushDelete`, `extendedCard`) that fills a textarea with a complete request body (task id from the selected task), and a free body; "Send as POST" (streaming auto-detected from the response `Content-Type`) shows status, headers, body and frames, and adds items to the conversation when the response contains a task id.
6. **Params:** `update({explain})` -> structured/explain_event with id; `update({text})`/`{watch}` -> free text; `update({task})` -> select conversation.
7. Errors: 401 (key missing or wrong -> hint to set the key in Settings), card 404 (as above), `-32009 VERSION_NOT_SUPPORTED` (hint: profile must be `v1`, header `A2A-Version: 1.0`), non-JSON bodies (raw text shown), network drop mid-stream (item "stream closed", task stays `working`; use Resubscribe).

**Traffic tab (`dev-traffic.js`, id `traffic`).** Top: filters: channel select (all, rest, mcp, a2a, webhook, a2a_push, other), upstream select, status class (2xx/3xx/4xx/5xx/error/open), direction, text filter (`q`, applied server-side via the list endpoint and client-side to live entries), "Pause" (stop appending, buffer), "Clear" (`DELETE /console/api/traffic`), count. Initial load `GET /console/api/traffic?limit=200`; live via `sseConnect("/console/api/traffic/stream", {events:["entry","frame","cleared"]})`: `entry` upserts by id (keeps newest first), `frame` appends to the open entry's frame list when selected, `cleared` empties. List row: time, direction arrow (`→` outbound, `←` inbound), upstream, channel badge, method, path (+query), jsonrpc method, status, duration, size, state (open = pulsing dot, no animation under reduced motion); list is a `role="log"` region with `aria-live="polite"`, capped at 500 rows. Detail pane (`GET /console/api/traffic/{id}`, refetched when the entry finishes): request line, request headers table (key shown as `***`), request body (JSON pretty when parseable, truncation notice), response headers, response body (pretty JSON, text, or "binary, N bytes not stored"), SSE frames table (`#`, `+t_offset_ms`, event, id, data pretty) updating live, JSON-RPC summary. "Copy as curl": `curl -sS -X <method> '<proxy-independent upstream URL = config layer_url|alerts_url + path + query>' -H 'X-API-Key: $SECLAYER_API_KEY' -H 'Content-Type: …' -H 'A2A-Version: …' --data-raw '<request_body>'`, single-quote escaped; `-N` and `-H 'Accept: text/event-stream'` for SSE; inbound entries produce a curl against the console hook URL with the recorded headers except the token. `update({id})` selects an entry; `update({q})` sets the filter.

## Data examples
**Proxy exchange** (browser -> console -> layer) and its TrafficEntry (summary):
```
POST /proxy/layer/a2a   A2A-Version: 1.0   Content-Type: application/json
{"jsonrpc":"2.0","id":"1","method":"SendMessage","params":{"message":{"messageId":"m1","role":"ROLE_USER","parts":[{"text":"events at EKCH last 24h"}]}}}
```
The console sends `POST http://127.0.0.1:8210/a2a` with `X-API-Key: demo-key` (injected), `A2A-Version: 1.0`, `Content-Type`. Entry:
```json
{"id":"tr_00000007","seq":7,"ts":"2026-11-28T12:30:01.120Z","direction":"outbound","upstream":"layer","channel":"a2a","tag":null,
 "method":"POST","path":"/a2a","query":"","status":200,"duration_ms":38,"state":"done",
 "request_headers":{"a2a-version":"1.0","content-type":"application/json","x-api-key":"***"},
 "jsonrpc":{"method":"SendMessage","id":"1"},"response_content_type":"application/json","sse":false,"binary":false}
```
**SSE passthrough**: upstream sends `data: {"result":{"task":{...}},"id":"w1","jsonrpc":"2.0"}\n\ndata: {"result":{"statusUpdate":{...}},...}\n\n`; the browser receives the same bytes as they arrive; the entry has `state:"open"` then `"done"`, `sse:true`, `frames:[{i:0,t_offset_ms:11,event:null,data:"{\"result\":{\"task\"…",comment:false}, {i:1,…}]`, and the stream endpoint emitted `entry` (open), `frame` x2, `entry` (done).
**Push received**: layer POSTs `/console/hooks/a2a-push/a3f9c1d2e4b7` with header `X-A2A-Notification-Token: s3cr3t` and body `{"artifactUpdate":{"taskId":"55a2…","artifact":{"artifactId":"evt_01M8H0…","name":"event","parts":[{"text":"watchlist_flight: SYNTHETIC: XX-SYN01 …"},{"data":{"event":{"id":"evt_01M8H0…",…}}}],"metadata":{"event_id":"evt_01M8H0…"}}}}`. Entry: `direction:"inbound"`, `channel:"a2a_push"`, `tag:"a3f9c1d2e4b7"`, `request_headers["x-a2a-notification-token"]:"s3cr3t"`, `status:200`. The A2A tab shows `push received · artifactUpdate · token ok · new`; a retry of the same POST shows `duplicate x2`.
**Layer webhook received**: `POST /console/hooks/layer/t7a1b2c` header `X-Signature: sha256=<hex>` body `{"subscription_id":"sub_…","delivery_id":"dlv_…","event":{…}}`; UI: `hmacSha256Hex(secretFromStore, request_body) === hex` -> badge `verified`.
**Data summary** (`CONSOLE_LAYER_DATA_DIR=./data`): `{"configured":true,"data_dir":"/…/data","stores":[{"name":"events","exists":false,"files":0,"bytes":0,"newest_mtime":null,"rows":null},{"name":"states","exists":true,"files":812,"bytes":901234567,"newest_mtime":"2026-11-28T11:58:00Z","rows":null},{"name":"backtest","exists":true,"files":15,"bytes":1200000,"newest_mtime":"2026-11-28T12:09:00Z","rows":null},{"name":"watchlist.parquet","exists":true,"files":1,"bytes":40960,"newest_mtime":"…","rows":343}],"watchlist_meta":{"entities":342,"entities_with_icao24":201,"built_at":"2026-11-28T11:04:49.857379Z","opensanctions_version":"20261128074704-hyi"}}`.
**Backtest** (`data/backtest/final/summary.json`): `events` includes `{"event_id":"ekch-2025-09-22","airfield":"EKCH","status":"evaluated","hit":"true","signed_onset_offset_minutes":30.0}` and `{"event_id":"engm-2025-09-22","status":"insufficient_coverage","hit":""}`; the UI shows status badges and "hit" as yes/no/blank, never a computed rate of its own.

## Errors and edge cases
- Path traversal and SSRF: `/proxy/layer/../etc`, `/proxy/layer/%2e%2e/x`, `/proxy/layer//evil.com/x`, `/proxy/layer/http://evil/` -> 404; a non-allowlisted layer path such as `/proxy/layer/metrics` -> 404.
- Layer 401/503 (no or wrong key) pass through unchanged and are shown with the hint to set the key (UI) — the console never retries.
- Upstream down -> 502 `upstream_unavailable`; pills turn red; tabs show inline errors, never blank screens.
- `public_url` unreachable from the layer: callbacks never arrive; the Webhooks and A2A tabs show "no deliveries yet" plus the URL being used; no server-side reachability test.
- A2A not deployed (card 404): everything else works; the A2A tab shows the empty state, the pill shows "A2A not available yet".
- Large bodies: stored text capped (64 KiB / 256 KiB hooks), true size recorded; the browser still receives the full response. Ring buffer drops the oldest entry past `traffic_buffer`; `GET /console/api/traffic/{id}` for a dropped id -> 404 and the UI shows "entry no longer in buffer".
- Evidence integrity mismatch is displayed, not hidden (the layer itself returns 500 `evidence_integrity_error` in that case; show its body).
- Many open SSE streams: each traffic-stream subscriber has a bounded queue (drop-oldest); the proxy does not limit open streams (dev tool).
- Console restart clears traffic (in-memory only); `localStorage` keeps mode, key override, subscription secrets, task list.
- Secrets: the layer key override and subscription secrets live only in this browser's `localStorage`; the server stores neither (it sees the key override in `X-API-Key` request headers, redacted in the recorded entry).
- Leaflet CDN blocked: maps degrade to the SVG fallback; nothing else depends on external hosts. Fonts are system fonts.
- Time zones: all times UTC with a `Z`; datetime-local inputs are interpreted as UTC and labelled so.

## Tests
### T17a (`tests/devconsole/`, pytest + `httpx.MockTransport`/respx for upstreams; app via `httpx.AsyncClient(transport=httpx.ASGITransport(app=app))` or Starlette `TestClient`; SSE via an async generator mock response; no network, no real layer)
`conftest.py` fixtures (pinned):
- `make_app(layer_handler, alerts_handler=None, **settings)` -> `(app, client, traffic)` with an `httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8300")`; default settings `layer_url=http://layer.test`, `alerts_url=http://alerts.test`, `layer_api_key=SecretStr("srv-key")`, upstreams mocked with `httpx.MockTransport` passed as `transport=`. Use it for every test that does not need incremental streaming or disconnects (ASGITransport buffers whole responses).
- `live_console` (async, function scope): starts a real `uvicorn.Server(Config(app, host="127.0.0.1", port=<free port from socket bind to 0>, log_level="warning"))` in a background thread, waits until `server.started`, yields `(base_url, app, traffic)`, then sets `server.should_exit` and joins the thread. The app's upstream is a second tiny uvicorn app `fake_layer` (also on a free port, thread) whose SSE endpoint yields chunks with `await asyncio.sleep(0.05)` and records whether its generator was cancelled. Tests using it use `httpx.AsyncClient(timeout=5)` against `base_url` and read with `aiter_raw()`. Used by `test_sse_passthrough_records_frames`, `test_sse_client_disconnect_finalizes`, `test_traffic_stream_endpoint`.
- `raw_asgi_get(app, raw_path: bytes, headers=())` helper that builds an ASGI http scope with the exact `raw_path`/`path` and collects `(status, headers, body)`; used by traversal tests because httpx normalises `..` and `%2e%2e` client-side.
- `test_proxy_allowlist_404`: via `raw_asgi_get`, paths `/proxy/layer/metrics`, `/proxy/layer/../etc/passwd`, `/proxy/layer/%2e%2e/x`, `/proxy/layer/v1/./events`, `/proxy/layer//evil.test/x`, `/proxy/layer/http:/evil.test`, `/proxy/layer/mcp%0A`, `/proxy/layer/v1%5Cevents`, `/proxy/layer/` (empty), `/proxy/alerts/hooks/layer` -> all 404 `{"code":"not_proxied"}`, upstream handler never called, each recorded with `channel:"other"`, `state:"error"`.
- `test_upstream_path_is_reencoded`: GET `/proxy/layer/v1/a%3Fb%23c/events?x=1&x=2` -> upstream saw path `/v1/a%3Fb%23c/events` and raw query `x=1&x=2` (the `%3F` did not become a query). Plain `/proxy/layer/v1/events?type=a&type=b` forwarded verbatim.
- `test_proxy_allows_listed_paths`: GET `/proxy/layer/v1/events?type=airport_disruption&limit=5`, `/proxy/layer/mcp`, `/proxy/layer/a2a`, `/proxy/layer/.well-known/agent-card.json`, `/proxy/layer/openapi.json`, `/proxy/layer/docs`, `/proxy/alerts/api/alerts` -> 200 from the mock; upstream saw the exact path and query.
- `test_key_injection_when_browser_sends_none`: request without `X-API-Key` -> upstream received `X-API-Key: srv-key`.
- `test_browser_key_overrides_server_key`: request with `X-API-Key: browser-key` -> upstream received `browser-key`, never `srv-key`.
- `test_alerts_upstream_gets_no_key`: `/proxy/alerts/api/status` -> upstream request has no `X-API-Key` even when the browser sent one.
- `test_header_allowlist_and_hop_by_hop`: browser sends `Cookie`, `Origin`, `Authorization`, `Connection`, `Accept-Encoding: gzip`, `Mcp-Session-Id: s1`, `A2A-Version: 1.0`, `Last-Event-ID: 7` -> upstream sees only the allowlisted ones (+`Accept-Encoding: identity`), Host is the upstream host; response `Mcp-Session-Id`, `X-Sha256`, `Content-Type`, `Content-Disposition`, `Location` returned, `Set-Cookie` and `Transfer-Encoding` not.
- `test_redaction_in_traffic`: (a) request with `X-API-Key: browser-key` and `Authorization: Bearer x` -> stored `request_headers` has `"***"` for both, `key_injected:false`; (b) request without key -> forwarded upstream with `srv-key`, entry `request_headers["x-api-key"]=="***"` and `key_injected:true`; (c) the serialized entries (list, detail, stream frames) contain neither `browser-key` nor `srv-key` anywhere; (d) POST `/proxy/layer/v1/subscriptions` body `{"url":"http://x","filter":{},"secret":"s3cretsecretsecret1"}` -> upstream received the unmodified body, recorded `request_body` has `"secret":"***"`; (e) POST `/proxy/layer/a2a` with `params.configuration.taskPushNotificationConfig.token="tok-9"` -> upstream unmodified, recorded body has `"token":"***"` and not `tok-9`; (f) an inbound `a2a-push` hook keeps `x-a2a-notification-token` and its body untouched.
- `test_upstream_unreachable_502`: handler raises `httpx.ConnectError` -> 502 `{"code":"upstream_unavailable"}`; entry `state:"error"`, `status:502`.
- `test_sse_passthrough_records_frames` (uses `live_console`): fake layer streams three SSE frames in chunks that split a frame mid-line (`b"data: {\"a\"", b":1}\n\nevent: x\ndata: 2\n\n", b": keepalive\n\n"`) with small delays -> client receives identical bytes in order; recorder entry `sse:true`, `state:"done"`, `frames` = 3 (second has `event:"x"`, `data:"2"`; third `comment:true`), `t_offset_ms` non-decreasing; traffic-stream subscriber saw `entry` (open), `frame` x3, `entry` (done).
- `test_sse_client_disconnect_finalizes` (uses `live_console`): client closes the connection after the first frame -> upstream response closed, entry `state:"done"`, `note:"client_closed"`.
- `test_jsonrpc_parsed_for_a2a_and_mcp`: POST `/proxy/layer/a2a` body `{"jsonrpc":"2.0","id":"1","method":"SendMessage",…}` and POST `/proxy/layer/mcp` body `{"jsonrpc":"2.0","id":2,"method":"tools/list"}` -> entries `channel` `a2a`/`mcp`, `jsonrpc` `{method:"SendMessage",id:"1"}` / `{method:"tools/list",id:2}`; a non-JSON body gives `jsonrpc:null`, no error.
- `test_body_truncation_and_binary`: 200 KiB JSON response -> client gets all bytes, entry `response_body` 64 KiB, `response_body_truncated:true`, `response_body_size` 204800; `image/png` response -> `binary:true`, `response_body:null`, size correct; request body over 8 MiB -> 413.
- `test_ring_buffer_capacity`: capacity 10, 15 requests -> `list()` returns 10 newest (seq 6..15), `get("tr_00000001")` None; `DELETE /console/api/traffic` -> `{"removed":10}`, then empty list, stream got `cleared`.
- `test_traffic_include_body`: two a2a entries -> `GET /console/api/traffic?include=body` items contain `request_body`, `response_body`, `frames`; default items do not; `?include=body&limit=500` -> 422; `?include=nope` -> 422.
- `test_traffic_filters_and_order`: mixed channels -> `?channel=a2a` only a2a, `?q=SendMessage` matches by jsonrpc method and body, newest first, `limit` honoured.
- `test_traffic_stream_endpoint` (uses `live_console`): open `/console/api/traffic/stream` with a real client, make a proxied request -> stream yields `retry:` line then `event: entry` frames (created, finished) with JSON summaries without bodies; after reading them the client closes the stream and the subscriber is removed (`len(traffic._subscribers)==0` within 1 s).
- `test_a2a_push_receiver_records_raw_body_and_token`: POST `/console/hooks/a2a-push/abc123` with header `X-A2A-Notification-Token: tok-1`, body bytes `{"artifactUpdate":{"taskId":"t1"}}` -> 200 `{"ok":true}`; entry inbound, `channel:"a2a_push"`, `tag:"abc123"`, `request_headers["x-a2a-notification-token"]=="tok-1"` (not redacted), `request_body` equal to the exact text.
- `test_layer_webhook_receiver_body_is_byte_exact_for_hmac`: POST `/console/hooks/layer/t1` with body `{"subscription_id":"s","delivery_id":"d","event":{"summary":"naïve  ✓"}}` (two spaces, non-ASCII) signed with `hmac.new(secret, raw, sha256)`; `entry.request_body.encode("utf-8")` -> HMAC equals the header hex; the server did not verify (a wrong signature still returns 200).
- `test_hook_body_cap_413`: 2 MiB + 1 byte -> 413; entry recorded; exactly 2 MiB -> 200 and `request_body_truncated:true` (store cap 256 KiB), `request_body_size` 2097152.
- `test_hook_bad_tag_404`: `/console/hooks/a2a-push/bad tag!` and 65-char tag -> 404.
- `test_hook_non_utf8_body_b64`: body `b"\xff\xfe{}"` -> `request_body_b64` set, `request_body` null.
- `test_host_guard`: `Host: evil.example` on `/proxy/layer/v1/health` -> 421; `Host: [::1]:8300` -> passes (IPv6 bracket parsing); `Host: 127.0.0.1.evil.example` -> 421; on `/console/hooks/layer/t1` -> 200; POST with `Origin: http://evil.example` and `Host: 127.0.0.1:8300` -> 403; same-origin Origin -> passes.
- `test_data_inspector_unconfigured`: no data dir -> `/console/api/data/summary`, `/deliveries`, `/backtest` all `{"configured": false}` with 200.
- `test_data_summary_row_budget`: monkeypatch the parquet row counter to sleep past the budget -> that store returns `rows:null`, `rows_timeout:true`, the response still arrives.
- `test_data_summary`: tmp dir with `events/part-0.parquet` (3 rows written with polars), `watchlist.parquet` (2 rows), `watchlist.meta.json`, `evidence/x/a.json` -> summary lists them with correct `files`, `bytes`, `rows` (3, 2), `watchlist_meta` content; `states` missing -> `exists:false`.
- `test_data_deliveries_tail_and_filters`: two jsonl files (two days) with 5 records and one corrupt line -> newest first, corrupt skipped, `?event_id=` and `?subscription_id=` filter, `?limit=2`.
- `test_data_backtest_summary`: tmp `backtest/final/summary.json` (with `controls` and `data_manifest` large keys), `backtest/perday-x/summary.json`, a `README.md` -> runs `final` first, `summary` has only the allowed keys and compact `events`, docs text returned; invalid JSON summary -> `summary:null`.
- `test_data_dir_traversal_rejected`: a symlink `backtest/evil -> /etc` and a request with crafted `event_id`/names never leaves the data dir; unit-test the helper `safe_child(root, rel)` raising `ValueError` for `../x`, absolute paths and symlink escapes; the symlinked run dir is skipped from the listing.
- `test_data_endpoints_never_write`: snapshot of the tree (names, sizes, mtimes) before and after calling all data endpoints is identical.
- `test_config_never_leaks_secret`: `CONSOLE_LAYER_API_KEY=srv-key-xyz` -> `/console/api/config` JSON has `layer_key_configured:true`, `push_url_base`, `webhook_url_base`, and the string `srv-key-xyz` appears in no console response (config, traffic list/detail/stream after proxied calls, error responses).
- `test_settings_defaults_and_validation`: defaults as in §1; bad URL scheme -> `ValidationError`; non-loopback host triggers the warning log (caplog) from the startup helper.
- `test_static_mounted_last`: with a tmp static dir containing `index.html`, `GET /` -> 200 HTML, `GET /console/api/health` still JSON (route precedence); without the static dir the app still starts.
- `test_static_entrypoint_files_exist` (integration, skipped when `static/index.html` is absent): every `js/*.js` module named in the `mods` list of `index.html` plus `core.js`, `sse.js`, `jsonrpc.js` and `styles.css` exists and `GET`s with 200 and a JS/CSS content type.

### T17b / T17c JS unit tests (`node --test tests/devconsole_js/`, skipped by the orchestrator if `node` is missing)
- `core.test.mjs` (T17b): `sha256Hex("abc")` equals `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad`; `hmacSha256Hex("key","The quick brown fox jumps over the lazy dog")` equals `f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8`; `timingSafeEqualHex` true/false; route parser: `parseHash("#dev/a2a?explain=evt_1&x=a%20b")` -> `{mode:"dev", tab:"a2a", params:{explain:"evt_1", x:"a b"}}`, `"#customer"` -> `{mode:"customer", tab:"customer", params:{}}`, `""` -> `{mode:"dev", tab:"overview", params:{}}`; `buildHash` round-trips; `fmtAge`, `fmtBytes`, `fmtTime(null)==="-"`; `randomToken(16)` is 32 hex chars and differs between calls; with `globalThis.crypto.subtle` deleted `hasSubtle()` is false and `sha256Hex` rejects with `crypto.subtle unavailable`; importing `core.js` in Node does not throw. (`parseHash`/`buildHash` are in the §9 export list.)
- `sse.test.mjs` (T17c): feeding `"data: a\n\ndata: b\ndata: c\n\n"` in one chunk -> two frames, second `data:"b\nc"`; a frame split across chunks at every byte offset yields the same frames; `\r\n` and `\r` line ends; `event:`/`id:`/`retry:` fields; comment frame `: keepalive` -> `comment:true`; `flush()` returns an unterminated final frame only if it has data.
- `jsonrpc.test.mjs` (T17c): `mcpProbe` against a stubbed `fetch` (JSON reply and SSE reply, with and without `Mcp-Session-Id`); `askLayer` maps a 401 stub to the plain-language error and a `-32009` JSON-RPC error likewise; `buildRequest(PROFILES.v1,"send",…)` method `SendMessage`; v0.3 `message/send`; `buildUserMessage` shapes per profile (no `kind` in v1 parts, `kind` in v0.3); `normalizeState("TASK_STATE_INPUT_REQUIRED")==="input-required"`, `normalizeState("working")==="working"`, unknown -> `"unknown"`; `detectProfile({supportedInterfaces:[{url:"x"}]})==="v1"`, `detectProfile({url:"x",protocolVersion:"0.3.0"})==="v0.3"`, `detectProfile(null)==="v1"`; `unwrap` for `{task:{…}}`, `{statusUpdate}`, `{artifactUpdate}`, `{message}`, an unknown object -> `kind:"unknown"`; `artifactSummary` on the T16 query artifact (text part + data part with `events` array) -> `texts`, `datas`, `eventRows` of length 1.

### UI verification (all three parts; run by each implementer for its files, then by the orchestrator end to end)
1. `node --check` on every `src/devconsole/static/js/*.js` (skip with a stated reason if `node` is not installed; `/opt/homebrew/bin/node` exists on the dev Mac).
2. `node --test tests/devconsole_js/`.
3. Serve and fetch: start the console against a mock or real layer; `curl -s -o /dev/null -w '%{http_code} %{content_type}\n'` for `/`, `/styles.css`, and each `/js/*.js` -> 200 with HTML/CSS/JS types.
4. Smoke through the proxy against a **real layer run per `docs/demo/RUNBOOK.md`** (layer 8210 with `--demo-replay XX-SYN01 --demo-replay-delay-s 60 --demo-replay-every-s 120`, alerts 8211, console 8300): `curl 127.0.0.1:8300/proxy/layer/v1/health` returns the layer health; `curl 127.0.0.1:8300/console/api/traffic` shows that call with `x-api-key` `***`; the POST `initialize` to `/proxy/layer/mcp` works with `127.0.0.1:8300/proxy/layer/mcp`; create a test subscription to the console via the UI or `curl -X POST /proxy/layer/v1/subscriptions` (url `http://127.0.0.1:8300/console/hooks/layer/<tag>`), wait for the replay: the console records the signed delivery and `hmac(secret, request_body)` equals `X-Signature`; `GET /proxy/layer/.well-known/agent-card.json` returns the card when T16 is deployed, else 404 (UI shows "A2A not available yet"); when A2A is deployed, a `SendStreamingMessage` through the proxy streams frames and Traffic shows them with offsets, and a push-configured watch delivers pushes that the A2A timeline shows with token ok. Report what was actually run versus not verified; browser rendering is verified manually or with the built-in browser if available, otherwise stated as not verified.

## Out of scope
- Any change to the layer, the alerts app, `pyproject.toml`, CLAUDE.md (orchestrator does the packaging and docs).
- Authentication beyond the dev API-key passthrough; multi-user; TLS.
- Persisting traffic across restarts; exporting HAR; recording traffic of clients that bypass the console (state the limit in the UI).
- Changing or creating alert rules from the console (Customer mode rules are read-only; the full alerts UI does that); acknowledging alerts is allowed.
- Editing layer data; any write to `CONSOLE_LAYER_DATA_DIR`.
- A bundler, npm, TypeScript, charting library, map tile proxy; unpkg Leaflet and OpenStreetMap tiles are optional online conveniences.
- Server-side HMAC or token verification (the UI does it with WebCrypto on purpose).
- A2A features T16 does not offer (extended agent card with auth, `ListTasks` paging UI); the raw editor still lets a developer try them.

## Review
**Verdict: CHANGES** (3 blocking, 9 minor). Checked against T16 (methods, `A2A-Version`, enums, push body and token header, card fields all match), the layer REST/MCP code (stateless, json_response, Host allowlist only when configured), the alerts app (paths, `AlertsPage`, `StatusOut`, SSE frames `id/event: alert/data`, `retry: 3000`, keepalive) and `DeliveryRecord` / `deliveries-YYYY-MM-DD.jsonl` (matches). No file overlap found between T17a/b/c and nothing touches src/seclayer, src/alertsapp or pyproject.

Blocking
1. Traffic summaries have no bodies, but three consumers need them (§5 `list()`, §9 Webhooks, A2A push, A2A rebuild). The Webhooks tab must HMAC `request_body`; the A2A tab must read push bodies (task id, artifact id, event id) and rebuild requests/frames from `?channel=a2a`. `GET /console/api/traffic` and the live `entry` SSE events return summaries only, so the spec forces an unspecified N+1 detail fetch. Fix: pin one mechanism, e.g. `GET /console/api/traffic?include=body` (adds `request_body`, `request_body_b64`, `request_body_truncated`, `response_body`, `frames`; default limit stays 100) plus a stated rule "on an `entry` SSE event for channel webhook/a2a_push the tab fetches `/console/api/traffic/{id}`". Add a server test for it.
2. Test feasibility (§Tests T17a): `httpx.ASGITransport` buffers the whole response and cannot simulate a client disconnect, so `test_sse_passthrough_records_frames` (incremental delivery, delays), `test_sse_client_disconnect_finalizes` and `test_traffic_stream_endpoint` (infinite stream, would hang) cannot be written as described. Fix: state that these tests either drive the ASGI app directly with custom `receive`/`send` callables (disconnect = `http.disconnect` message) or run uvicorn on an ephemeral port in a thread with a real `httpx.AsyncClient`; put that in `conftest.py` (`live_server` fixture). Also path-traversal tests need a raw ASGI scope (httpx normalises `..` and may normalise `%2e%2e` client-side); say so.
3. Proxy path handling is ambiguous (§3): `{path:path}` yields e.g. `/evil.test/x` for `/proxy/layer//evil.test/x`, so "decoded path containing `//`" must be defined on the string after the prefix and a leading `/` rejected. Also `re.match` with `$` accepts a trailing newline (`mcp\n`). Fix: use `fullmatch`, reject any control character (not just NUL), reject a leading `/`, and build the upstream URL by percent-encoding the decoded path (`urllib.parse.quote(path, safe="/")`) so a decoded `%3F`/`%23` cannot turn into a query/fragment (`v1/a%3Fb`). Add those cases to `test_proxy_allowlist_404`.

Minor
4. Secrets in traffic (§4 redaction): headers only. `POST /v1/subscriptions` bodies carry the HMAC `secret`, and A2A push configs carry the `token`, in recorded `request_body` and "Copy as curl". Decide and state it: either redact top-level JSON key `secret` in recorded request bodies for `/v1/subscriptions` (and leave the token visible since the UI needs it), or explicitly accept it as dev tool and add it to About text. Extend `test_redaction_in_traffic` accordingly.
5. §4 `request_headers` "redacted copy of what the browser sent" vs the injected server key: state whether the entry records forwarded headers (then `x-api-key:"***"` appears even when injected) or browser headers. The test only says the key is absent; pin it ("`x-api-key` present as `***` iff forwarded").
6. §9 `core.js` export list omits `getConfig`, `parseHash`, `buildHash` (added in prose in Behaviour/Tests). T17c needs `getConfig` (push_url_base). Move all three into the §9 block; also state `api()` has no streaming mode (T17c uses `postStream`) and that `api()` returns `data` as ArrayBuffer for `as:"arraybuffer"`.
7. Duplicate MCP/card probing: `core.js` pill, `dev-overview.js` and `dev-mcp.js` each implement MCP `initialize`; name one small helper in `core.js` (`mcpProbe()`) or accept it explicitly. Low risk but three divergent copies.
8. Host guard (§2): hostname extraction must handle bracketed IPv6 `[::1]:8300` (use `urlsplit("//"+host).hostname`); say so, and add it to `test_host_guard`. WebCrypto needs a secure context: if `public_url`/browser host is a LAN IP, `sha256Hex`/HMAC are unavailable; add a UI notice and a core test for the missing `crypto.subtle` case.
9. Response header allowlist (§3) omits `ETag`, `Last-Modified`, `Content-Encoding` (fine since identity) and `WWW-Authenticate`; evidence uses `X-Sha256` (kept). Add `WWW-Authenticate` if the layer ever sends it; low impact.
10. Stream/list race (§5): after connecting to `/console/api/traffic/stream`, clients do the initial list fetch; entries created in between can be missed. Say: subscribe first, then fetch the list and upsert by `id`/`seq`. Also pin `frame` events for an `id` not yet known: ignore.
11. Scope (§7): `rows` via Parquet scans of `states/` is excluded, good, but `events` and `baselines` row counts on large dirs can be slow; require a 2 s budget or cache per request mtime. T17a is otherwise about 2 h; T17b is over budget (Overview, Events with map and evidence viewer, Baselines SVG chart, Airfields map, Webhooks with 4 sections, Data, Customer with SSE, plus core): recommend cutting the Airfields Leaflet map (table only) and the Baselines ratio sub-panel, or moving `dev-data.js` + `dev-airfields.js` to T17c, which is lighter (but keep the zero-overlap table updated). T17c's A2A tab (task timeline with push matching and dedupe, rebuild from traffic on reload, raw editor with 11 templates) is also large: cut "rebuild from traffic on reload" and "Resubscribe" template editing first.
12. `jsonrpc.js` v1 `pushSet` params are a stated guess (T16 does not pin it). Acceptable only because the raw editor is editable; mark the Set-push button as experimental and tie the UI test to nothing. Customer-side `askLayer` should surface `-32009`/401 as plain-language errors (customer text says "short error" only).


### Revision 1 (spec writer, after round 1)
1. Bodies: `?include=body` added to the list endpoint (limit <= 100); consumer rule pinned in §5 (fetch `/console/api/traffic/{id}` on `entry` events; Webhooks and A2A sections reference it); `test_traffic_include_body`.
2. Tests: `live_console` (real uvicorn thread + fake layer) and `raw_asgi_get` fixtures pinned in `conftest.py`; the three streaming tests and the traversal tests use them.
3. Proxy path: fully defined (reject empty/`.`/`..` segments, leading `/`, control chars, backslash, scheme colon; `fullmatch`; per-segment re-encoding; raw query); new tests `test_upstream_path_is_reencoded` and extra cases in `test_proxy_allowlist_404`.
4. Secrets: recorded request bodies redact `secret` and push `token` (recursive), curl uses the redacted body; `test_redaction_in_traffic` extended; limit noted in About.
5. `request_headers` are the forwarded headers; `key_injected` flag added; test pinned.
6. `getConfig`, `parseHash`, `buildHash`, `hasSubtle` moved into the §9 export block; `api()` has no streaming mode and returns ArrayBuffer/Blob for `as`.
7. One MCP implementation: `mcpProbe()` in `jsonrpc.js`; header pill, Overview and MCP tab use it; the Overview-no-dependency statement is replaced.
8. IPv6 Host parsing and tests; secure-context rule and fallbacks, plus a core test for missing `crypto.subtle`.
9. Response header allowlist gains `WWW-Authenticate`, `ETag`, `Last-Modified`.
10. Subscribe-before-list and ignore-unknown-`frame` rules pinned in §5.
11. Cuts: Airfields table only, Baselines ratio panel dropped, A2A "rebuild from traffic" dropped (push re-read only), 2 s row-count budget with test; `dev-data.js` stays in T17b.
12. v1 push-set button labelled experimental; `askLayer` maps 401/-32009/502 to plain-language errors (test added).

### Re-review 1 (reviewer)
**Verdict: APPROVE.** All 12 issues are resolved in the spec body, not just in the Revision list (checked: §5 include=body and consumer rule, §3 path rules, §4 redaction plus `key_injected`, §9 exports `getConfig/parseHash/buildHash/hasSubtle/mcpProbe`, `live_console` and `raw_asgi_get` fixtures, `test_traffic_include_body`, `test_data_summary_row_budget`, Host IPv6 tests, scope cuts). No file-ownership overlap introduced; test names are consistent. 0 blocking, 3 minor, all fixable by the implementer without asking:
1. (minor) §Behaviour T17a step 2 still says `request_headers (redacted copy of what the browser sent)`; §4 now says forwarded headers plus `key_injected`. Implement §4 (record the forwarded headers).
2. (minor) The §5 `TrafficRecorder.list(...)` signature has no `include`/full-body option; add e.g. `full: bool = False` (the endpoint's `include=body` maps to it).
3. (minor) The MCP tab section (`dev-mcp.js`) does not say it calls `mcpProbe()` for the initialize and tools/list steps while §10 says it does, and it also needs the session id and `Mcp-Protocol-Version` for `tools/call`. Pin: `mcpProbe()` returns `sessionId` and `protocolVersion`, and `dev-mcp.js` reuses them for `tools/call` rather than re-initializing.

## Deviations
- T17b: `core.js` writes `store` values under the `console.` prefix and also uses keys `devTab` (last dev tab) and `baselines.airfield`, beyond the keys listed in section 9.
- T17b: `registerTab` `mount()` may return a cleanup function or a promise of one; `unmount()` is optional and is called before the cleanup.
- T17b: customer mode shows `#pill-a2a` and `#pill-mcp` hidden (both), not only the MCP pill, to keep the customer header calm.
- T17b: the Baselines chart renders observed as bars and expected as a line with an HTML legend (colours #257de0 / #c46a00, validated with the dataviz script, no tooltips as specified).
- T17b: Events filter helper `filterToQuery` and `mountEvents` are exported from `dev-events.js` (not used by other modules; the Webhooks and Data tabs re-implement their small pieces as specified).
- T17b: header pills and Overview call `mcpProbe()` through dynamic `import("./jsonrpc.js")` (T17c); when the module is missing the pill shows "MCP unavailable" / the panel "MCP check unavailable". Browser rendering was not verified (no browser run), only syntax, node tests and HTTP 200 for the static files.
- T17c: `jsonrpc.js` does not import `core.js` (own fetch to `/proxy/layer/...`, API key override read from `localStorage` key `console.apiKey`, the same value `core.js` store uses), so it is importable in node and tests stub `globalThis.fetch`. Reason: the spec requires node-importable with injected fetch; `askLayer` therefore does not call `api()` but sends the same request.
- T17c: MCP/askLayer SSE replies are read with `res.text()` + `SseParser` instead of `postStream` (replies end after the response); streaming A2A and raw editor use `postStream`.
- T17c: extra exports beyond §10: `mcpRequest`, `getProfile`, `artifactDedupeKey`, `isTerminal`, `resetAskCache`, `randomId`, `MCP_PROTOCOL_VERSION`, `buildCurl` (dev-traffic.js); `mcpProbe()` also returns `tools` and `steps`; profiles have `pushSetParams(taskId, push)`. Tab CSS is injected via `injectStyle` ids `mcp`, `traffic`, `a2a`.
- T17c: the A2A push monitor starts on first A2A tab mount and keeps running for the page lifetime (so pushes arriving while another tab is open are still recorded).
- T17c-fix: native append/replaceChildren no longer receive null (filtered); A2A left column is Composer, Tasks, collapsible Agent Card (collapsed by default, state in `console.a2a.cardOpen`); Traffic list is 3fr/2fr with nowrap+title cells and the size/state columns dropped (open streams show a dot in the status cell); MCP null defaults are omitted; `unwrapV1` accepts a bare Task result (the layer returns one for CancelTask).

- T17b-fix: header pills use explicit dark backgrounds; programmatic focus ring removed on tabindex=-1; null children removed from replaceChildren calls (events detail, overview, webhooks); Events filter is a compact grid with "More filters" and a full-width filter panel above the table.
