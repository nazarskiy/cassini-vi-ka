# T11 REST API + webhooks
Status: done
Brief: The layer's FastAPI app (`seclayer.api.app:create_app`) serving the REST endpoints frozen in CLAUDE.md §4.3, plus webhook subscriptions and signed, retried delivery (`seclayer.webhooks`). The alerts app (T13) uses ONLY this API and these webhooks.

## Goal
- Serve exactly the §4.3 REST table under `/v1`, with the `Event` JSON of §4.2 (`event.model_dump(mode="json")`, nothing added or removed).
- Auth with `X-API-Key`, fail-closed.
- Subscriptions (create, list, delete) persisted in one small JSON file; `WebhookDispatcher.dispatch(events)` matches each event against each subscription's `EventFilter`, POSTs `{subscription_id, delivery_id, event}` with an HMAC signature, never blocks the caller, and writes a JSONL delivery log.
- Retry policy: a delivery is retried 3 times after the first attempt: 1 initial attempt + 3 retries = **4 attempts in total** (delays 1 s, 4 s, 16 s between them).
- Errors use FastAPI's native shape: custom errors are `HTTPException(status, detail={"code", "message"})`; FastAPI's own 422 (validation), 404, 405 and 500 stay at their defaults.
- Leave one clear hook for T12 to mount `/mcp` in the same app.
- No Contract change. No new dependency: `pyproject.toml` and `uv.lock` are NOT touched (T01 pre-declares fastapi, uvicorn, httpx, respx, pytest-asyncio). `config.py` is NOT touched (new paths derive from `Settings.data_dir`; tuning values are module constants).

### Split: two implementation units (T11a about 1.25 h, T11b about 1.5 h; each fits the 2 h budget)
- **T11a (REST):** app factory, auth, events, evidence, baselines, airfields, health, CLI, extension hook. Depends on T01, T09, and T03 for the status file only (`seclayer.ingest.status.read_last_ingest_at`, already committed).
- **T11b (webhooks):** `seclayer.webhooks` (signing, subscription store, dispatcher, delivery log) and the three `/v1/subscriptions` routes. Needs T11a (it edits `app.py` in about 10 lines, marked `# T11b:` in T11a).
- Implement T11a first, then T11b (same implementer, or sequential; they share `app.py`). T11a is a complete, shippable REST API on its own.

## Files
### T11a
- create: `src/seclayer/api/__init__.py` (`from seclayer.api.app import create_app`)
- create: `src/seclayer/api/__main__.py` (CLI, `main`)
- create: `src/seclayer/api/app.py` (`create_app`, lifespan, extension hook)
- create: `src/seclayer/api/auth.py` (`require_api_key`)
- create: `src/seclayer/api/schemas.py` (response and request models)
- create: `src/seclayer/api/params.py` (`err`, `strict_query`, `get_event_filter`, constants)
- create: `src/seclayer/api/baseline_source.py` (`BaselineReader`, `BaselineSource`, `default_baseline_source`)
- create: `src/seclayer/api/routes.py` (events, evidence, baselines, airfields, health)
- create: `tests/api/conftest.py`, `tests/api/test_api_events.py`, `tests/api/test_api_evidence.py`, `tests/api/test_api_misc.py`, `tests/api/test_api_cli.py`
### T11b
- create: `src/seclayer/webhooks/__init__.py` (re-exports `WebhookDispatcher`, `SubscriptionStore`, `StoredSubscription`, `RetryPolicy`, `Outcome`, `sign`)
- create: `src/seclayer/webhooks/signing.py` (`sign`)
- create: `src/seclayer/webhooks/subscriptions.py` (`StoredSubscription`, `SubscriptionStore`, `SubscriptionStoreError`, `SubscriptionLimitError`)
- create: `src/seclayer/webhooks/deliverylog.py` (`DeliveryRecord`, `Outcome`, `DeliveryLog`)
- create: `src/seclayer/webhooks/dispatcher.py` (`RetryPolicy`, `WebhookDispatcher`)
- create: `src/seclayer/api/routes_subscriptions.py`
- modify: `src/seclayer/api/app.py` (build `SubscriptionStore` + `WebhookDispatcher`, include the subscriptions router, close the dispatcher on shutdown)
- create: `tests/api/test_api_subscriptions.py`, `tests/api/test_api_webhooks.py`
- Test basenames are unique (T01 has `tests/test_store.py` etc.; no `__init__.py` files anywhere; `conftest.py` in `tests/api/` is fine without one).

## Integration assumptions (other tasks must satisfy these)
Checked against the committed code in `src/seclayer/` on 28 Nov: `Settings` (`data_dir`, `api_key: SecretStr | None`, `host`, `port`, `log_level` upper-case Literal, `events_dir`, `evidence_dir`), `EventStore.from_settings/query/get/count/append`, `EventPage`, `InvalidCursorError`, `EventFilter` (+`matches`), `EvidenceStore.from_settings/open`, `find_evidence`, the three evidence exceptions, `MONITORED`/`Airfield(icao, name, lat, lon, elev_ft, h3)`, `UtcDatetime`, `utcnow`, `testing.make_event`, `seclayer.ingest.status` (`read_last_ingest_at`, `write_status`, `IngestStatus`). Names in this spec match them.
1. **T05 baselines.** `seclayer.detectors.baselines` exports
   - `read_baseline_series(airfield: str, metric: str, since: datetime, until: datetime) -> polars.DataFrame` with columns `t` (Datetime, UTC, hour start), `observed` (Float64), `expected` (Float64), `ratio` (Float64, null where `expected == 0`), one row per hour with `since <= t <= until`, empty frame (same columns) when there is no data;
   - `BASELINE_WINDOW_DAYS: int` (90).
   T11 does not import the module at import time. It is resolved lazily on the first `/v1/baselines` request (`default_baseline_source`); if it cannot be imported the route returns 501. T11 tests inject a stub `BaselineSource`.
2. **T03 status.** `routes.py` does `from seclayer.ingest.status import read_last_ingest_at` (signature `(data_dir: Path) -> datetime | None`, reads `<data_dir>/status/live_ingest.json`, `None` if missing or invalid). Most tests monkeypatch `seclayer.api.routes.read_last_ingest_at`; one writes a real file with `write_status`.
3. **T07 live runner runs inside the API process** and calls `app.state.dispatcher.dispatch(events)` right after each successful `EventStore.append(events)` (with the events that were actually new). `dispatch` is thread-safe and non-blocking, so it may be called from any thread. T11 ships no other placement (a separate runner process is out of scope: it would not share the dispatcher).
4. **T12 MCP** adds itself through the `extensions` hook below. T12 must apply the same `X-API-Key` check to `/mcp` (mounts are outside the `/v1` auth dependency).
5. **T13 alerts app** verifies webhooks with the recipe in "Webhook delivery" and must NOT import `seclayer.webhooks` (it is a separate service). `sign` exists for our tests and as the reference.

## Interfaces

### `app.py`
```python
Extension = Callable[[FastAPI], None]
LifespanHook = Callable[[FastAPI], AbstractAsyncContextManager[None]]

def create_app(
    settings: Settings | None = None,          # None -> get_settings()
    *,
    baselines: BaselineSource | None = None,   # None -> lazily resolved default (assumption 1)
    extensions: Sequence[Extension] = (),
) -> FastAPI: ...
```
`create_app(settings)` is the orchestrator's signature; the two keyword-only arguments are optional additions.
`app.state` (everything is read from here, never from module globals, so tests can build several independent apps):
- `settings: Settings`
- `event_store: EventStore` (`EventStore.from_settings(settings)`)
- `evidence_store: EvidenceStore` (`EvidenceStore.from_settings(settings)`)
- `baselines: BaselineSource | None`
- `subscriptions: SubscriptionStore`, `dispatcher: WebhookDispatcher` (T11b)
- `lifespan_hooks: list[LifespanHook]` (extensions may append)

### Extension hook (T12 mounts `/mcp` here)
After all `/v1` routers are registered, `create_app` calls `ext(app)` for each extension in order. An extension may call `app.mount("/mcp", ...)` and may append an async context manager factory to `app.state.lifespan_hooks` (the MCP streamable-HTTP session manager needs its `run()` context). The lifespan enters the hooks in order with an `AsyncExitStack` on startup and leaves them in reverse on shutdown. T12 adds its `mount_mcp` to the default extensions in `__main__.py` (one line); T11 ships no MCP code.

### Errors (FastAPI native, no custom handlers)
```python
# params.py
def err(status_code: int, code: str, message: str) -> HTTPException:
    """HTTPException(status_code, detail={"code": code, "message": message}). Raise it: `raise err(404, "event_not_found", "...")`."""
```
- Custom errors have the body `{"detail": {"code": "<snake_case>", "message": "<text>"}}`.
- FastAPI's own errors are left as they are: validation errors (`limit=0`, a missing required parameter, a bad `SubscriptionCreate` body) are 422 `{"detail": [{"type", "loc", "msg", "input", ...}, ...]}`; an unknown route is 404 `{"detail": "Not Found"}`; a wrong method is 405 `{"detail": "Method Not Allowed"}`; an unexpected exception is Starlette's plain-text 500 `Internal Server Error`. There is no `errors.py`, no `error` envelope and no exception handler.
- Custom 422 codes (`invalid_filter`, `unknown_parameter`, `invalid_range`, `invalid_metric`) are raised as `err(422, ...)`. For `invalid_filter`, `message` is the first pydantic error message prefixed by its field (`"bbox: Value error, ..."`); `input` is never echoed.

### `auth.py`
```python
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)   # shows the Authorize button in /docs

def require_api_key(request: Request, provided: str | None = Security(api_key_header)) -> None:
    """Raises err(...). Used as a router-level dependency on every /v1 route except /v1/health."""
```
### `params.py`
```python
API_DEFAULT_LIMIT: int = 50
API_MAX_LIMIT: int = 100                         # below EventStore.MAX_LIMIT (500) on purpose
EVENT_QUERY_PARAMS: frozenset[str] = frozenset({"type","airfield","icao24","h3","bbox","since","until","min_score","min_confidence","limit","cursor"})
BASELINE_QUERY_PARAMS: frozenset[str] = frozenset({"airfield","metric","since","until"})

def strict_query(allowed: frozenset[str]) -> Callable[[Request], None]:
    """Dependency factory. Unknown query parameter -> err(422, "unknown_parameter", ...). Without this a typo such as
    `airfeild=EKCH` would silently return ALL events, which is dangerous for an alerting client."""

def get_event_filter(
    type_: list[str] | None = Query(None, alias="type"),
    airfield: list[str] | None = Query(None),
    icao24: list[str] | None = Query(None),
    h3_: list[str] | None = Query(None, alias="h3"),
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    since: str | None = Query(None, description="ISO 8601 UTC, e.g. 2026-11-28T13:00:00Z; events whose [time.start, time.end] overlap [since, until]. Encode '+' as %2B."),
    until: str | None = Query(None, description="as since"),
    min_score: float | None = Query(None),
    min_confidence: float | None = Query(None),
) -> EventFilter: ...
```
`get_event_filter`: each list parameter is repeatable (`?type=a&type=b`) and may carry comma-separated values; it is passed to `EventFilter` as ONE comma-joined string (`",".join(values)`). This is required, not cosmetic: the committed `filters._to_list` splits only a plain string on commas and does NOT split commas inside list entries, so passing the raw list from `?airfield=EKCH,EDDM` would produce one bogus entry. `since`/`until` stay strings and `min_score`/`min_confidence` carry no `ge`/`le`, so `EventFilter` (T01) is the single place that validates them (naive datetimes rejected, scores 0..1): every filter problem is one `invalid_filter` 422. A `pydantic.ValidationError` from `EventFilter(...)` becomes `err(422, "invalid_filter", ...)`. (A non-numeric `min_score` is still FastAPI's native 422, because the parameter is typed `float`.)

### `schemas.py`
```python
class EventsPage(BaseModel):                     # GET /v1/events
    items: list[Event]
    next_cursor: str | None

class BaselinePoint(BaseModel):
    t: UtcDatetime                               # hour start, "…Z"
    observed: float
    expected: float
    ratio: float | None                          # null iff expected == 0 (matches Baseline.ratio in §4.2)

class BaselineSeries(BaseModel):                 # GET /v1/baselines
    metric: str
    window_days: int
    series: list[BaselinePoint]                  # ascending t

class AirfieldOut(BaseModel):                    # GET /v1/airfields -> list[AirfieldOut]
    icao: str
    name: str
    point: tuple[float, float]                   # [lon, lat]
    h3: str

class HealthOut(BaseModel):                      # GET /v1/health
    status: Literal["ok", "degraded"]
    last_ingest_at: UtcDatetime | None
    events_total: int

class SubscriptionCreate(BaseModel):             # POST /v1/subscriptions body (T11b); extra="forbid"
    url: str                                     # see validation in Behaviour 10
    filter: EventFilter = Field(default_factory=EventFilter)   # omitted = every event
    secret: str = Field(min_length=16, max_length=256)

class SubscriptionCreated(BaseModel):            # 201 body; exactly these two keys
    id: str                                      # "sub_" + ULID
    created_at: UtcDatetime

class SubscriptionOut(BaseModel):                # GET /v1/subscriptions -> list[SubscriptionOut]; NEVER contains the secret
    id: str
    url: str
    filter: EventFilter
    created_at: UtcDatetime
```
Request models (`SubscriptionCreate`) use `ConfigDict(extra="forbid")`; response models need no such setting.

### `baseline_source.py`
```python
class BaselineReader(Protocol):
    def __call__(self, airfield: str, metric: str, since: datetime, until: datetime) -> pl.DataFrame: ...

@dataclass(frozen=True)
class BaselineSource:
    read: BaselineReader
    window_days: int

def default_baseline_source() -> BaselineSource | None:
    """importlib.import_module("seclayer.detectors.baselines") -> BaselineSource(read_baseline_series, BASELINE_WINDOW_DAYS);
    None on ImportError / missing attribute."""
```
### `routes.py` (T11a)
All handlers are plain `def` (not `async def`): store reads are blocking Polars calls, so FastAPI runs them in its threadpool and the event loop stays free.
```python
INGEST_STALE_AFTER_S: float = 120.0

protected = APIRouter(prefix="/v1", dependencies=[Depends(require_api_key)])   # auth runs first
public    = APIRouter(prefix="/v1")                                             # health only

def json_response(payload: BaseModel | Sequence[BaseModel], status_code: int = 200,
                  headers: dict[str, str] | None = None) -> JSONResponse:
    """JSONResponse of model.model_dump(mode="json"), or a JSON array of them for a sequence. Never exclude_none/exclude_unset:
    nulls are part of the §4.2 schema (geometry, baseline, subject fields). Bypasses FastAPI response re-validation,
    so the bytes equal what T12 returns. `response_model` on each route is for OpenAPI only."""

@protected.get("/events", response_model=EventsPage, dependencies=[Depends(strict_query(EVENT_QUERY_PARAMS))])
def list_events(flt: EventFilter = Depends(get_event_filter),
                limit: int = Query(API_DEFAULT_LIMIT, ge=1, le=API_MAX_LIMIT),
                cursor: str | None = None, request: Request = ...) -> JSONResponse: ...
@protected.get("/events/{event_id}", response_model=Event)
def get_event(event_id: str, request: Request) -> JSONResponse: ...
@protected.get("/events/{event_id}/evidence/{evidence_id}", response_class=Response)
def get_evidence(event_id: str, evidence_id: str, request: Request) -> Response: ...
@protected.get("/baselines", response_model=BaselineSeries, dependencies=[Depends(strict_query(BASELINE_QUERY_PARAMS))])
def get_baselines(request: Request, airfield: str, metric: str, since: str | None = None, until: str | None = None) -> JSONResponse: ...
@protected.get("/airfields", response_model=list[AirfieldOut])
def list_airfields() -> JSONResponse: ...
@public.get("/health", response_model=HealthOut)
def health(request: Request) -> JSONResponse: ...
```
`strict_query` is attached as a route-level dependency, so it runs after the router-level auth dependency and before the endpoint's own parameters (the order is therefore: auth, then unknown-parameter check, then parameter/filter validation). `responses=` on each route documents the custom error codes for OpenAPI.

### `routes_subscriptions.py` (T11b)
```python
@protected.post("/subscriptions", status_code=201, response_model=SubscriptionCreated)
def create_subscription(body: SubscriptionCreate, request: Request) -> JSONResponse: ...
@protected.get("/subscriptions", response_model=list[SubscriptionOut])
def list_subscriptions(request: Request) -> JSONResponse: ...
@protected.delete("/subscriptions/{subscription_id}", status_code=204)
def delete_subscription(subscription_id: str, request: Request) -> Response: ...
```
(Reuses the `protected` router from `routes.py`; `create_app` includes both modules' routers.)

### `webhooks/signing.py`
```python
SIGNATURE_PREFIX = "sha256="
def sign(secret: str, body: bytes) -> str:
    """'sha256=' + hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()  (lowercase hex)."""
```
(No `verify_signature`: tests compare against `sign`; T13 implements its own constant-time compare per the receiver recipe.)

### `webhooks/subscriptions.py`
```python
MAX_SUBSCRIPTIONS: int = 100
SUBSCRIPTION_ID_RE: re.Pattern = re.compile(r"sub_[0-9A-HJKMNP-TV-Z]{26}")      # used with re.fullmatch

class SubscriptionStoreError(Exception): ...          # unreadable / corrupt file
class SubscriptionLimitError(Exception): ...          # MAX_SUBSCRIPTIONS reached

class StoredSubscription(BaseModel):                  # frozen; secret is a plain str (needed to sign), never serialised to API output
    id: str
    url: str
    filter: EventFilter
    secret: str
    created_at: UtcDatetime

class SubscriptionStore:
    def __init__(self, path: Path) -> None:
        """Creates path.parent (parents=True, exist_ok=True); loads the file if it exists.
        Corrupt or wrong-version file -> SubscriptionStoreError (fail fast: never silently drop subscriptions)."""
    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "SubscriptionStore":   # <data_dir>/subscriptions/subscriptions.json
    def create(self, url: str, flt: EventFilter, secret: str, *, now: datetime | None = None) -> StoredSubscription: ...
    def list(self) -> list[StoredSubscription]            # ascending id (= creation order)
    def get(self, subscription_id: str) -> StoredSubscription | None
    def delete(self, subscription_id: str) -> bool        # True if it existed
    def snapshot(self) -> tuple[StoredSubscription, ...]  # immutable copy for the dispatcher
```
Rules: the API process is the only writer and the in-memory list is the source of truth after startup (no file watching or reload). One `threading.Lock` around every operation. A write dumps `{"version": 1, "subscriptions": [...]}` (each subscription via `model_dump(mode="json", exclude_none=True)`, so `filter` stays compact and reloads through `EventFilter`) to `<path>.tmp`, opened with `os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)` and wrapped with `os.fdopen` (a stale `.tmp` from a crash is truncated, never an error); `flush`, `os.fsync`, then `os.replace(tmp, path)` called through the `os` module (tests monkeypatch it); `tmp` unlinked in `finally`. The in-memory state changes only after the replace succeeded. The secret is stored in plaintext (HMAC needs it); the file is `0600`.

### `webhooks/deliverylog.py`
```python
class Outcome(StrEnum):
    delivered = "delivered"      # 2xx
    will_retry = "will_retry"    # attempt failed, another one follows
    gave_up = "gave_up"          # last attempt failed
    cancelled = "cancelled"      # subscription deleted before an attempt
    dropped = "dropped"          # not scheduled: dispatcher closed, or scheduling failed

class DeliveryRecord(BaseModel):                 # one JSONL line per attempt or terminal event
    ts: UtcDatetime
    delivery_id: str
    subscription_id: str
    event_id: str
    attempt: int                                 # 1-based; 0 for dropped
    outcome: Outcome
    http_status: int | None = None
    error: str | None = None                     # short: "ReadTimeout", "ConnectError", "http_503", "deadline", "internal"
    elapsed_ms: int | None = None
    retry_in_s: float | None = None              # set for will_retry

class DeliveryLog:
    def __init__(self, directory: Path) -> None: ...        # <data_dir>/deliveries ; created lazily on first write
    def write(self, record: DeliveryRecord) -> None:
        """Thread-safe (own lock) append of record.model_dump_json() + "\n" to <dir>/deliveries-YYYY-MM-DD.jsonl (UTC date of ts).
        Any OSError is caught and logged at WARNING: a log failure never affects delivery."""
```
The log holds ids and codes only. It never contains secrets, URLs (they may carry tokens), event bodies or response bodies. No rotation or cleanup beyond the daily file name.

### `webhooks/dispatcher.py`
```python
RETRY_DELAYS_S: tuple[float, ...] = (1.0, 4.0, 16.0)     # 3 retries -> 4 attempts in total
CONNECT_TIMEOUT_S: float = 3.0
READ_TIMEOUT_S: float = 5.0
WRITE_TIMEOUT_S: float = 5.0
POOL_TIMEOUT_S: float = 2.0
ATTEMPT_DEADLINE_S: float = 10.0                          # hard cap per attempt (asyncio.wait_for around the whole request)
MAX_CONCURRENT_ATTEMPTS: int = 8
MAX_RESPONSE_BYTES_READ: int = 1024
USER_AGENT: str = "seclayer-webhooks/0.1"

@dataclass(frozen=True)
class RetryPolicy:
    delays_s: tuple[float, ...] = RETRY_DELAYS_S
    @property
    def max_attempts(self) -> int: ...                    # len(delays_s) + 1  -> 4

class WebhookDispatcher:
    def __init__(self, subscriptions: SubscriptionStore, log_dir: Path, *,
                 policy: RetryPolicy = RetryPolicy(),
                 sleep: Callable[[float], Awaitable[None]] | None = None,    # default asyncio.sleep; tests inject a recorder
                 now: Callable[[], datetime] = utcnow) -> None: ...

    def dispatch(self, events: Sequence[Event]) -> int:
        """Match + schedule. Non-blocking, thread-safe, callable from any thread (including the FastAPI loop). Never raises.
        Returns the number of deliveries scheduled (dropped ones excluded)."""
    def drain(self, timeout_s: float = 5.0) -> bool:
        """Blocks until nothing is pending (including retry sleeps) or the timeout; True if drained. For tests and shutdown."""
    def close(self, drain_timeout_s: float = 5.0) -> None:
        """drain(), then cancel what is left (logged at WARNING with the count), stop the loop, join the thread. Idempotent."""
    @property
    def pending(self) -> int: ...
```
`create_app` builds it as `WebhookDispatcher(app.state.subscriptions, settings.data_dir / "deliveries")`.

## Behaviour

### 1. App wiring (`create_app`)
1. `settings = settings or get_settings()`. Build `FastAPI(title="Security Event Layer", version=seclayer.__version__, docs_url="/docs", openapi_url="/openapi.json", redoc_url=None, lifespan=lifespan)`.
2. Create the stores and put everything on `app.state` (see Interfaces). Nothing reads files at construction except `SubscriptionStore` (T11b).
3. Include the `public` and `protected` routers (and, in T11b, the subscriptions router); then run the extensions. No exception handlers are installed.
4. If the API key is unset or blank, log one WARNING: `SECLAYER_API_KEY is not set: every /v1 request except /v1/health will be rejected with 503`.
5. Lifespan: enter `lifespan_hooks`; on shutdown leave them, then `await asyncio.to_thread(app.state.dispatcher.close, 5.0)` (T11b).
6. No CORS middleware (the alerts UI talks to its own backend).

### 2. Auth
Applies to every `/v1` route except `/v1/health`. `/docs`, `/openapi.json` stay open.
1. `configured = settings.api_key`; if it is `None` or `get_secret_value().strip() == ""`: `err(503, "auth_not_configured", "server API key is not configured")`. This is the fail-closed rule from T01 open question 3: the server never runs open. 503 (not 401) so a misconfigured deployment is distinguishable from a wrong key.
2. Missing header or mismatch: `err(401, "invalid_api_key", "missing or invalid X-API-Key")` (same code for both, no oracle). Compare with `hmac.compare_digest(provided.encode("utf-8"), configured.encode("utf-8"))` (encoding first: `compare_digest` raises `TypeError` on non-ASCII `str`).
3. Auth is a router-level dependency, so it runs before every other dependency and before query validation: a bad filter without a key is 401, not 422.
4. **Why `/v1/health` is open (orchestrator-confirmed):** liveness probes, the demo status light and uptime monitors need it without a secret; it exposes only a status word, one timestamp and a count. Everything else needs the key.

### 3. `GET /v1/events`
1. Order of checks: auth (router), `strict_query(EVENT_QUERY_PARAMS)` (route dependency), then `get_event_filter` and the `limit`/`cursor` parameters.
2. `limit`: integer 1..100, default 50; out of range or non-integer is FastAPI's native 422 (no silent clamping).
3. `page = event_store.query(flt, limit=limit, cursor=cursor)`; `InvalidCursorError` -> `err(400, "invalid_cursor", "malformed cursor")`.
4. Return `json_response(EventsPage(items=page.items, next_cursor=page.next_cursor))`. Order is newest first (id descending); `next_cursor` is the opaque value to pass back, `null` on the last page.
5. `since`/`until` use the approved overlap semantics (inherited from `EventFilter`/`EventStore`; T11 adds no logic). Pollers should page by cursor/ULID, not by `since`.
6. An empty store returns `{"items": [], "next_cursor": null}`.

### 4. `GET /v1/events/{event_id}`
`event = event_store.get(event_id)` (never raises, returns `None` for malformed ids too); `None` -> `err(404, "event_not_found", ...)`; else `json_response(event)`.

### 5. `GET /v1/events/{event_id}/evidence/{evidence_id}`
1. `event = get(event_id)` or 404 `event_not_found`.
2. `ev = find_evidence(event, evidence_id)` (T09) or 404 `evidence_not_found`.
3. `data, media_type = evidence_store.open(ev)` (T09 verifies the hash on every read):
   - `EvidenceNotFound` -> 404 `evidence_file_missing`;
   - `EvidenceIntegrityError` or `InvalidEvidenceUri` -> log ERROR (event id, evidence id, no bytes) and return 500 `evidence_integrity_error` (an `err(500, ...)`, so the body is JSON). Bytes whose hash does not match are never served.
4. Return `Response(content=data, media_type=media_type, headers={"X-Sha256": ev.sha256, "Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})`. `media_type` is `application/geo+json`, `application/json` or `image/png`. Immutable caching is safe: events are immutable and the file is content-addressed (`private` because the route is authenticated).

### 6. `GET /v1/baselines`
1. Parameters: `airfield` (required), `metric` (required), `since`, `until` (optional ISO 8601 UTC strings).
2. Validation, in this order: unknown query parameter -> 422 `unknown_parameter` (route dependency); missing required -> native 422; `airfield` uppercased then looked up in `MONITORED`, absent -> 404 `airfield_not_found`; `metric` must match `^[a-z][a-z0-9_]{0,63}$` else 422 `invalid_metric`; `since`/`until` parsed with `pydantic.TypeAdapter(UtcDatetime)` (the same type `EventFilter` uses: aware, converted to UTC; naive or garbage -> 422 `invalid_range`).
3. Defaults: `until = utcnow()`, `since = until - 48 h`. `since > until` -> 422 `invalid_range`; `until - since > 31 days` -> 422 `invalid_range` (bounds the payload to at most 745 points).
4. Source: `app.state.baselines` or `default_baseline_source()` (resolved on each request until found, then cached on `app.state`); `None` -> `err(501, "baselines_unavailable", "baseline series not available")`.
5. `df = source.read(airfield, metric, since, until)`; defensively keep rows with `since <= t <= until`, sort by `t`; build `BaselinePoint`s via `iter_rows(named=True)` (Python scalars; `t` converted to UTC; NaN/`None` ratio -> `None`).
6. Return `BaselineSeries(metric=metric, window_days=source.window_days, series=points)`. No data is a 200 with `series: []`.

### 7. `GET /v1/airfields`
`json_response([AirfieldOut(icao=a.icao, name=a.name, point=(a.lon, a.lat), h3=a.h3) for a in MONITORED.values()])`, in `MONITORED` order (T01 table order). JSON array.

### 8. `GET /v1/health`
1. `events_total = event_store.count()`; `last = read_last_ingest_at(settings.data_dir)`.
2. `status = "ok"` if `last is not None` and `(utcnow() - last).total_seconds() <= INGEST_STALE_AFTER_S` (`INGEST_STALE_AFTER_S = 120.0`, declared in `routes.py`; T03 polls every 15 s, T03 suggests 3x the interval, the slack covers provider backoff), else `"degraded"`. A `last` in the future counts as `ok` (negative age). Always HTTP 200 (`degraded` is information, not an outage; in backtest-only mode no ingest runs and `degraded` is the honest answer).
3. Body: `{"status", "last_ingest_at" (…Z or null), "events_total"}`.

### 9. Query parsing details (events and baselines)
- List parameters: `?type=airport_disruption,watchlist_flight` and `?airfield=EKCH&airfield=EDDM` both work; values are stripped by `EventFilter`.
- `bbox` is `minLon,minLat,maxLon,maxLat`; invalid -> 422 `invalid_filter`.
- Unset parameters are not passed (all `None`), so `EventFilter()` is the match-all filter.

### 10. Subscriptions (T11b)
**Create** (`POST /v1/subscriptions`):
1. Body validated as `SubscriptionCreate` (native 422 on failure). `url`: parsed with `urllib.parse.urlsplit`; scheme in `{http, https}`, non-empty hostname, no userinfo (`user:pass@`), no whitespace or control characters, length <= 2048, and `.port` accessed inside the check (it raises `ValueError` for a bad port, which counts as invalid). `secret`: 16..256 chars (T13 generates `secrets.token_urlsafe(32)`). `filter` is the shared `EventFilter` (all its normalisation applies, for example `"ekch"` becomes `["EKCH"]` in the stored filter); omitted means every event. `since`/`until` inside a subscription filter are honoured as-is (a fixed window on a live stream will simply never match new events; no extra validation).
2. `store.create(...)`: id `"sub_" + str(ULID())`; `created_at = utcnow()`; `SubscriptionLimitError` (101st) -> `err(409, "subscription_limit_reached", ...)`; `OSError` or `SubscriptionStoreError` while persisting -> `err(500, "storage_error", "could not persist subscription")` (in-memory state unchanged).
3. Response `201 {"id", "created_at"}` (exactly these keys; the secret is never echoed, here or anywhere).
4. No SSRF filtering: loopback and private targets are allowed on purpose (the alerts app runs on localhost). Mitigations: the route is authenticated, http/https only, no redirects followed, no response bodies stored, a hard subscription cap. Honest limit, stated in the pitch if asked.
**List:** `json_response([...SubscriptionOut])` ascending by id, no secret.
**Delete:** `store.delete(id)` -> 204 with an empty body; unknown or malformed id (not `fullmatch` of `SUBSCRIPTION_ID_RE`) -> 404 `subscription_not_found`; a persistence failure -> 500 `storage_error`. Deleting cancels pending retries (see 11.8).

### 11. Webhook delivery
**Body canonicalisation (the signature covers the exact bytes sent):**
1. Per delivery build `body_obj = {"subscription_id": sub.id, "delivery_id": delivery_id, "event": event.model_dump(mode="json")}` (this key order).
2. `body: bytes = json.dumps(body_obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")` (compact, UTF-8, insertion order, no trailing newline).
3. `signature = sign(sub.secret, body)`.
4. Send with `client.stream("POST", sub.url, content=body, headers=...)`. `content=` (never `json=`) so httpx puts those exact bytes on the wire and does not re-serialise. The same `body` and the same `signature` are re-sent on every retry.
5. Headers: `Content-Type: application/json`, `X-Signature: sha256=<hex>`, `X-Delivery-Id: <delivery_id>`, `X-Attempt: <1..4>`, `User-Agent: seclayer-webhooks/0.1`. (`X-Signature` is the only header in the Contract; the others are additions.)

**Receiver recipe (for T13; documented here, not imported):** read the RAW request body bytes, compute `"sha256=" + HMAC_SHA256(secret, raw_body).hexdigest()`, compare with `X-Signature` using a constant-time compare, only then parse JSON. Never verify over re-serialised JSON. Respond 2xx within 5 s and do slow work afterwards. Deduplicate on `event.id` (the Contract's rule; `delivery_id` is stable across retries of one delivery but a re-dispatch of the same event would get a new one).

**Dispatch (`dispatch(events)`):**
1. `snapshot = subscriptions.snapshot()`; for each event and each subscription, `sub.filter.matches(event)` decides. Exceptions from one subscription's matching are caught, logged at ERROR with the subscription id, and skipped; `dispatch` never raises (the live runner must not die because of a webhook problem).
2. One delivery per (matching subscription, event); `delivery_id = "dlv_" + str(ULID())`.
3. For each delivery, atomically under the `Condition` lock: if `_closed`, write a `dropped` record (attempt 0) and skip; else `pending += 1`. Then `asyncio.run_coroutine_threadsafe(self._run(...), self._loop)`; if that raises, roll back (`pending -= 1`, `notify_all`) and write a `dropped` record. Body building, signing and HTTP all happen on the loop thread, not on the caller. There is no cap on pending deliveries (honest limit: memory only).
4. Returns the number scheduled.

**Threading and lifecycle (exact):**
- `__init__` creates the loop with `asyncio.new_event_loop()` on the caller side (so `run_coroutine_threadsafe` is valid immediately), a start lock (`threading.Lock`), a `threading.Condition` guarding `_pending` and `_closed`, and `_client = None`. No thread yet.
- `_ensure_started()` (called at the top of `dispatch`) takes the start lock and, if no thread exists, starts the daemon thread `webhook-dispatcher` whose target is `loop.run_forever` (exactly one thread and one loop, however many callers race). It is lazy so tests and T07 do not depend on the FastAPI lifespan.
- The `httpx.AsyncClient(timeout=httpx.Timeout(connect=CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S, write=WRITE_TIMEOUT_S, pool=POOL_TIMEOUT_S), follow_redirects=False, limits=httpx.Limits(max_connections=20, max_keepalive_connections=10), headers={"User-Agent": USER_AGENT})` is created lazily inside the loop on first use (`async def _get_client()`; only the loop thread touches `_client`). An `asyncio.Semaphore(MAX_CONCURRENT_ATTEMPTS)` (created on the loop) limits simultaneous HTTP attempts and is held only during the request, never during a retry sleep.
- `_run(...)` wraps `_deliver` in `try/except Exception` (log ERROR with traceback, write `gave_up` with `error="internal"`) and a `finally` that does `with cond: pending -= 1; cond.notify_all()`. The `finally` also runs on cancellation, so `pending` can never leak.
- `drain(timeout_s)` waits on the `Condition` until `pending == 0` or the timeout.
- `close(drain_timeout_s)`: set `_closed = True` under the `Condition` lock (so a racing `dispatch` either got its `pending += 1` in before, or is dropped); `drain`; schedule a coroutine on the loop that cancels all remaining tasks (except itself), awaits them, closes the client; `loop.call_soon_threadsafe(loop.stop)`; `thread.join(5)`; `loop.close()`. If the thread was never started, only `loop.close()`. Idempotent (a second call returns immediately). The count of cancelled deliveries is logged at WARNING.
- Module constants (`ATTEMPT_DEADLINE_S`, `RETRY_DELAYS_S`, `READ_TIMEOUT_S`, ...) are read as module globals at call time, never bound as default argument values (tests monkeypatch them); the only exception is `RetryPolicy.delays_s`, whose default is `RETRY_DELAYS_S` at class definition (tests pass an explicit `RetryPolicy` instead).

**One delivery (`_deliver`):**
```
for attempt in 1 .. policy.max_attempts:            # 4
    if subscriptions.get(sub.id) is None:           # deleted meanwhile
        log cancelled; return
    result = await attempt_once()                   # under the semaphore; wait_for(..., ATTEMPT_DEADLINE_S) around the whole request
    if result is 2xx:   log delivered(http_status, elapsed_ms); return
    if attempt == max_attempts: log gave_up(http_status|error); return
    delay = policy.delays_s[attempt - 1]
    log will_retry(http_status|error, retry_in_s=delay)
    await sleep(delay)
```
1. `attempt_once` is `await asyncio.wait_for(_post(), ATTEMPT_DEADLINE_S)` where `_post` is `async with client.stream("POST", ...) as resp:` (status taken from `resp.status_code`), then the body is read with `async for chunk in resp.aiter_bytes():` counting bytes and breaking at `MAX_RESPONSE_BYTES_READ` (1 KiB; only to release the connection; never logged or stored). The deadline therefore covers connect, send, headers and that read.
2. Success is any HTTP 2xx. Everything else is a failure and is retried: 3xx (redirects are NOT followed; the redirect target is never requested), 4xx, 5xx, timeouts (`httpx.TimeoutException`, the deadline: `error="deadline"`), `httpx.TransportError`, any other `OSError`.
3. Retry policy: 1 initial attempt + 3 retries = 4 attempts, delays 1 s, 4 s, 16 s (worst case 4 x 10 s + 21 s = 61 s per delivery). No jitter, no `Retry-After` handling.
4. Guarantees: at-least-once while the process lives (a receiver may see the same event twice, for example when it answered 2xx too late); NOT persisted across restarts (pending retries are lost on shutdown; clients that need recovery poll `GET /v1/events` by cursor); no ordering guarantee between events or subscriptions.
5. Deleting a subscription stops its pending retries at the next attempt boundary (`cancelled`).

**Delivery log:** every attempt and terminal event writes one `DeliveryRecord` line (see `deliverylog.py`). Debug recipe: `grep <event_id> data/deliveries/deliveries-*.jsonl`.

### 12. CLI: `python -m seclayer.api`
```
python -m seclayer.api [--host HOST] [--port PORT] [--log-level debug|info|warning|error]
```
`def main(argv: Sequence[str] | None = None) -> int`.
1. `settings = get_settings()`; `--host`/`--port`/`--log-level` override `settings.host` (default `127.0.0.1`), `settings.port` (default 8000; argparse checks 1..65535 itself, else exit 2) and `settings.log_level` via `settings.model_copy(update=...)`. `model_copy` does not validate, so the CLI must upper-case the level first (`log_level` is an upper-case Literal): `update={"log_level": args.log_level.upper()}`.
2. `app = create_app(settings, extensions=DEFAULT_EXTENSIONS)` (`DEFAULT_EXTENSIONS = ()` in T11; T12 adds `mount_mcp`).
3. `uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())`; no reload, one worker (a single process owns all writes). Returns 0 after a clean stop; argparse errors exit 2.
4. `if __name__ == "__main__": raise SystemExit(main())`.

## Data examples

**1. List events** (alerts app polling the layer):
```
GET /v1/events?type=airport_disruption&airfield=EKCH&min_score=0.8&since=2026-11-28T13:00:00Z&limit=2
X-API-Key: <key>
```
```json
{
  "items": [
    {
      "id": "evt_01M8H7JTE0XESK79KPSFVY8Q4V",
      "type": "airport_disruption",
      "domain": "air",
      "time": {"start": "2026-11-28T13:10:00Z", "end": "2026-11-28T14:00:00Z", "detected_at": "2026-11-28T14:05:12Z"},
      "location": {"h3": "871f05818ffffff", "point": [12.656, 55.6179], "geometry": null},
      "subject": {"kind": "airfield", "icao24": null, "registration": null, "callsign": null,
                  "type_code": null, "operator": null, "airfield": "EKCH"},
      "score": 0.87,
      "confidence": 0.6,
      "baseline": {"metric": "holds_per_hour", "observed": 14.0, "expected": 1.2, "ratio": 11.67, "window_days": 90},
      "summary": "14 aircraft holding at EKCH, 11.7x the 90-day norm",
      "evidence": [{"id": "ev1", "kind": "track",
                    "uri": "evidence:sha256/3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2.geojson",
                    "sha256": "3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2",
                    "source": "adsb.lol", "captured_at": "2026-11-28T14:04:50Z"}],
      "provenance": {"detector": "airport_disruption@0.1", "run_id": "live-20261128T1405",
                     "sources": [{"name": "adsb.lol", "license": "ODbL", "retrieved_at": "2026-11-28T14:04:50Z"}]},
      "related": []
    }
  ],
  "next_cursor": null
}
```
**2. Evidence:** `GET /v1/events/evt_01M8H7JTE0XESK79KPSFVY8Q4V/evidence/ev1` returns `200`, `Content-Type: application/geo+json`, `X-Sha256: 3f59bae0…32d2`, body = the stored GeoJSON bytes.

**3. Errors** (FastAPI native shapes):
```
GET /v1/events?cursor=nope   -> 400 {"detail": {"code": "invalid_cursor", "message": "malformed cursor"}}
GET /v1/events?airfeild=EKCH -> 422 {"detail": {"code": "unknown_parameter", "message": "unknown query parameter: airfeild"}}
GET /v1/events?bbox=13,55,12,56 -> 422 {"detail": {"code": "invalid_filter", "message": "bbox: Value error, bbox min must be <= max (antimeridian crossing is not supported)"}}
GET /v1/events (wrong key)   -> 401 {"detail": {"code": "invalid_api_key", "message": "missing or invalid X-API-Key"}}
GET /v1/events?limit=0       -> 422 {"detail": [{"type": "greater_than_equal", "loc": ["query", "limit"],
                                      "msg": "Input should be greater than or equal to 1", "input": "0", "ctx": {"ge": 1}}]}
GET /v1/nope                 -> 404 {"detail": "Not Found"}
```
**4. Baselines:** `GET /v1/baselines?airfield=EKCH&metric=holds_per_hour&since=2026-11-28T12:00:00Z&until=2026-11-28T14:00:00Z`
```json
{"metric": "holds_per_hour", "window_days": 90,
 "series": [{"t": "2026-11-28T12:00:00Z", "observed": 1.0, "expected": 1.2, "ratio": 0.83},
            {"t": "2026-11-28T13:00:00Z", "observed": 14.0, "expected": 1.2, "ratio": 11.67},
            {"t": "2026-11-28T14:00:00Z", "observed": 3.0, "expected": 0.0, "ratio": null}]}
```
**5. Subscription:**
```
POST /v1/subscriptions
{"url": "http://127.0.0.1:9000/hooks/layer",
 "filter": {"type": "airport_disruption", "airfield": "ekch,eddm", "min_score": 0.7},
 "secret": "s3cr3t-demo-secret-0123456789"}
-> 201 {"id": "sub_01M8H6XQ2T7V9B3D5F1G4H8J0K", "created_at": "2026-11-28T14:00:03Z"}

GET /v1/subscriptions
-> 200 [{"id": "sub_01M8H6XQ2T7V9B3D5F1G4H8J0K", "url": "http://127.0.0.1:9000/hooks/layer",
         "filter": {"type": ["airport_disruption"], "airfield": ["EKCH", "EDDM"], "icao24": null, "h3": null, "bbox": null,
                    "since": null, "until": null, "min_score": 0.7, "min_confidence": null},
         "created_at": "2026-11-28T14:00:03Z"}]

DELETE /v1/subscriptions/sub_01M8H6XQ2T7V9B3D5F1G4H8J0K -> 204
```
**6. Webhook delivery** for the event above (the secret is `s3cr3t-demo-secret-0123456789`). This is the exact request body, 1150 bytes, compact, no trailing newline; the signature below was computed over exactly these bytes and is a valid test vector:
```
POST http://127.0.0.1:9000/hooks/layer
Content-Type: application/json
X-Signature: sha256=304d1206aa6b7ff45d3558b716140eae702f9aaa7da71ccc5a1d36fa3923b15d
X-Delivery-Id: dlv_01M8H7K0Z5R3Q8W2N6B4C9D7F1
X-Attempt: 1
```
```
{"subscription_id":"sub_01M8H6XQ2T7V9B3D5F1G4H8J0K","delivery_id":"dlv_01M8H7K0Z5R3Q8W2N6B4C9D7F1","event":{"id":"evt_01M8H7JTE0XESK79KPSFVY8Q4V","type":"airport_disruption","domain":"air","time":{"start":"2026-11-28T13:10:00Z","end":"2026-11-28T14:00:00Z","detected_at":"2026-11-28T14:05:12Z"},"location":{"h3":"871f05818ffffff","point":[12.656,55.6179],"geometry":null},"subject":{"kind":"airfield","icao24":null,"registration":null,"callsign":null,"type_code":null,"operator":null,"airfield":"EKCH"},"score":0.87,"confidence":0.6,"baseline":{"metric":"holds_per_hour","observed":14.0,"expected":1.2,"ratio":11.67,"window_days":90},"summary":"14 aircraft holding at EKCH, 11.7x the 90-day norm","evidence":[{"id":"ev1","kind":"track","uri":"evidence:sha256/3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2.geojson","sha256":"3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2","source":"adsb.lol","captured_at":"2026-11-28T14:04:50Z"}],"provenance":{"detector":"airport_disruption@0.1","run_id":"live-20261128T1405","sources":[{"name":"adsb.lol","license":"ODbL","retrieved_at":"2026-11-28T14:04:50Z"}]},"related":[]}}
```
Second vector: `sign("0123456789abcdef", b'{"a":1}') == "sha256=1c76fbb930d3aa8b1633728fae212c68ca68a6752bb319b98be6fe17e86cf5b8"`.
(Both vectors were produced with Python `hmac`/`hashlib` and recomputed by the reviewer; the first also depends on the dict key order given above, which is the `Event` field order of T01.)

**7. Delivery log lines** (retry then success; one JSON object per line):
```
{"ts":"2026-11-28T14:05:12.310000Z","delivery_id":"dlv_01M8H7K0Z5R3Q8W2N6B4C9D7F1","subscription_id":"sub_01M8H6XQ2T7V9B3D5F1G4H8J0K","event_id":"evt_01M8H7JTE0XESK79KPSFVY8Q4V","attempt":1,"outcome":"will_retry","http_status":503,"error":"http_503","elapsed_ms":41,"retry_in_s":1.0}
{"ts":"2026-11-28T14:05:13.360000Z","delivery_id":"dlv_01M8H7K0Z5R3Q8W2N6B4C9D7F1","subscription_id":"sub_01M8H6XQ2T7V9B3D5F1G4H8J0K","event_id":"evt_01M8H7JTE0XESK79KPSFVY8Q4V","attempt":2,"outcome":"delivered","http_status":200,"error":null,"elapsed_ms":38,"retry_in_s":null}
```

## Errors and edge cases
Custom errors: `{"detail": {"code", "message"}}`. "Native 422" means FastAPI's default `{"detail": [{loc, msg, type, ...}]}`.

| Situation | Status | Body |
|---|---|---|
| API key unset or blank | 503 | `detail.code = auth_not_configured` |
| Missing or wrong `X-API-Key` | 401 | `detail.code = invalid_api_key` |
| Malformed cursor (not a well-formed event id, lowercase, ULID overflow) | 400 | `detail.code = invalid_cursor` |
| Bad filter value (bbox, h3 resolution > 7, naive/garbage time, since > until, unknown type, score outside 0..1, bad icao24) | 422 | `detail.code = invalid_filter` |
| Unknown query parameter | 422 | `detail.code = unknown_parameter` |
| `limit` outside 1..100 or non-integer, non-numeric `min_score`, missing required param | 422 | native 422 shape |
| Unknown or malformed event id | 404 | `detail.code = event_not_found` |
| Unknown evidence id for the event | 404 | `detail.code = evidence_not_found` |
| Evidence file missing on disk | 404 | `detail.code = evidence_file_missing` |
| Evidence hash mismatch / bad uri | 500 | `detail.code = evidence_integrity_error` (ERROR log, bytes not served) |
| Unknown airfield in baselines | 404 | `detail.code = airfield_not_found` |
| Bad metric name | 422 | `detail.code = invalid_metric` |
| Bad, reversed or oversize (> 31 d) time range in baselines | 422 | `detail.code = invalid_range` |
| T05 baseline module not importable | 501 | `detail.code = baselines_unavailable` |
| Bad subscription body (url scheme, userinfo, length, port; secret length; unknown field; bad filter) | 422 | native 422 shape |
| 101st subscription | 409 | `detail.code = subscription_limit_reached` |
| Subscription write failure (`OSError`, store error) | 500 | `detail.code = storage_error` |
| Unknown or malformed subscription id on DELETE | 404 | `detail.code = subscription_not_found` |
| Unknown route / wrong method | 404 / 405 | FastAPI default `{"detail": "Not Found"}` / `"Method Not Allowed"` |
| Unexpected exception | 500 | Starlette default (plain text `Internal Server Error`) |

- Auth precedes validation; `/v1/health`, `/docs`, `/openapi.json` need no key.
- Unreadable subscriptions file at startup: `create_app` raises `SubscriptionStoreError` (fail fast; delete or fix the file by hand).
- A failed subscription write leaves memory and file unchanged.
- `dispatch` before the thread exists works (lazy start). `dispatch` after `close` returns 0 and writes `dropped` records.
- Receivers that answer slowly (> 5 s read timeout, > 10 s deadline) are retried, so they may see duplicates: documented at-least-once behaviour.
- Honest limits (for the pitch): webhook retries are in memory only; no replay protection beyond `event.id` dedupe; no SSRF filtering; no per-subscription ordering; no cap on pending deliveries; secrets are stored in plaintext in a `0600` file; the API key is a single shared key, not per-client.
- Large evidence (up to 20 MB, T09 limit) is read fully into memory per request; acceptable at demo scale.
- `h3` filter and `bbox` parity between REST and `EventFilter.matches` is guaranteed because both use T01 code; T11 adds no filtering logic of its own.

## Tests
`uv run pytest tests/api`. About 14 tests per unit. Shared fixtures in `tests/api/conftest.py` (an autouse fixture first `monkeypatch.delenv`s every `SECLAYER_*` and `CDSE_*` variable and `chdir`s to `tmp_path`, as T01's config tests do):
- `API_KEY = "test-key-0123456789"`; `settings` = `Settings(data_dir=tmp_path, api_key=API_KEY)`;
- `app` = `create_app(settings, baselines=stub_baselines)`; `client` = `TestClient(app, headers={"X-API-Key": API_KEY})` used as a context manager (runs the lifespan; `raise_server_exceptions=False`);
- `seed(app, events)` appends via `app.state.event_store.append`;
- `stub_baselines`: `BaselineSource(read=<records its calls, returns a fixed DataFrame>, window_days=90)`;
- `recording_sleep`: async callable appending delays to a list and returning immediately.
Events come from `seclayer.testing.make_event` with ids from `new_event_id(when)` (explicit, increasing `when`).

### T11a (14 tests)
`tests/api/test_api_events.py` (5)
- `test_events_newest_first_exact_json_and_nulls`: 5 seeded events (one `watchlist_flight` with `baseline=None`, `geometry=None`); ids descending; each item `==` `e.model_dump(mode="json")`; top-level keys exactly `items, next_cursor`; event keys exactly the §4.2 set; `"baseline": null` and `"geometry": null` present; `next_cursor is None`.
- `test_events_pagination_walk`: 25 events, `limit=10`: 10, 10, 5 items, cursors on the first two pages, none on the last; the concatenation equals the full list with no gaps or duplicates; exactly `limit` events left gives `next_cursor is None`.
- `test_events_filter_parity_with_matches`: 40 seeded events (varied type, airfield, icao24, point, times, score, confidence); parametrized queries (`type` as comma string and as repeated params, `airfield` comma and repeated, `icao24`, `h3` res 7 and an upper-case res-4 parent, `bbox`, `since`, `until`, `min_score`, `min_confidence`, one combination, and the overlap boundaries: event 13:00-15:00 appears for `since=15:00:00Z` and `until=13:00:00Z`, not for `since=15:00:01Z` or `until=12:59:59Z`): returned ids equal `sorted((e.id for e in events if EventFilter(...).matches(e)), reverse=True)`.
- `test_events_bad_input` (parametrized): `cursor=nope`, a lowercase real id, `evt_80000000000000000000000000` -> 400 `invalid_cursor`; bad bbox, h3 of res 8, naive `since`, `since` after `until`, `type=nonsense`, `min_score=1.5` -> 422 `detail.code == "invalid_filter"`; `limit=0`, `limit=101`, `limit=abc` -> native 422 (`detail` is a list); `airfeild=EKCH` -> 422 `unknown_parameter` (not all events).
- `test_event_by_id_and_empty_store`: found equals `model_dump(mode="json")`; unknown id, malformed id and lowercase id -> 404 `event_not_found`; empty store `GET /v1/events` -> `{"items": [], "next_cursor": null}`.

`tests/api/test_api_evidence.py` (2)
- `test_evidence_download_headers` (parametrized: json hit, geojson track, minimal PNG): bytes equal the stored data, `Content-Type` `application/json` / `application/geo+json` / `image/png`, `X-Sha256 == ev.sha256`, `X-Content-Type-Options: nosniff`, `Cache-Control` present.
- `test_evidence_error_matrix` (parametrized): unknown event -> 404 `event_not_found`; unknown evidence id -> 404 `evidence_not_found`; file deleted -> 404 `evidence_file_missing`; byte appended -> 500 `evidence_integrity_error` with a JSON body (not the bytes) and an ERROR record in `caplog`.

`tests/api/test_api_misc.py` (6)
- `test_auth_matrix`: parametrized over every `/v1` route except health (method, path, body) x {no key, wrong key} -> 401 `invalid_api_key`; correct key -> not 401; `/v1/health`, `/docs`, `/openapi.json` -> 200 with no key; `/v1/events?bbox=garbage` without a key -> 401 (auth before validation).
- `test_fail_closed_without_key`: `api_key=None` and `api_key=SecretStr("   ")`: `/v1/events` -> 503 `auth_not_configured` even when a header is sent; `/v1/health` still 200; a WARNING is logged at app creation.
- `test_airfields_and_health`: airfields: 7 items in `MONITORED` order, EKCH item equals `{"icao": "EKCH", "name": "Copenhagen Kastrup Airport", "point": [12.656, 55.6179], "h3": "871f05818ffffff"}`. Health: empty store with `read_last_ingest_at` monkeypatched to `None` -> `{"status": "degraded", "last_ingest_at": null, "events_total": 0}`; 3 events and `last = now - 10 s` -> `ok`, `events_total == 3`, `last_ingest_at` ends in `Z`; `now - 10 min` -> `degraded`; `now + 5 s` -> `ok`; one case without monkeypatching: `write_status(data_dir, IngestStatus(updated_at=now, last_ingest_at=now, last_provider="adsb.fi", polls_ok=1, polls_failed=0, providers=[]))` -> `ok`; key set exactly `status, last_ingest_at, events_total`.
- `test_baselines`: parametrized. Ok: stub returns 3 rows (one with `expected=0`, `ratio=None`); keys `metric, window_days, series`; `window_days == 90`; times end in `Z`; null ratio preserved; the stub saw `("EKCH", "holds_per_hour", since, until)` with aware UTC datetimes; lowercase `airfield=ekch` accepted. Defaults: no `since`/`until` -> span 48 h ending about now. Errors: `since > until`, span > 31 d and naive time -> 422 `invalid_range`; `airfield=XXXX` -> 404 `airfield_not_found`; `metric=Bad-Metric` -> 422 `invalid_metric`; missing `airfield` -> native 422; unknown param -> 422 `unknown_parameter`.
- `test_baselines_unavailable_501`: app created without a source and `sys.modules["seclayer.detectors.baselines"] = None` (monkeypatch, forces `ImportError`) -> 501 `baselines_unavailable`.
- `test_extension_hook_and_lifespan_hooks`: an extension is called once with the app and may mount a sub-app (`/mcp` answers) and append a lifespan hook that runs on startup and shutdown.

`tests/api/test_api_cli.py` (1)
- `test_cli_defaults_overrides_and_bad_port`: `uvicorn.run` monkeypatched; no args -> host `127.0.0.1`, port 8000, the first argument is a `FastAPI` app, return 0; `--host 0.0.0.0 --port 9001 --log-level debug` override (and `log_level="debug"` is passed to uvicorn); `--port 0` and `--port 70000` -> `SystemExit(2)`; `main(["--help"])` -> `SystemExit(0)`.

### T11b (14 tests)
`tests/api/test_api_subscriptions.py` (6)
- `test_subscription_crud_roundtrip`: POST -> 201 with keys exactly `id, created_at`, id matches `^sub_[0-9A-HJKMNP-TV-Z]{26}$`; GET list shows it with the normalised filter (`["EKCH","EDDM"]`, `type` as a list); neither the key `secret` nor the secret value appears in any response body; a subscription created with no `filter` stores a match-all filter (`filter.matches(make_event())` true); DELETE -> 204 with an empty body; list empty; second DELETE -> 404 `subscription_not_found`; `DELETE /v1/subscriptions/garbage` -> 404.
- `test_subscription_validation_422` (parametrized): `ftp://x`, `javascript:alert(1)`, `x.test/hook` (no scheme), `http://user:pw@x.test/h`, `http://x.test:99999/h` (bad port), a 2049-char url, secret of 15 and 257 chars, bad filter (`bbox` reversed), unknown extra field -> native 422 (`detail` is a list).
- `test_subscriptions_persist_across_restart`: create, build a new app on the same `data_dir` -> list shows it; file `subscriptions/subscriptions.json` has `version == 1` and mode `0o600`; no `.tmp` left; a stale `subscriptions.json.tmp` planted beforehand does not break the create.
- `test_subscription_write_failure_leaves_state`: `os.replace` monkeypatched to raise `OSError` -> POST 500 `detail.code == "storage_error"`; list unchanged; no `.tmp` file; file content unchanged.
- `test_subscription_limit_and_corrupt_file`: 100 created (99 through the store directly), the 101st via POST -> 409 `subscription_limit_reached`; a garbage `subscriptions.json` -> `create_app` raises `SubscriptionStoreError`.
- `test_concurrent_creates`: 10 threads -> 10 distinct ids, valid JSON file with 10 entries.

`tests/api/test_api_webhooks.py` (8; respx mocks the receiver; the dispatcher is built with `recording_sleep`; `drain()` before asserting)
- `test_delivery_body_headers_and_signature`: one subscription, one event; the captured `request.content` bytes equal `json.dumps(body_obj, separators=(",", ":"), ensure_ascii=False).encode()` rebuilt in the test; `X-Signature == sign(secret, request.content)`; JSON keys exactly `subscription_id, delivery_id, event`; `event == e.model_dump(mode="json")`; `X-Delivery-Id` equals the body's `delivery_id` and matches `^dlv_[0-9A-HJKMNP-TV-Z]{26}$`; `X-Attempt == "1"`; `Content-Type: application/json`; and the two vectors from "Data examples" (`sign(...) ==` the constants).
- `test_matching_and_dispatch_never_raises`: subscriptions with filters `airfield=EKCH`, `airfield=EDDM`, and none; an EKCH event -> exactly two POSTs, to the first and third URLs; `dispatch` returns 2; a `min_score=0.99` subscription gets nothing; then one subscription's filter `matches` is monkeypatched to raise: the others still receive the event, `dispatch` returns normally with the right count, an ERROR is logged with the subscription id.
- `test_retry_schedule` (parametrized): (a) receiver answers 500, `httpx.ConnectTimeout`, 200 -> 3 requests, sleeps `[1.0, 4.0]`, log outcomes `will_retry, will_retry, delivered`; (b) always 503 -> exactly 4 requests, sleeps `[1.0, 4.0, 16.0]`, last log `gave_up`. In both: same `delivery_id` and same signature on every request, `X-Attempt` 1..n.
- `test_status_classification` (parametrized): 200, 201, 204 deliver (1 request); 301 (with a `Location`), 400, 404, 429, 500 fail and make 4 requests; the 301 target is never requested.
- `test_dispatch_nonblocking_and_concurrent`: receiver handler awaits a real 0.3 s; `dispatch([...])` returns in under 150 ms with `pending == 1`, then `drain(2.0)` is True; then 8 threads x 5 distinct events on one subscription -> 40 requests, 40 distinct `delivery_id`s, each of the 40 event ids delivered exactly once, no exceptions, exactly one `webhook-dispatcher` thread alive.
- `test_attempt_boundaries` (parametrized): deadline: `monkeypatch` `ATTEMPT_DEADLINE_S = 0.05`, receiver sleeps 1 s -> attempt logged with `error == "deadline"` and retried; cancel: first attempt 500, the recording sleep deletes the subscription, no second request, last log `cancelled`.
- `test_delivery_log_contents_and_unwritable_dir`: JSONL file `deliveries/deliveries-<UTC date>.jsonl`, every line parses as `DeliveryRecord`; fields as in the example; the file text contains neither the secret, the URL, nor the event summary. With a regular file at the log directory path: delivery still succeeds and a WARNING is logged.
- `test_close_and_end_to_end_via_app`: `create_app`, POST a subscription (url `http://alerts.test/hook`, secret S) through the client, `app.state.dispatcher.dispatch([event])`, drain; respx saw one call whose `X-Signature == sign(S, body)`; leaving the `TestClient` context closes the dispatcher (thread no longer alive); a second `close()` is fine; `dispatch` after close returns 0 and logs `dropped`; a blocked delivery plus `close(drain_timeout_s=0.1)` returns promptly with a WARNING.

## Out of scope
- MCP tools and the `/mcp` mount (T12); T11 only provides the hook.
- Producing events, baselines and ingest status (T05, T03); the live runner and its call to `dispatch` (T07, in the API process).
- Alert rules, channels, UI (T13, T14).
- Extra routes not in §4.3 (`GET /v1/subscriptions/{id}`, a deliveries endpoint, replay, subscription update). The delivery log is the debugging aid.
- A subscription store shared with another process (no file watching), `verify_signature` helper, a cap on pending deliveries.
- Per-client API keys, key rotation, rate limiting, CORS, TLS (deploy behind a proxy if needed), SSRF filtering, replay protection beyond `event.id`, secret encryption at rest.
- Persisting pending retries across restarts, auto-disabling failing subscriptions, `Retry-After` handling, jitter, delivery ordering.
- Compaction or rotation of the delivery log; metrics endpoints; request logging; custom error handlers or an error envelope.
- Pagination of `/v1/subscriptions`, `/v1/airfields`.
- Any change to `pyproject.toml`, `uv.lock`, `config.py` or the Contract.

## Review
Reviewer: fresh spec reviewer, 28 Nov. Round 1.

Verdict: CHANGES

Checked and correct (no action): every §4.3 route, method, status and response shape is present (events + cursor, evidence + `X-Sha256`, baselines, airfields, subscriptions 201/200/204, health); spec names match the committed code (`Settings`, `EventStore.get/query/count/append/from_settings`, `EventPage`, `InvalidCursorError`, `EventFilter.matches`, `EvidenceStore.open`, `find_evidence`, the three evidence exceptions, `MONITORED`/`Airfield`, `UtcDatetime`, `utcnow`, `make_event`, `new_event_id`, `read_last_ingest_at`/`write_status`/`IngestStatus`); `pyproject.toml` already declares fastapi, uvicorn, httpx, respx, pytest-asyncio. Both HMAC vectors were recomputed and match: the 1150-byte body with `s3cr3t-demo-secret-0123456789` gives `304d1206...b15d`, and `sign("0123456789abcdef", b'{"a":1}')` gives `1c76fbb9...f5b8`. The body parses as a real `Event`, `model_dump(mode="json")` re-dumped compactly is byte-identical to the spec's body, and the ids match the id regexes. The claim that `filters._to_list` does not split commas inside list entries is true, so the comma-join is correct and required. Auth-before-validation was verified with a FastAPI 0.165 prototype: a router-level dependency runs first (bad `min_score` without a key gives 401), and `strict_query` still wins over filter validation (unknown param gives 422 `unknown_parameter`).

Issues, by severity:

1. **BLOCKER: error body shape contradicts orchestrator decision 1.** The spec invents a top-level `{"error": {...}}` (`ErrorBody`, `ErrorDetail`, `ApiError`, `install_error_handlers`, a rewritten 422 handler, `http_<status>` and `internal_error` handlers). Fix, everywhere (Goal, Files, `errors.py`, Interfaces, Behaviour, Data example 3, the Errors table, all tests):
   - Delete `errors.py`, `ErrorBody`, `ErrorDetail`, `ApiError`, `install_error_handlers`. Raise `HTTPException(status_code, detail={"code": str, "message": str})` directly (a tiny helper `def err(status, code, message) -> HTTPException` in `routes.py` or `params.py` is fine). Bodies are `{"detail": {"code": ..., "message": ...}}`; drop the `details` list.
   - FastAPI's own 422 (`RequestValidationError`: `limit=0`, a missing required param, a bad `SubscriptionCreate` body) stays `{"detail": [ {loc,msg,type,...} ]}`. Unknown route and 405 stay `{"detail": "Not Found"}` / `{"detail": "Method Not Allowed"}`. An unexpected 500 stays Starlette's plain-text "Internal Server Error". Remove the `http_404`, `http_405`, `internal_error` and `validation_error` codes and `test_error_shapes`; the Errors table rows must say "FastAPI default 422 shape" for those cases.
   - The custom 422 codes (`invalid_filter`, `unknown_parameter`, `invalid_range`, `invalid_metric`) stay, raised as `HTTPException(422, detail={code, message})`. For `invalid_filter`, put the first pydantic message in `message`; never echo `input`.
   - Recommended simplification: drop `ge`/`le` on the `min_score`/`min_confidence` `Query()`s in `get_event_filter`. `EventFilter` already validates 0..1, so every filter problem becomes one `invalid_filter` code instead of two shapes.
   - Update every test assertion of the form `error.code == X` to `detail.code == X` (or `detail` is a list for the native 422 cases), and Data example 3.

2. **HIGH: test volume is about 50 and must be cut to about 12-15 per half** (decision 9). Current T11a is 27 and T11b is 23. Replace the Tests section with these focused sets (merge by parametrising, keep assertions):
   - T11a (target 14):
     - `test_api_events.py` (5): (a) newest-first + exact JSON + keys exactly the §4.2 set + nulls preserved (merges `exact_json` and `nulls_preserved`); (b) pagination walk (25 events, limit 10, no gaps or duplicates, `next_cursor` None on last page, exact-fit page); (c) filter parity with `EventFilter.matches`, including comma and repeated params, the `since`/`until` overlap boundaries and an upper-case res-4 h3 (merges `parity` and `overlap_boundaries`); (d) one parametrised bad-input test: invalid cursor -> 400, bad bbox/h3/naive since/since>until/unknown type -> 422 `invalid_filter`, `limit=0`/`101`/`abc` -> native 422, `airfeild=` -> 422 `unknown_parameter`; (e) `GET /events/{id}`: found, unknown, malformed, lowercase -> 404 `event_not_found`, plus the empty store.
     - `test_api_evidence.py` (2): download headers parametrised over json/geojson/png (bytes, content type, `X-Sha256`, nosniff); error matrix parametrised (unknown event, unknown evidence, file missing -> 404 codes, tampered -> 500 `evidence_integrity_error`, JSON body, ERROR logged).
     - `test_api_misc.py` (6): auth matrix (all non-health routes x {no key, wrong key} -> 401; health, `/docs`, `/openapi.json` open; bad bbox without key -> 401); fail-closed (None and blank key -> 503 on `/v1/events`, health 200, WARNING logged); airfields + health in one test each is fine, but merge to `test_airfields_and_health` if needed; baselines ok + defaults + errors parametrised; baselines 501; extension hook + lifespan hook. Drop `test_error_shapes` (issue 1) and `test_openapi_documents_routes` (cheap but redundant with the auth matrix covering every route).
     - `test_api_cli.py` (1-2): defaults/overrides with `uvicorn.run` patched, and bad port -> `SystemExit(2)`. Drop the subprocess `uv run python -m seclayer.api --help` test (slow, environment-dependent); use `main(["--help"])` raising `SystemExit(0)` in-process if wanted.
   - T11b (target 14):
     - `test_api_subscriptions.py` (6): CRUD round trip incl. keys exactly `id, created_at`, normalised filter, no secret anywhere, 204 empty body, 404 on second delete and on garbage id; validation parametrised (bad scheme, userinfo, long url, secret length, extra field, bad filter) -> native 422; persistence across restart + 0600 + `version == 1` + no `.tmp`; write failure leaves state (see issue 7); limit 409 + corrupt file fails fast (one test or two tiny ones); concurrent creates (10 threads).
     - `test_api_webhooks.py` (8): sign vectors + `verify_signature` negatives (or drop `verify_signature`, see issue 6); body/headers/signature/`X-Attempt`; matching selects subscriptions + `dispatch` never raises when one filter's `matches` raises (merge `matching` and `dispatch_never_raises`); retry then success + give up after exactly 4 requests with sleeps `[1.0, 4.0, 16.0]` (merge into one parametrised test; same `delivery_id` and signature on each attempt); status classification parametrised (2xx deliver, 301/400/404/429/500 make 4 requests, redirect target never requested); non-blocking dispatch + 8-thread concurrent dispatch (one test: returns in under 150 ms with `pending == 1`, then 40 distinct deliveries); deadline + cancelled-on-delete (merge as one parametrised "attempt boundary" test or keep the cancel test only); delivery log contents + unwritable log directory; close/idempotent + end-to-end via app (merge: lifespan exit closes the dispatcher).
     - Drop: `test_pending_cap_drops`, `test_store_reloads_on_external_change` (see issue 6), `test_subscription_default_filter_matches_all` (fold one assertion into the CRUD test).

3. **MEDIUM: "3 retries" is not unambiguous in the Goal** (decision 8). Interfaces, Behaviour 11.2 and the tests do say 4 attempts, but Goal line 8 only says "retries 3 times". Rewrite it as: "retries 3 times after the first attempt: 1 initial attempt + 3 retries = 4 attempts in total (delays 1 s, 4 s, 16 s)". Keep `max_attempts = len(delays_s) + 1` and `X-Attempt` 1..4.

4. **MEDIUM: health stale check is under-specified and as written raises `TypeError`.** `utcnow() - last <= INGEST_STALE_AFTER_S` compares a `timedelta` with a number, and `INGEST_STALE_AFTER_S` is never declared (not in `params.py`, not in `routes.py` interfaces). Fix: declare `INGEST_STALE_AFTER_S: float = 120.0` in `routes.py` and compare `(utcnow() - last).total_seconds() <= INGEST_STALE_AFTER_S`. A `last` in the future counts as `ok`.

5. **MEDIUM: dispatcher thread lifecycle has unspecified races.** `dispatch` is called from many threads (the 8-thread test) and `close` can overlap with it, but the spec only says "thread starts lazily". Specify: a `threading.Lock` guards lazy start (otherwise two loops/threads start); the loop is created with `asyncio.new_event_loop()` on the caller side and `run_forever` on the thread (so `run_coroutine_threadsafe` is valid immediately); the `AsyncClient` is created lazily inside the loop on first use; the `_closed` flag is checked and `pending += 1` happens under the same `Condition` lock so `dispatch`-vs-`close` is atomic; `pending` is decremented in a `finally` around the whole task (also on cancellation), and rolled back (with a `dropped` record) if `run_coroutine_threadsafe` raises. Also state that `ATTEMPT_DEADLINE_S`, `MAX_PENDING_DELIVERIES` and `RETRY_DELAYS_S` are read as module globals at call time (the tests monkeypatch them; do not bind them as default argument values except `RetryPolicy.delays_s`). Also state how the 1 KiB read works inside the deadline: `async with client.stream(...)` inside the `wait_for`, then read with `aiter_bytes()` and break after 1024 bytes.

6. **MEDIUM: scope not trimmed after decision 7, which hurts the 2 h budget for T11b.** With T07 calling `dispatch` in the API process, remove: the "own process" placement in Integration assumption 3, the `(st_ino, st_mtime_ns, st_size)` reload-on-change logic in `SubscriptionStore` and its test (a file-reload bug is the most likely time sink here), and `WebhookDispatcher.from_settings(settings, subscriptions=...)` if nothing uses it (keep one `from_settings` only if `create_app` uses it). Keep the atomic write, the lock and the 0600 file. `verify_signature` is only used by tests (T13 must not import it): either drop it and compare with `sign` in tests, or keep it but it must not add tests. With these cuts and the test cuts, T11a (about 1.25 h) and T11b (about 1.5 h) fit in 2 h each; the full webhook module as written plus 23 tests would not.

7. **MEDIUM: subscription write failure surfaces as the unspecified native 500.** After issue 1 there is no `internal_error` handler, so `test_subscription_write_failure_leaves_state` and the edge-case line "surfaces as 500 `internal_error`" are wrong. Fix: `create_subscription` catches `OSError` and `SubscriptionStoreError` and raises `HTTPException(500, detail={"code": "storage_error", "message": "could not persist subscription"})`; the test asserts that code. `SubscriptionStore` must create `<path>.tmp` with `os.open(..., O_WRONLY | O_CREAT | O_TRUNC, 0o600)` (a stale tmp from a crash must not break creates).

8. **LOW-MEDIUM: T11a hard-imports T03's `ingest/status.py`**, but the board lists T11 as depending on T01/T09 only and T03 is still being implemented (the file is untracked). Fix: add T03 (status file only) to T11a's dependencies, or import `read_last_ingest_at` lazily inside `health()` and treat `ImportError` as `None`.

9. **LOW: `json_response(model: BaseModel, ...)` cannot take the list responses** (`/v1/airfields`, `GET /v1/subscriptions` return `list[...]`). Make the parameter `BaseModel | Sequence[BaseModel]` (dump each) or add `json_list_response`.

10. **LOW: unknown-param ordering is implicit.** Section 3.1 says "dependencies in this order: auth, strict_query, get_event_filter, limit, cursor", but `limit`/`cursor` are endpoint params, not dependencies, and the signature in Interfaces puts `strict_query` after `get_event_filter` (dependencies run in parameter order). Make `strict_query` the first parameter in both signatures, or attach it as a route-level `dependencies=[...]` after auth, and reword 3.1.

11. **LOW: CLI.** `settings.model_copy(update=...)` skips validation, so `--log-level debug` must be upper-cased (`log_level` is an upper-case Literal) before the copy, and `uvicorn.run(log_level=...)` gets `.lower()`. Say so.

12. **LOW: smaller items.** (a) `SubscriptionCreate`: also reject `since`/`until` inside a subscription filter (a fixed window on a live stream never matches new events) or document that they are honoured as-is; one sentence either way. (b) URL validation: `urlsplit(...).port` raises `ValueError` for bad ports; include it in the check. (c) "All models other than `Event`/`EventFilter` use `extra="forbid"`; request models only." is self-contradictory; say "request models use `extra="forbid"`". (d) `/v1/health` being open is the writer's interpretation of Contract "auth X-API-Key": decision 2 only covers the unset-key case, so orchestrator should confirm it once (harmless: status word, one timestamp, one count). (e) Starlette 1.10's `TestClient` prints a deprecation warning about `httpx`; not an error (no `filterwarnings = error` in pyproject), so ignore.

After issues 1-4 and 5-7 are applied, the spec is approvable without another full review; a quick check of the Errors table, Data example 3 and the test list is enough.

### Round 2
Verdict: APPROVE

Round 1 issues 1-12 are resolved in the revised spec:
- The error shape is FastAPI-native with `err()`, and `errors.py` is gone. The Errors table and Data example 3 are consistent: the `bbox` message matches the real `EventFilter` text and the `limit=0` example uses the native 422 list.
- Test counts are T11a 14 and T11b 14, with the merges as proposed.
- The Goal states 4 attempts in total.
- `INGEST_STALE_AFTER_S` is declared and compared with `.total_seconds()`.
- The lifecycle is specified: start lock, `Condition` guarding `pending` and `_closed`, `finally` decrement, module constants read at call time, the 1 KiB read inside the deadline.
- The reload logic, the pending cap and `verify_signature` are removed.
- `storage_error` and `O_TRUNC` are in place.
- `json_response` accepts sequences, `strict_query` is route-level after auth, the CLI upper-cases the log level, and the T03 dependency is explicit.

Implementer notes (minor, not blocking; no spec change needed):
1. `_ensure_started()` runs before the `_closed` check in `dispatch`. If `close()` ran on a never-started dispatcher (`loop.close()` called), a later `dispatch` would start a thread on a closed loop. Check `_closed` (under the `Condition`) inside `_ensure_started`, or before it, so the `dispatch` after `close` returns 0 path never starts a thread.
2. In `close()`, wait for the cancel-all coroutine's future (`run_coroutine_threadsafe(...).result(timeout)`) before `loop.call_soon_threadsafe(loop.stop)`. Otherwise the stop can win and leave tasks uncancelled and the client unclosed.
3. In `_deliver`, catch the builtin `TimeoutError` (what `asyncio.wait_for` raises on 3.12) as well as `httpx.TimeoutException`, and map it to `error="deadline"`.
4. Round 1 issue-list text still mentions `verify_signature` and `MAX_PENDING_DELIVERIES`; those are historical and the spec body supersedes them.

## Deviations
T11a (implementer, 28 Nov):
- Test functions: 17 (events 5, evidence 2, misc 9, cli 1; 72 cases with parametrisation) instead of 14: `test_auth_matrix` split from the open-routes/auth-order check, `test_baselines` split into ok / defaults / errors. All assertions from the spec are kept.
- `schemas.py` already contains the three T11b subscription models; `SubscriptionCreate.url` has no validator yet (T11b adds it).
- Handler signatures put `request: Request` first (a parameter without default cannot follow `Query(...)` defaults).
- `app.py` marks T11b edit points with `# T11b:` comments: import `routes_subscriptions` BEFORE `include_router(protected)` (routes are copied at include time), create `subscriptions`/`dispatcher` on `app.state`, call `dispatcher.close` after the hook `AsyncExitStack` in `_lifespan`.
- Auth matrix also covers a non-ASCII key (sent as latin-1 bytes) -> 401, not a TypeError.

T11b (implementer, 28 Nov):
- Review Round 2 notes applied: `dispatch` after `close()` never starts a thread (`_stopping` is checked under the start lock, and `_closed` before scheduling); `close()` waits for the cancel-all coroutine before stopping the loop; the builtin `TimeoutError` (the `wait_for` deadline) is mapped to `error="deadline"`.
- Other `httpx.TimeoutException`s (ConnectTimeout, ReadTimeout) are logged with their class name, as in the spec's error examples; only the hard deadline is `"deadline"`. `httpx.InvalidURL` and `OSError` are also treated as retryable failures.
- Tests: 14 test functions as specified (6 + 8; 32 cases with parametrisation). `test_attempt_boundaries[deadline]` counts log records, not respx calls (respx does not record a cancelled request).
- `tests/api/conftest.py` (T11a file): the `build_app` fixture now closes each app's dispatcher at teardown (it creates an event loop in `__init__`), so no unclosed-loop ResourceWarnings.
- `SubscriptionStore._write` also calls `fchmod(0o600)` on the tmp file, because `os.open` mode does not change a stale tmp's permissions.
