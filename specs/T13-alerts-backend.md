# T13 Alerts app backend
Status: done
Brief: A separate service (`src/alertsapp/`) that consumes ONLY the layer's public REST API and signed webhooks: users define alert rules, the app receives and verifies webhooks, matches events against rules, stores alerts and exposes a small JSON API (plus SSE) for the T14 UI. It proves the layer is a platform.

## Goal
- A second, independent consumer of the layer: it imports nothing from `seclayer`, reads none of its files, and shares no Python types with it (enforced by a test).
- Users (customs, Frontex, compliance analysts) create **rules** (target + event types + thresholds + channels). Matching events become **alerts** in a feed that can be acknowledged.
- Resilient by construction: webhooks are at-least-once and not persisted by the layer (T11), so the app (1) dedupes on `event.id` and (2) backfills from `GET /v1/events` on startup and every 60 s, from a persisted watermark.
- The layer API key never leaves the server: evidence reaches the UI through a proxy route.
- No Contract change (REST and webhook are used exactly as frozen in CLAUDE.md §4.3 and T11). No new dependency (`fastapi`, `httpx`, `h3`, `pydantic`, `pydantic-settings`, `python-ulid`, `uvicorn` are already declared; `respx`, `pytest-asyncio` are dev dependencies). `uv.lock` is NOT touched.
- Demo path: the alert for the synthetic `XX-SYN01` aircraft (and for EKCH disruptions) appears in the feed within seconds of the layer emitting the event.

### Split: two implementation units (T13a about 1 h, T13b about 1.25 h, sequential; each fits the 2 h budget)
- **T13a (domain, no network):** settings, models, pure matching, atomic storage, signature check, engine (dedupe + alert creation), seed rules. Fully testable without HTTP.
- **T13b (I/O):** layer client, subscription bootstrap + backfill loop, FastAPI app (rules, alerts, evidence proxy, webhook receiver, status, sync), SSE stream, Slack notifier, CLI. T13b is the only part that can be cut down (cut order: Slack, then SSE; the rest is on the demo path).

## Files
- create: `src/alertsapp/__init__.py` (`__version__ = "0.1.0"`)
- create: `src/alertsapp/__main__.py` (CLI, `main`) (T13b)
- create: `src/alertsapp/settings.py` (`AlertsSettings`, `get_settings`)
- create: `src/alertsapp/models.py` (own pydantic models: layer-event subset, `Rule`, `Alert`, API bodies)
- create: `src/alertsapp/matching.py` (pure functions: normalisation, area parsing, `rule_matches`, `matching_rules`)
- create: `src/alertsapp/storage.py` (`atomic_write_json`, `RuleStore`, `AlertStore`, `StateStore`, `SubscriptionFile`, `StoreError`)
- create: `src/alertsapp/signature.py` (`verify_signature`)
- create: `src/alertsapp/engine.py` (`AlertEngine`, `HandleResult`)
- create: `src/alertsapp/seed.py` (`seed_demo_rules`)
- create: `src/alertsapp/layer_client.py` (`LayerClient`, `LayerError` family, `EvidenceBlob`) (T13b)
- create: `src/alertsapp/layer_sync.py` (`LayerSync`, `BackfillResult`, `SyncStatus`) (T13b)
- create: `src/alertsapp/notify.py` (`AlertBroker`, `sse_frames`, `SlackNotifier`) (T13b)
- create: `src/alertsapp/app.py` (`create_app`, routes, lifespan) (T13b)
- create: `tests/alerts/conftest.py`, `tests/alerts/test_alerts_matching.py`, `test_alerts_signature.py`, `test_alerts_storage.py`, `test_alerts_engine.py`, `test_alerts_hooks.py`, `test_alerts_layersync.py`, `test_alerts_api.py`, `test_alerts_stream.py`, `test_alerts_isolation.py` (unique basenames, no `__init__.py`; T13a owns the first four, T13b the rest)
- orchestrator modifies `pyproject.toml` (1 line: add `"src/alertsapp"` to `[tool.hatch.build.targets.wheel] packages`). The implementer does NOT touch it; after the orchestrator's edit run `uv sync` so `alertsapp` is importable.
- NOT touched: `pyproject.toml` (by the implementer), `uv.lock`, anything under `src/seclayer/`, CLAUDE.md.
- T14 will add static files under `src/alertsapp/static/` (see "App wiring"); T13 only mounts the directory if it exists.

## Interfaces

### Settings (`settings.py`)
```python
class AlertsSettings(BaseSettings):
    # model_config: env_prefix="ALERTS_", env_file=".env", extra="ignore"
    layer_url: str = "http://127.0.0.1:8000"          # ALERTS_LAYER_URL (trailing "/" stripped)
    layer_api_key: SecretStr | None = None            # ALERTS_LAYER_API_KEY (sent as X-API-Key)
    public_url: str = "http://127.0.0.1:8100"         # ALERTS_PUBLIC_URL: base URL the LAYER can reach; callback = public_url + "/hooks/layer"
    data_dir: Path = Path("data/alerts-app")          # ALERTS_DATA_DIR (resolved to absolute; created on startup)
    host: str = "127.0.0.1"                           # ALERTS_HOST
    port: int = Field(8100, ge=1, le=65535)           # ALERTS_PORT
    slack_webhook_url: SecretStr | None = None        # ALERTS_SLACK_WEBHOOK_URL (optional)
    seed_demo_rules: bool = True                      # ALERTS_SEED_DEMO_RULES
    backfill_interval_s: float = Field(60.0, ge=1.0)  # ALERTS_BACKFILL_INTERVAL_S
    first_run_backfill_hours: int = Field(0, ge=0, le=168)   # ALERTS_FIRST_RUN_BACKFILL_HOURS (0 = start from "now")
    cors_origins: str = ""                            # ALERTS_CORS_ORIGINS, comma separated; empty = no CORS middleware
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"   # ALERTS_LOG_LEVEL

    @property
    def callback_url(self) -> str: ...                # f"{public_url}/hooks/layer"

def get_settings() -> AlertsSettings: ...
```
The app never reads `SECLAYER_*` variables. The default `data_dir` is gitignored by the existing `data/` rule and does not collide with the layer's `data/events`, `data/evidence`, ... directories; it is only ever written by this process.

### Models (`models.py`)
All timestamps are UTC, serialised as `...Z` (a local `UtcDatetime = Annotated[AwareDatetime, AfterValidator(to_utc), PlainSerializer(iso_z, when_used="json")]`; do NOT import it from `seclayer`).

```python
class _LayerIn(BaseModel):
    model_config = ConfigDict(extra="ignore")        # survives layer schema additions

class LayerTime(_LayerIn):      start: UtcDatetime; end: UtcDatetime; detected_at: UtcDatetime
class LayerLocation(_LayerIn):  h3: str; point: tuple[float, float]                      # [lon, lat]
class LayerSubject(_LayerIn):
    kind: str
    icao24: str | None = None; registration: str | None = None; callsign: str | None = None
    type_code: str | None = None; operator: str | None = None; airfield: str | None = None
class LayerEvidence(_LayerIn):  id: str; kind: str; sha256: str | None = None; source: str | None = None
class LayerBaseline(_LayerIn):  metric: str; observed: float; expected: float; ratio: float | None = None; window_days: int
class LayerEvent(_LayerIn):
    id: str                                          # "evt_<ULID>"
    type: str                                        # plain str, NOT an enum: a new layer type must not break parsing
    time: LayerTime; location: LayerLocation; subject: LayerSubject
    score: float = Field(ge=0, le=1); confidence: float = Field(ge=0, le=1)
    baseline: LayerBaseline | None = None
    summary: str
    evidence: list[LayerEvidence] = []

TargetKind = Literal["airfield", "aircraft", "operator", "area"]
Channel = Literal["feed", "slack"]

class Target(BaseModel):                             # extra="forbid"
    kind: TargetKind
    value: str                                       # validated + normalised per kind, see "Targets"

class RuleCreate(BaseModel):                         # POST/PUT body; extra="forbid"
    name: str = Field(min_length=1, max_length=100)  # stripped
    target: Target | None = None                     # null = no target restriction (every event of the chosen types)
    event_types: list[str] = []                      # [] = any type; each 1..64 chars, lower-cased, de-duplicated
    min_score: float = Field(0.0, ge=0, le=1)
    min_confidence: float = Field(0.0, ge=0, le=1)
    channels: list[Channel] = ["feed"]               # de-duplicated; "feed" is always present (added if missing)
    enabled: bool = True

class Rule(RuleCreate):
    id: str                                          # "rul_" + ULID
    created_at: UtcDatetime
    updated_at: UtcDatetime

class Alert(BaseModel):
    id: str                                          # "alr_" + ULID (sortable by creation time)
    rule_id: str
    rule_name: str                                   # snapshot, so alerts stay readable after the rule is deleted or renamed
    event_id: str
    created_at: UtcDatetime
    status: Literal["new", "ack"] = "new"
    acked_at: UtcDatetime | None = None
    event: dict[str, Any]                            # the event exactly as received (raw JSON object, all fields kept, incl. provenance/geometry)

class AlertsPage(BaseModel):                         # GET /api/alerts
    items: list[Alert]
    next_cursor: str | None
    new_total: int                                   # count of ALL alerts with status "new" (ignores the query filters), for a badge

class StatusOut(BaseModel):                          # GET /api/status
    layer_url: str
    layer_connected: bool                            # last layer call succeeded
    subscription_id: str | None
    last_webhook_at: UtcDatetime | None              # in memory only
    last_backfill_at: UtcDatetime | None
    last_error: str | None                           # short code/message, never a secret
    rules_total: int
    alerts_new: int
    slack_configured: bool
```
`Alert.event` is stored raw (not the parsed subset) so the UI sees the full event; the parsed `LayerEvent` is used only for matching.

### Matching (`matching.py`, pure, no I/O)
```python
H3_MAX_RESOLUTION: int = 7

class H3Area(NamedTuple):    cell: str
class BBoxArea(NamedTuple):  min_lon: float; min_lat: float; max_lon: float; max_lat: float

def normalize_icao24(v: str) -> str:            # strip + lower
def normalize_registration(v: str) -> str:      # upper, then remove every char not in [A-Z0-9]:  "XX-SYN01" -> "XXSYN01"
def normalize_operator(v: str) -> str:          # casefold + collapse whitespace runs to one space + strip
def parse_area(value: str) -> H3Area | BBoxArea:  # raises ValueError("...") with a short message
def rule_matches(rule: Rule, event: LayerEvent) -> bool
def matching_rules(rules: Iterable[Rule], event: LayerEvent) -> list[Rule]     # skips disabled rules; keeps input order
```

### Storage (`storage.py`, one process owns all writes)
```python
class StoreError(Exception): ...                 # unreadable/corrupt/wrong-version file, or a failed write

def atomic_write_json(path: Path, obj: object, *, mode: int = 0o644) -> None:
    """json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False) -> <path>.tmp opened with
    os.open(tmp, O_WRONLY|O_CREAT|O_TRUNC, mode); flush; os.fsync; os.replace(tmp, path) (called through the `os`
    module so tests can monkeypatch it); tmp unlinked in finally. OSError -> StoreError."""

MAX_RULES: int = 200
MAX_ALERTS: int = 2000             # oldest are dropped first (honest limit: whole-file rewrite on each change)
# Processed event IDs are durable and include events matching no rule. This is
# intentionally unbounded for the demo: evicting an ID could let a delayed
# duplicate match a rule created later.

class RuleStore:
    def __init__(self, path: Path) -> None            # path.parent created; loads if the file exists; corrupt -> StoreError
    @property
    def initialized(self) -> bool                     # True if rules.json existed at construction or has been written (used by the seeder)
    def list(self) -> list[Rule]                      # ascending id (= creation order)
    def get(self, rule_id: str) -> Rule | None
    def create(self, body: RuleCreate, *, now: datetime | None = None) -> Rule     # >MAX_RULES -> RuleLimitError
    def update(self, rule_id: str, body: RuleCreate, *, now: datetime | None = None) -> Rule | None   # full replace, keeps id/created_at
    def delete(self, rule_id: str) -> bool

class RuleLimitError(Exception): ...

class AlertStore:
    def __init__(self, path: Path) -> None
    def add(self, rule: Rule, event_id: str, event: dict[str, Any], *, now: datetime | None = None) -> Alert | None
        """None if (rule.id, event_id) already has an alert (second dedupe line). Persists before returning."""
    def has(self, rule_id: str, event_id: str) -> bool
    def get(self, alert_id: str) -> Alert | None
    def list(self, *, status: Literal["new", "ack"] | None = None, rule_id: str | None = None,
             limit: int = 50, cursor: str | None = None) -> tuple[list[Alert], str | None]
        """Newest first (id descending). cursor = the id of the last item of the previous page; returns items with id < cursor.
        next_cursor = last item's id if more items remain, else None."""
    def newer_than(self, alert_id: str | None, limit: int = 100) -> list[Alert]       # ascending; for replay include full timestamp bucket of alert_id
    def ack(self, alert_id: str, *, now: datetime | None = None) -> Alert | None      # idempotent: acked_at set only the first time
    def count_new(self) -> int

class StateStore:                                     # <data_dir>/state.json
    def __init__(self, path: Path) -> None
    backfill_watermark: str | None                    # newest event id seen BY BACKFILL; None = never initialised
    def seen(self, event_id: str) -> bool
    def mark_seen(self, event_id: str) -> None        # durable, idempotent; persists before returning
    def set_watermark(self, event_id: str) -> None    # persists

class SubscriptionFile:                               # <data_dir>/layer_subscription.json, mode 0600
    id: str; url: str; layer_base_url: str | None; secret: str; created_at: datetime # None only for legacy v1 file; never reusable/deletable by ID alone
    @classmethod
    def load(cls, path: Path) -> "SubscriptionFile | None"       # None if missing; v1 loads with layer_base_url=None; corrupt/other version -> StoreError
    def save(self) -> None
```
Files in `ALERTS_DATA_DIR`: `rules.json` (`{"version":1,"rules":[...]}`), `alerts.json` (`{"version":1,"alerts":[...]}`), `state.json` (`{"version":1,"backfill_watermark":...,"processed_event_ids":[...]}`), `layer_subscription.json` (`{"version":2,"id","url","layer_base_url","secret","created_at"}`). All writes go through `atomic_write_json`; the in-memory state changes only after the replace succeeded. One `threading.Lock` per store. The processed ID set is durable and deliberately unbounded for this single-process demo; disk growth is proportional to events handled. `layer_base_url` is normalized by lower-casing scheme/host and removing trailing slashes (preserving port and path); query, fragment, and userinfo are invalid. A legacy v1 subscription file loads with `layer_base_url=None`; it is never reused or deleted by ID alone, so bootstrap creates and persists a v2 subscription on the current layer.

### Signature (`signature.py`)
```python
SIGNATURE_PREFIX: str = "sha256="
def verify_signature(secret: str, raw_body: bytes, header: str | None) -> bool:
    """False if header is None/empty or lacks the prefix. expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest();
    return hmac.compare_digest(expected.encode("utf-8"), header.encode("utf-8", errors="replace")). Never raises."""
```

### Engine (`engine.py`)
```python
@dataclass(frozen=True)
class HandleResult:
    status: Literal["processed", "duplicate", "invalid"]
    event_id: str | None
    alerts: tuple[Alert, ...]

class AlertEngine:
    def __init__(self, rules: RuleStore, alerts: AlertStore, state: StateStore,
                 broker: "AlertBroker | None" = None, slack: "SlackNotifier | None" = None) -> None: ...
    def handle_event(self, raw: Mapping[str, Any], *, source: Literal["webhook", "backfill"]) -> HandleResult:
        """Synchronous, no awaits; call it on the event-loop thread (it schedules Slack tasks and publishes to the SSE broker)."""
```

### Seed (`seed.py`)
```python
DEMO_RULES: tuple[RuleCreate, ...]   # the three rules below
def seed_demo_rules(rules: RuleStore) -> int:   # creates DEMO_RULES iff not rules.initialized; returns the number created
```

### Layer client (`layer_client.py`, T13b)
```python
class LayerError(Exception): ...
class LayerUnavailable(LayerError): ...                   # transport error, timeout, or HTTP 5xx
class LayerRejected(LayerError):                          # HTTP 4xx other than 404 (401 bad key, 409 limit, 422 ...)
    status_code: int; code: str | None
class LayerNotFound(LayerError):                          # HTTP 404
    code: str | None                                      # detail.code of the layer error body

@dataclass(frozen=True)
class EventsPage:
    items: list[dict[str, Any]]                           # raw event objects, newest first
    next_cursor: str | None

@dataclass(frozen=True)
class EvidenceBlob:
    content: bytes; media_type: str; sha256: str | None   # from the X-Sha256 header

class LayerClient:
    def __init__(self, base_url: str, api_key: str | None, *, timeout_s: float = 10.0,
                 client: httpx.AsyncClient | None = None) -> None
        """Own httpx.AsyncClient (base_url, header X-API-Key when a key is set, follow_redirects=False) unless one is injected.
        The key is never logged; repr() must not show it."""
    async def aclose(self) -> None
    async def list_events(self, *, limit: int = 100, cursor: str | None = None,
                          since: datetime | None = None, types: Sequence[str] | None = None) -> EventsPage
    async def list_subscriptions(self) -> list[dict[str, Any]]
    async def create_subscription(self, url: str, flt: Mapping[str, Any], secret: str) -> dict[str, Any]   # {"id","created_at"}
    async def delete_subscription(self, subscription_id: str) -> None                                       # 204 or 404 both fine
    async def get_evidence(self, event_id: str, evidence_id: str) -> EvidenceBlob
    async def health(self) -> dict[str, Any]
```
Error mapping (all methods): `httpx.TransportError`/timeout -> `LayerUnavailable`; 5xx -> `LayerUnavailable`; 404 -> `LayerNotFound(code)`; other 4xx -> `LayerRejected`. A missing `layer_api_key` is not special-cased: the layer answers 401/503 and that surfaces as `LayerRejected`/`LayerUnavailable`. `since` is sent as `...Z` ISO text; `types` as repeated `type=` parameters.

### Layer sync (`layer_sync.py`, T13b)
```python
SUBSCRIPTION_FILTER: dict[str, Any] = {"type": ["airport_disruption", "watchlist_flight"], "min_score": 0}
BACKFILL_PAGE_LIMIT: int = 100
BACKFILL_MAX_EVENTS: int = 1000
RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)   # then 30 s forever

@dataclass(frozen=True)
class BackfillResult:
    fetched: int; processed: int; new_alerts: int; truncated: bool

class LayerSync:
    def __init__(self, settings: AlertsSettings, client: LayerClient, engine: AlertEngine, state: StateStore,
                 subscription_path: Path, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 now: Callable[[], datetime] = utcnow) -> None
        """Loads <data_dir>/layer_subscription.json if present (so the webhook secret is available even while the layer is down)."""
    @property
    def secret(self) -> str | None                        # HMAC secret for /hooks/layer; None until a subscription exists
    @property
    def subscription_id(self) -> str | None
    def status(self) -> "SyncStatus"                      # connected, last_backfill_at, last_error (mutable snapshot fields)
    def note_webhook(self) -> None                        # sets last_webhook_at
    async def ensure_subscription(self) -> None
    async def backfill(self, *, max_events: int = BACKFILL_MAX_EVENTS) -> BackfillResult
    async def run_forever(self) -> None                   # bootstrap with backoff, then backfill every backfill_interval_s; never raises except CancelledError
```
`utcnow` is a local helper (`datetime.now(UTC)`), not imported from `seclayer`.

### Notify (`notify.py`, T13b)
```python
class AlertBroker:                                        # in-process pub/sub for SSE
    def subscribe(self) -> "asyncio.Queue[Alert]"         # maxsize 100
    def unsubscribe(self, q: "asyncio.Queue[Alert]") -> None
    def publish(self, alert: Alert) -> None               # non-blocking; a full queue drops its OLDEST item, never blocks or raises

KEEPALIVE_S: float = 15.0
async def sse_frames(broker: AlertBroker, alerts: AlertStore, *, last_event_id: str | None,
                     keepalive_s: float = KEEPALIVE_S, is_disconnected: Callable[[], Awaitable[bool]] | None = None) -> AsyncIterator[str]:
    """Yields first 'retry: 3000\n\n', then replay, then live broker frames and keepalives. Subscribe before replay.
    For Last-Event-ID, replay the full ULID millisecond bucket containing that ID (timestamp prefix equal), plus
    newer timestamp buckets; this recovers a lower-suffix alert inserted after disconnect but before reconnect.
    ULID timestamp prefixes and full IDs use fixed-width Crockford order. Track exact IDs emitted by this replay
    and skip only those if also queued live; never infer delivery from <= the greatest ID. Replay is capped at 100
    alerts; on overflow the client reconciles against GET /api/alerts. T14 keeps exact alert IDs across reconnects
    and deduplicates replayed frames; the REST feed is the reconciliation source. Unsubscribe in finally."""

def format_alert_line(alert: Alert) -> str:               # one line for Slack, see Behaviour 9

class SlackNotifier:
    def __init__(self, webhook_url: str, *, client: httpx.AsyncClient | None = None, timeout_s: float = 5.0) -> None   # url never logged
    def schedule(self, alert: Alert) -> None              # asyncio.create_task(self._send(alert)), strong ref kept in a set until done
    async def _send(self, alert: Alert) -> None           # POST {"text": line}; 1 retry after 1 s on error/5xx; failures logged at WARNING, never raised
    async def aclose(self) -> None
```

### App (`app.py`, T13b)
```python
def create_app(settings: AlertsSettings | None = None, *,
               layer_client: LayerClient | None = None,
               start_sync: bool = True) -> FastAPI: ...
```
`start_sync=False` skips the background loop (tests drive `app.state.layer_sync` by hand). `app.state`: `settings`, `rules: RuleStore`, `alerts: AlertStore`, `state: StateStore`, `engine: AlertEngine`, `broker: AlertBroker`, `layer: LayerClient`, `layer_sync: LayerSync`, `slack: SlackNotifier | None`.

Routes (all JSON; errors use the layer's shape `{"detail": {"code", "message"}}` via a local `err(status, code, message) -> HTTPException`; FastAPI's native 422/404/405 stay as they are):

| Method | Path | Body / query | Success |
|---|---|---|---|
| GET | `/api/rules` | | `200 list[Rule]` (Rule fields only; never secrets or credentials) |
| POST | `/api/rules` | `RuleCreate` | `201 Rule` |
| GET | `/api/rules/{rule_id}` | | `200 Rule` |
| PUT | `/api/rules/{rule_id}` | `RuleCreate` (full replace) | `200 Rule` |
| DELETE | `/api/rules/{rule_id}` | | `204` (its alerts are kept) |
| GET | `/api/alerts` | `status=new\|ack`, `rule_id`, `limit=50` (1..200), `cursor` | `200 AlertsPage` |
| GET | `/api/alerts/{alert_id}` | | `200 Alert` |
| POST | `/api/alerts/{alert_id}/ack` | | `200 Alert` (idempotent) |
| GET | `/api/alerts/{alert_id}/evidence/{ev_id}` | | evidence bytes (proxy) |
| GET | `/api/stream` | header `Last-Event-ID` optional | `text/event-stream` |
| GET | `/api/status` | | `200 StatusOut` |
| POST | `/api/sync` | | `200 {"fetched","processed","new_alerts","truncated"}` (runs a backfill now) |
| POST | `/hooks/layer` | raw webhook body | `200 {"status","alerts"}` |

CLI: `python -m alertsapp [--host HOST] [--port PORT] [--log-level debug|info|warning|error]`, `def main(argv: Sequence[str] | None = None) -> int` (override the settings via `model_copy(update=...)`, upper-case the level first, `uvicorn.run(create_app(settings), host=..., port=..., log_level=...)`, one worker, no reload; argparse errors exit 2; `if __name__ == "__main__": raise SystemExit(main())`). The documented demo command is `python -m alertsapp --port 8100`.

## Behaviour

### 1. Targets and matching
Target validation (a `model_validator` on `Target`; failures are native 422):
- `airfield`: stripped, upper-cased, must match `^[A-Z0-9]{4}$`.
- `aircraft`: stripped; must be non-empty and `len(normalize_registration(value)) <= 12`. The stored `value` is the stripped text as typed (the UI shows it as typed); matching uses both normalisations.
- `operator`: stripped, collapsed whitespace, `len >= 3` (a 1-2 letter substring would match everything).
- `area`: `parse_area` must succeed. Accepted forms: an H3 cell string (`h3.is_valid_cell`, `h3.get_resolution <= 7`; stored lower-case) or a bbox `"minLon,minLat,maxLon,maxLat"` (four finite floats, lon in [-180, 180], lat in [-90, 90], min <= max; antimeridian crossing is not supported, same as the layer). A cell finer than res 7 or an inverted bbox is rejected.

`rule_matches(rule, event)`, all conditions AND-combined, `False` immediately if `not rule.enabled`:
1. `rule.event_types` empty, or `event.type in rule.event_types` (compare lower-cased).
2. `event.score >= rule.min_score` and `event.confidence >= rule.min_confidence` (equality passes).
3. Target (skipped when `rule.target is None`):
   - `airfield`: `event.subject.airfield is not None and event.subject.airfield.upper() == target.value`.
   - `aircraft`: let `v = target.value`; match if `subject.icao24` is set and `normalize_icao24(subject.icao24) == normalize_icao24(v)`, OR `subject.registration` is set and `normalize_registration(subject.registration) == normalize_registration(v)`. (A rule value is not classified as hex vs registration: both comparisons are always tried, so "00ffee", "00FFEE", "xx-syn01", "XX SYN01" all work.)
   - `operator`: `subject.operator` is set and `normalize_operator(target.value) in normalize_operator(subject.operator)` (casefolded substring).
   - `area`/`H3Area`: `h3.cell_to_parent(event.location.h3, h3.get_resolution(cell)) == cell` (parent match for any resolution <= 7; the event's own cell is res 7). A rule cell coarser than the event cell never raises; an invalid event cell makes the rule not match (caught, False).
   - `area`/`BBoxArea`: `min_lon <= point[0] <= max_lon and min_lat <= point[1] <= max_lat` (inclusive).
4. Matching never raises for a well-formed `LayerEvent`; `matching_rules` isolates each rule in `try/except Exception` (log ERROR with the rule id, skip it).

### 2. Engine: `handle_event(raw, source)`
1. `LayerEvent.model_validate(raw)`; `ValidationError` -> log WARNING (event id if present, error count; never the whole body) and return `HandleResult("invalid", id_or_None, ())`.
2. `state.seen(event.id)` -> return `HandleResult("duplicate", event.id, ())`. This is the "dedupe on event.id" rule (delivery is at-least-once, and backfill overlaps webhooks).
3. `matched = matching_rules(rules.list(), event)`.
4. For each matched rule: `alert = alerts.add(rule, event.id, raw_dict, now=...)` (`raw_dict` = `dict(raw)` as received); skip when it returns `None`.
5. `state.mark_seen(event.id)` AFTER the alerts are persisted. A crash between the two writes re-processes the event on the next delivery, and `AlertStore.add`'s `(rule_id, event_id)` check prevents double alerts.
6. For each new alert: `broker.publish(alert)` (if a broker is set); if `"slack" in rule.channels` and a notifier is set: `slack.schedule(alert)`. Neither can raise into the caller (wrap each in `try/except Exception`, log).
7. Persist the processed event ID durably, including when it matched no rules, then return `HandleResult("processed", event.id, tuple(new_alerts))`. Store failures propagate; do not mark seen if alert persistence failed. Persisting the event ID after partial per-rule alert writes is safe because each alert write is independently durable and idempotent; if recording the ID fails, retry fills any missing alerts.
8. Rules created after an event ID has been durably processed do not retro-alert, including after restart (documented behaviour; no replay-on-create).

### 3. Layer bootstrap: `ensure_subscription()`
Goal: exactly ONE layer subscription owned by this app, whose secret only this app knows.
1. `stored = SubscriptionFile.load(...)`; `callback = settings.callback_url`; `layer_base = normalize_layer_base(settings.layer_url)`.
2. `subs = await client.list_subscriptions()` on the currently configured layer base.
3. Reuse only if `stored` exists, `stored.layer_base_url == layer_base`, `stored.url == callback`, AND the current list contains an entry with both `id == stored.id` and `url == stored.url`. Then keep the saved ID and secret byte-for-byte unchanged; do not POST. Restart and unchanged normalized layer/callback URLs preserve the subscription and secret.
4. If reuse fails, a stored subscription may be deleted only when `stored.layer_base_url == layer_base` AND the current list confirms both its exact ID and its exact persisted `stored.url`; never call DELETE based on the ID alone, and never delete when the listed URL differs from `stored.url`. This lets a callback URL change clean up the app's confirmed old callback while protecting another subscription if an ID was reused or its URL changed. If the layer base changed, do not reuse or delete the old identity: it belongs to the previous layer, which is not queried here. Orphan cleanup is allowed only for listed entries whose URL exactly equals this app's current callback URL; entries with any other URL are untouched. A list entry's URL is the ownership boundary.
5. `secret = secrets.token_urlsafe(32)` (43 chars, within the layer's 16..256). `resp = await client.create_subscription(callback, SUBSCRIPTION_FILTER, secret)`; save `SubscriptionFile(id=resp["id"], url=callback, layer_base_url=layer_base, secret=secret, created_at=...)` with mode 0600. If saving fails, re-list and delete the new subscription only if that list confirms both returned ID and exact callback URL; then raise `StoreError`.
6. The cached `secret`/`subscription_id` are updated only after step 5 completed. Webhooks that arrive in between are answered 503 (the layer retries them).
7. `SUBSCRIPTION_FILTER` is exactly `{"type": ["airport_disruption", "watchlist_flight"], "min_score": 0}`: broad on purpose, all rule logic lives in the app. (Honest limit: a future event type is not delivered until this constant is extended; backfill uses no `type` filter, so it still sees every type.)
8. A layer subscription cap (409) or 401 surfaces as `LayerRejected`, recorded in `last_error`, and retried with backoff.

### 4. Backfill: `backfill()`
The watermark is advanced ONLY by backfill, never by webhooks (webhooks can arrive out of order; letting them move the watermark could hide an older event whose delivery failed). Processed event IDs, including unmatched events, are committed durably by `handle_event`; exact duplicate IDs remain duplicates across restart and cannot match a rule created later. For a newly handled event, persist alerts first, then persist its processed ID; if any write fails, return an error and do not mark it processed, so retry may safely finish any missing alerts (`AlertStore.add` is idempotent per rule/event). Backfill advances its watermark only after the entire selected batch has been processed and persisted. On partial failure it leaves the watermark unchanged and retries the range; already committed events are skipped by exact ID. Events arriving during a cursor walk at the newest end can be missed by that walk, but the next run starts from the saved newest observed ID and collects them. Events sharing a timestamp are ordered by the full ULID, not timestamp alone; compare IDs lexically and use the layer's exclusive cursor unchanged across pages.
1. `wm = state.backfill_watermark`.
2. **First run (`wm is None`):**
   - `first_run_backfill_hours == 0`: page newest-first through the complete head ULID timestamp bucket, persist each exact ID as ignored/processed, and set watermark to the newest ID (or `"evt_00000000000000000000000000"` if empty). Return `BackfillResult(0, 0, 0, False)`. No alerts for history: starting the app must not flood the feed with the 2025 backtest.
   - `> 0`: behave as below with `since = now - hours` and `wm` treated as the all-zero id.
3. Loop newest-first using the T11 REST contract: `cursor=None`, then pass each returned `next_cursor` unchanged; each page is ordered by full ULID descending and cursor pagination is exclusive. A ULID's first 10 Crockford characters encode its millisecond timestamp; compare the full IDs for ordering within that bucket. Remember the first ID as `newest`; collect unseen events newer than the watermark and continue through the entire watermark timestamp bucket, even for IDs lexically `<= wm`, then stop only at an older timestamp. This overlap is required because an event inserted during a walk can have a lower random suffix in the same millisecond as the observed watermark. Durable exact-ID dedupe suppresses the repeated bucket on later runs. An insertion after the cursor has passed the head is picked up next cycle. Arbitrarily backdated IDs older than the watermark bucket are outside the polling guarantee.
4. If the cap stopped the loop with more pending: `truncated=True`, log WARNING with the count of unfetched pages; the older events in the gap are skipped (honest limit).
5. Process `reversed(collected)` (oldest first) with `engine.handle_event(item, source="backfill")`.
6. Only after every collected event has completed, `state.set_watermark(newest)` if `newest` is newer than the old watermark timestamp (or the old watermark is absent). Record `last_backfill_at`, `connected = True`, `last_error = None`. A crash between event commits and watermark commit is safe: next run repeats the range and the durable processed IDs suppress duplicates. When first-run history is intentionally skipped (`first_run_backfill_hours == 0`), walk the current head timestamp bucket and persist those event IDs as ignored/processed before saving its newest ID as the watermark; this prevents late deliveries for that already-present bucket from firing against later rules.
7. `LayerUnavailable`/`LayerRejected` anywhere: set `connected = False`, `last_error = "<ExceptionName>: <short message>"`, and re-raise (the loop catches it; `POST /api/sync` maps it to 502). The watermark is not advanced on failure, so the next run repeats the same range.

`run_forever()`: `attempt = 0`; loop `await ensure_subscription()` until it succeeds, sleeping `RETRY_DELAYS_S[min(attempt, 5)]` between failures (`LayerError`, `StoreError`, `httpx` errors caught, logged at WARNING once per failure; `last_error` updated); then forever: `try: await backfill()` / `except (LayerError, ...): log` / `await sleep(backfill_interval_s)`. Any other exception is logged with traceback and the loop continues (a bug must not silently kill alerting). `asyncio.CancelledError` propagates. Every `LAYER_RECHECK = 10` cycles it also calls `ensure_subscription()` again (cheap) so a layer-side deletion or a layer data wipe self-heals.

### 5. Webhook receiver: `POST /hooks/layer`
1. Declared `async def hook(request: Request)`; no auth dependency; the HMAC is the auth.
2. `Content-Length` header (if present and an int) `> MAX_HOOK_BYTES = 2_097_152` -> `err(413, "payload_too_large", ...)`. Read `raw = await request.body()`; `len(raw) > MAX_HOOK_BYTES` -> 413 as well.
3. `secret = layer_sync.secret`; `None` -> `err(503, "subscription_not_ready", "webhook secret not established yet")` (503 so the layer retries).
4. `verify_signature(secret, raw, request.headers.get("X-Signature"))` is verified on the RAW bytes, before any JSON parsing; `False` -> `err(401, "invalid_signature", "missing or invalid X-Signature")` (same body for missing and wrong, no oracle; nothing parsed, nothing stored, nothing logged except a WARNING with the client host).
5. `json.loads(raw)`; not an object with an object-valued `"event"` -> `err(400, "invalid_payload", "expected {subscription_id, delivery_id, event}")`.
6. `layer_sync.note_webhook()`; `result = engine.handle_event(body["event"], source="webhook")`. `subscription_id` is logged (DEBUG) with `delivery_id`/`X-Delivery-Id` but not required to equal ours (the HMAC already proves knowledge of the secret).
7. Respond `200 {"status": "processed" | "duplicate" | "ignored", "alerts": <int new alerts>}` (`invalid` event -> `"ignored"`, 200 not 4xx: a retry cannot fix a bad event, and a non-2xx would trigger 3 pointless retries). The whole handler does no network I/O (Slack is a background task), so it answers well inside the layer's 5 s read timeout.
8. The body is never logged and never written to disk except as part of `Alert.event`.

### 6. Rules API
1. Body validation is pydantic's (native 422), including target normalisation.
2. `POST` -> `RuleStore.create`; `RuleLimitError` -> `err(409, "rule_limit_reached", ...)`; `StoreError` -> `err(500, "storage_error", ...)`.
3. `GET/PUT/DELETE {rule_id}`: not matching `^rul_[0-9A-HJKMNP-TV-Z]{26}$` or unknown -> `err(404, "rule_not_found", ...)`. `PUT` is a full replace (id and `created_at` kept, `updated_at` = now). `DELETE` keeps the rule's alerts (they carry `rule_name`).

### 7. Alerts API
1. `GET /api/alerts`: `status` outside `new|ack` is a native 422; `limit` 1..200 (native 422 otherwise); an unknown `rule_id` is not an error (empty page); a malformed `cursor` (not `alr_` + 26 Crockford chars) -> `err(400, "invalid_cursor", "malformed cursor")`. Response `AlertsPage` with `new_total = alerts.count_new()`.
2. `GET /api/alerts/{id}` and `POST .../ack`: malformed or unknown id -> `err(404, "alert_not_found", ...)`. `ack` sets `status="ack"` and `acked_at` once; repeating it returns the same alert unchanged.
3. There is no un-ack and no delete in this version.

### 8. Evidence proxy: `GET /api/alerts/{alert_id}/evidence/{ev_id}`
1. Alert unknown -> 404 `alert_not_found`. `ev_id` must match `^[A-Za-z0-9_-]{1,32}$` and be the `id` of an item in `alert.event["evidence"]`; otherwise 404 `evidence_not_found`. Nothing user-controlled other than these validated ids ever reaches the upstream URL, and the app only serves evidence belonging to events it has alerts for (so the UI cannot use the server-side key to read arbitrary layer data).
2. `blob = await layer.get_evidence(alert.event_id, ev_id)` (`GET {layer}/v1/events/{event_id}/evidence/{ev_id}` with `X-API-Key`).
3. Verify: if the snapshot's evidence item has a `sha256`, `hashlib.sha256(blob.content).hexdigest()` must equal it, else `err(502, "evidence_integrity_error", ...)` and the bytes are not served.
4. Return `Response(content=blob.content, media_type=blob.media_type, headers={"X-Sha256": <hex>, "Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})`.
5. Upstream errors: `LayerNotFound` -> 404 with the same code the layer gave (`evidence_not_found`, `evidence_file_missing`, `event_not_found`; default `evidence_not_found`); `LayerRejected` -> 502 `layer_rejected` (message never contains the key); `LayerUnavailable` -> 502 `layer_unavailable`.

### 9. Slack channel and SSE
- Slack: only when `ALERTS_SLACK_WEBHOOK_URL` is set (otherwise a rule's `"slack"` channel is stored but does nothing; `StatusOut.slack_configured` tells the UI). `format_alert_line(alert)`: `f"[{rule_name}] {summary} (score {score:.2f}, confidence {conf:.2f})"` with `&`, `<`, `>` escaped as `&amp;`, `&lt;`, `&gt;`, and any newline replaced by a space, truncated to 300 chars. `POST` JSON `{"text": line}`; one retry after 1 s; failures never affect storage or the webhook response.
- SSE `GET /api/stream`: `StreamingResponse(sse_frames(...), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})`. Frame format:
  ```
  id: alr_01M8H7K3Q9...
  event: alert
  data: {"id":"alr_...", ... full Alert JSON, one line ...}

  ```
  `Last-Event-ID` (sent by the browser on reconnect) triggers replay including the full millisecond timestamp bucket of that ID and up to 100 alerts total. This recovers a lower-suffix alert created while the client was disconnected. T14 retains seen alert IDs and deduplicates replayed frames by exact ID; on replay overflow it reconciles via `GET /api/alerts` (REST alert feed remains authoritative). Disconnect detection: `request.is_disconnected` is polled each keep-alive tick; the generator's `finally` unsubscribes.

### 10. App wiring and lifecycle
1. `create_app`: build settings; `data_dir.mkdir(parents=True, exist_ok=True)`; stores (`StoreError` on a corrupt file propagates: fail fast, never silently drop rules); `seed_demo_rules(rules)` if `settings.seed_demo_rules`; broker; Slack notifier if configured; `LayerClient` (injected or built from settings); `AlertEngine`; `LayerSync`.
2. If `layer_api_key` is unset: one WARNING (`ALERTS_LAYER_API_KEY is not set: the layer will reject every request`). The app still starts and serves rules/alerts.
3. Lifespan: if `start_sync`, `asyncio.create_task(layer_sync.run_forever())`; on shutdown cancel it, await it, `layer.aclose()`, `slack.aclose()`. The layer subscription is NOT deleted on shutdown (it is reused on the next start).
4. CORS: only if `cors_origins` is non-empty (`CORSMiddleware`, those origins, GET/POST/PUT/DELETE, no credentials). Same-origin is the intended setup.
5. Static UI hook: after all routers, `if (Path(__file__).parent / "static").is_dir(): app.mount("/", StaticFiles(directory=..., html=True), name="ui")`. `/api/*` and `/hooks/*` are registered first, so they win. T14 creates that directory.
6. Security posture (honest, for the pitch): the `/api` routes have no authentication in this version and bind to `127.0.0.1` by default; do not expose them publicly. `/hooks/layer` is protected by the HMAC. Secrets (layer key, subscription secret, Slack URL) are never returned by any route or written to logs. The subscription secret is stored in plaintext in a `0600` file (HMAC needs it).

### 11. Seed demo rules (`seed_demo_rules`)
Created once, when `rules.json` did not exist at startup (so deleting a seed rule sticks). All thresholds are 0 on purpose: a demo must not fail silently because of a score cut-off.
| name | target | event_types | channels |
|---|---|---|---|
| `EKCH airport disruptions` | `{"kind":"airfield","value":"EKCH"}` | `["airport_disruption"]` | `["feed"]` |
| `Any watchlist flight` | `null` | `["watchlist_flight"]` | `["feed"]` |
| `Synthetic demo aircraft XX-SYN01` | `{"kind":"aircraft","value":"XX-SYN01"}` | `[]` | `["feed"]` |

## Data examples

**1. Create a rule**
```
POST /api/rules
{"name": "Rossiya aircraft over the Baltic", "target": {"kind": "operator", "value": "  rossiya  "},
 "event_types": ["watchlist_flight"], "min_score": 0.5, "channels": ["feed", "slack"]}
-> 201
{"id": "rul_01M8J2F7Q4Z8W1X5B9C3D6E0GH", "name": "Rossiya aircraft over the Baltic",
 "target": {"kind": "operator", "value": "rossiya"}, "event_types": ["watchlist_flight"],
 "min_score": 0.5, "min_confidence": 0.0, "channels": ["feed", "slack"], "enabled": true,
 "created_at": "2026-11-28T14:10:00Z", "updated_at": "2026-11-28T14:10:00Z"}
```

**2. Webhook in, alert out** (layer -> app, then UI polls). The request is the layer's delivery for the synthetic aircraft (illustrative event; the exact signed vector is T11 Data example 6):
```
POST /hooks/layer
Content-Type: application/json
X-Signature: sha256=<hex HMAC_SHA256(secret, raw body)>
X-Delivery-Id: dlv_01M8J3A0Z5R3Q8W2N6B4C9D7F1
X-Attempt: 1

{"subscription_id":"sub_01M8J1XQ2T7V9B3D5F1G4H8J0K","delivery_id":"dlv_01M8J3A0Z5R3Q8W2N6B4C9D7F1","event":{"id":"evt_01M8J39ZT0XESK79KPSFVY8Q4V","type":"watchlist_flight","domain":"air","time":{"start":"2026-11-28T14:20:00Z","end":"2026-11-28T14:24:00Z","detected_at":"2026-11-28T14:24:05Z"},"location":{"h3":"871f05818ffffff","point":[12.65,55.62],"geometry":null},"subject":{"kind":"aircraft","icao24":"00ffee","registration":"XX-SYN01","callsign":null,"type_code":null,"operator":"Synthetic Demo Operator","airfield":null},"score":0.7,"confidence":0.9,"baseline":null,"summary":"Watchlisted aircraft XX-SYN01 airborne in EU airspace","evidence":[{"id":"ev1","kind":"watchlist_hit","uri":"evidence:sha256/…","sha256":"<64 hex>","source":"opensanctions","captured_at":"2026-11-28T14:24:00Z"}],"provenance":{"detector":"watchlist_flight@0.1","run_id":"live-20261128T1424","sources":[]},"related":[]}}
-> 200 {"status": "processed", "alerts": 2}          # "Any watchlist flight" and "Synthetic demo aircraft XX-SYN01"
-> same body re-delivered: 200 {"status": "duplicate", "alerts": 0}
-> bad X-Signature:        401 {"detail": {"code": "invalid_signature", "message": "missing or invalid X-Signature"}}
```
```
GET /api/alerts?status=new&limit=1
-> 200 {"items": [{"id": "alr_01M8J3A1B2C3D4E5F6G7H8J9KM", "rule_id": "rul_01M8J0…", "rule_name": "Synthetic demo aircraft XX-SYN01",
                   "event_id": "evt_01M8J39ZT0XESK79KPSFVY8Q4V", "created_at": "2026-11-28T14:24:06Z", "status": "new", "acked_at": null,
                   "event": { "id": "evt_01M8J39ZT0XESK79KPSFVY8Q4V", "type": "watchlist_flight", "...": "full event as received" }}],
        "next_cursor": "alr_01M8J3A1B2C3D4E5F6G7H8J9KM", "new_total": 2}
POST /api/alerts/alr_01M8J3A1B2C3D4E5F6G7H8J9KM/ack -> 200 {... "status": "ack", "acked_at": "2026-11-28T14:25:10Z" ...}
GET  /api/alerts/alr_01M8J3A1B2C3D4E5F6G7H8J9KM/evidence/ev1 -> 200, Content-Type: application/json, X-Sha256: <64 hex>   # bytes proxied from the layer
```

**3. Bootstrap against the layer** (what the app sends; the secret is generated, not configured):
```
GET  {ALERTS_LAYER_URL}/v1/subscriptions                  X-API-Key: <ALERTS_LAYER_API_KEY>
POST {ALERTS_LAYER_URL}/v1/subscriptions                  X-API-Key: <...>
  {"url": "http://127.0.0.1:8100/hooks/layer",
   "filter": {"type": ["airport_disruption", "watchlist_flight"], "min_score": 0},
   "secret": "<secrets.token_urlsafe(32)>"}
  -> 201 {"id": "sub_01M8J1XQ2T7V9B3D5F1G4H8J0K", "created_at": "2026-11-28T14:00:03Z"}
<ALERTS_DATA_DIR>/layer_subscription.json (0600): {"version":2,"id":"sub_01M8J1…","url":"http://127.0.0.1:8100/hooks/layer","layer_base_url":"http://127.0.0.1:8000","secret":"…","created_at":"…"}
```
Backfill: `GET /v1/events?limit=100` -> page 1 (`next_cursor: "evt_01M8…"`) -> `GET /v1/events?limit=100&cursor=evt_01M8…` -> after processing the entire watermark timestamp bucket, an older timestamp ends the walk.

**4. SSE**
```
GET /api/stream
retry: 3000

id: alr_01M8J3A1B2C3D4E5F6G7H8J9KM
event: alert
data: {"id":"alr_01M8J3A1B2C3D4E5F6G7H8J9KM","rule_id":"rul_…","rule_name":"Synthetic demo aircraft XX-SYN01","event_id":"evt_…","created_at":"2026-11-28T14:24:06Z","status":"new","acked_at":null,"event":{…}}

: keep-alive

```

**5. Slack line:** `[EKCH airport disruptions] 14 aircraft holding at EKCH, 11.7x the 90-day norm (score 0.87, confidence 0.60)`

## Errors and edge cases
| Situation | Status | Body |
|---|---|---|
| Missing/wrong `X-Signature` on `/hooks/layer` | 401 | `detail.code = invalid_signature` |
| Webhook secret not established yet (layer unreachable at first start) | 503 | `detail.code = subscription_not_ready` |
| Webhook body > 2 MiB | 413 | `detail.code = payload_too_large` |
| Valid signature, body not `{.., "event": {..}}` | 400 | `detail.code = invalid_payload` |
| Valid signature, event fails `LayerEvent` validation | 200 | `{"status":"ignored","alerts":0}` (WARNING logged) |
| Bad rule body (target value, ranges, unknown field, bad channel) | 422 | native FastAPI shape |
| Unknown/malformed rule id | 404 | `detail.code = rule_not_found` |
| 201st rule | 409 | `detail.code = rule_limit_reached` |
| Unknown/malformed alert id | 404 | `detail.code = alert_not_found` |
| Unknown evidence id for the alert | 404 | `detail.code = evidence_not_found` |
| Malformed alerts `cursor` | 400 | `detail.code = invalid_cursor` |
| Evidence hash differs from the snapshot | 502 | `detail.code = evidence_integrity_error` |
| Layer 404 on evidence | 404 | the layer's code |
| Layer 4xx/401 | 502 | `detail.code = layer_rejected` |
| Layer down/5xx/timeout | 502 | `detail.code = layer_unavailable` (also for `POST /api/sync`) |
| Disk write fails | 500 | `detail.code = storage_error` (memory and file unchanged) |

- **Layer down at startup:** the app starts, serves `/api/*`, answers webhooks 503, and retries bootstrap with backoff (1, 2, 4, 8, 16, 30 s, then every 30 s). The webhook secret is available at once if `layer_subscription.json` already exists.
- **App down while the layer emits events:** the layer's retries are in memory and last about 20 s; the periodic and startup backfill recover everything newer than the watermark (up to 1000 events).
- **Webhook and backfill race on the same event:** the second sees `state.seen` and returns `duplicate`; no double alert (plus the `(rule_id, event_id)` check).
- **Webhook out of order:** fine, nothing depends on arrival order; `Alert.id` ordering is arrival order, `event.time` is available to the UI.
- **Rule edited/disabled after alerts exist:** alerts are snapshots and never change (except `status`).
- **Layer wipes its data / new layer instance:** the stored subscription is not in the layer's list -> step 4 of the bootstrap recreates it (only at start and every 10th cycle). The watermark may then be newer than every layer ID: the next backfill finds no event in or after its timestamp bucket and sees nothing. Recovery is deleting `state.json` (documented; out of scope to automate).
- **Corrupt data file at startup:** `StoreError`, process exits non-zero with a clear message (no silent loss of rules).
- **Clock:** all timestamps are server UTC; `ALERTS_PUBLIC_URL` must be reachable from the layer (not from the browser).
- **Honest limits (for the pitch):** `/api` unauthenticated (localhost only); alerts kept in one JSON file capped at 2000 (oldest dropped); processed event IDs persist without a bound in `state.json` (disk use grows with events handled); no replay protection beyond exact `event.id`; no retroactive alerts for new rules after an ID is durably processed; single process, single worker; Slack is best-effort with one retry; a backfill gap above 1000 events is skipped; events backdated behind the watermark timestamp bucket may be missed.

## Tests
`uv run pytest tests/alerts`. About 22 small, fast tests. The layer is faked with `respx` (never imported). Shared in `tests/alerts/conftest.py` (an autouse fixture first `monkeypatch.delenv`s every `ALERTS_*`, `SECLAYER_*` variable and `chdir`s to `tmp_path`):
- `LAYER = "http://layer.test"`, `LAYER_KEY = "layer-key-0123456789"`, `PUBLIC = "http://127.0.0.1:8100"`, `SECRET = "s3cr3t-demo-secret-0123456789"`;
- `settings` = `AlertsSettings(layer_url=LAYER, layer_api_key=LAYER_KEY, public_url=PUBLIC, data_dir=tmp_path, seed_demo_rules=False)`;
- `make_event(**overrides) -> dict` (a raw layer event dict with the §4.2 fields, defaults: `airport_disruption` at EKCH, score 0.87, confidence 0.6; ids `evt_` + ULID built from an explicit increasing `when` using `python-ulid` directly);
- `sign(secret, body) -> str` (own HMAC helper, `"sha256=" + hmac.new(...).hexdigest()`), `hook_body(event) -> bytes` (compact JSON of `{subscription_id, delivery_id, event}`);
- `app` = `create_app(settings, start_sync=False)` with `app.state.layer_sync` primed (`secret=SECRET` through a pre-written `layer_subscription.json`); `client` = `TestClient(app)` as a context manager.

### T13a (11 tests)
`test_alerts_matching.py` (6)
- `test_airfield_and_operator_targets`: airfield rule value `"ekch"` (normalised `EKCH`) matches `subject.airfield="EKCH"`, not `"EKBI"`, not an event with `airfield=None`; operator rule `"  rossiya "` matches `"Rossiya Airlines"` and `"ROSSIYA  AIRLINES"`, not `"Aeroflot"`.
- `test_aircraft_target_icao24_or_normalised_registration`: rule `XX-SYN01` matches subject `registration="XX-SYN01"`, and `registration="xx syn01"`; rule `00FFEE` matches `icao24="00ffee"`; rule `00ffef` matches neither; an event with both fields null never matches.
- `test_area_target_h3_parent_and_bbox`: event at EKCH (res-7 cell `871f05818ffffff`); rule with its res-5 parent matches; a res-5 cell elsewhere does not; res-7 equality matches; bbox containing the point matches, point exactly on the edge matches (inclusive), bbox beside it does not.
- `test_thresholds_types_disabled_and_no_target`: `score == min_score` passes, just below fails; same for confidence; `event_types=[]` matches any type including an unknown `"gnss_interference"`; `event_types=["watchlist_flight"]` rejects an `airport_disruption`; `enabled=False` never matches; `target=None` matches every event of the chosen types; `matching_rules` preserves order and skips disabled.
- `test_rule_validation_errors`: `RuleCreate`/`Target` raise `ValidationError` for airfield `"EK"`, `"EKCHX"`; operator `"ab"`; area H3 res 8; area bbox `"13,55,12,56"` (min > max), `"1,2,3"`, `"200,0,201,1"`; empty name; unknown channel `"sms"`; extra field; `min_score=1.5`. Accepted: `channels=["slack"]` becomes `["feed","slack"]`; duplicate channels/types are collapsed.
- `test_unknown_layer_fields_are_ignored`: a `LayerEvent` parsed from an event dict with extra top-level and nested fields and an unknown `type` string validates without error; `score=1.2` does not.

`test_alerts_signature.py` (1)
- `test_verify_signature_vectors_and_malformed_headers`: `verify_signature("0123456789abcdef", b'{"a":1}', "sha256=1c76fbb930d3aa8b1633728fae212c68ca68a6752bb319b98be6fe17e86cf5b8")` is `True` (the T11 vector); the full 1150-byte body of T11 Data example 6 with secret `s3cr3t-demo-secret-0123456789` and `sha256=304d1206aa6b7ff45d3558b716140eae702f9aaa7da71ccc5a1d36fa3923b15d` is `True` (copy the exact bytes into the test); one flipped body byte, an uppercase-hex header, a header without `sha256=`, `None`, `""`, and a non-ASCII header (`"sha256=é"`) all give `False` without raising; the function source contains `compare_digest` (assert via `inspect.getsource`).

`test_alerts_storage.py` (2)
- `test_stores_roundtrip_and_corrupt_file_fails_fast`: rules/alerts/state persist and reload through new store instances (ordering, `acked_at`, watermark, processed IDs including IDs beyond the former 5000-entry bound; `list(status, rule_id, limit, cursor)` newest first and cursor paging over 5 alerts with `limit=2` yields 2+2+1 and a final `next_cursor is None`; `ack` twice keeps the first `acked_at`); `MAX_ALERTS` is monkeypatched to 3 and oldest alerts are dropped; a file containing `{` or `{"version": 99}` raises `StoreError`.
- `test_atomic_write_failure_leaves_file_and_memory_unchanged`: monkeypatch `os.replace` to raise `OSError`; `RuleStore.create` raises `StoreError`, the on-disk file is byte-identical, `store.list()` is unchanged, no `.tmp` is left behind; `layer_subscription.json` is written with mode `0o600`.

`test_alerts_engine.py` (2)
- `test_handle_event_one_alert_per_matching_rule`: 3 rules (airfield EKCH, no-target `airport_disruption`, aircraft XX-SYN01) and one EKCH event: `processed`, 2 alerts, each with the rule name snapshot and the raw event dict equal to the input (incl. an extra unknown field); a disabled third matching rule produces none; an event matching nothing is `processed` with 0 alerts and is marked seen; a malformed event (`score: 5`) is `invalid` and not marked seen.
- `test_dedupe_on_event_id_and_across_restart`: handling the same event via `webhook` then `backfill` gives `processed` then `duplicate` and exactly one alert; a rule created in between does not retro-alert; after rebuilding all stores/engine from the same directory the event is still `duplicate`; `AlertStore.add` with an existing `(rule_id, event_id)` returns `None`.

### T13b (11 tests)
`test_alerts_hooks.py` (4)
- `test_hook_bad_or_missing_signature_is_401`: no header, wrong secret, signature of a different body: all `401 invalid_signature` with the identical body; no alert stored; `engine.handle_event` is not called (spy); the same payload with a valid signature succeeds.
- `test_hook_valid_signature_creates_alert_and_duplicate_is_noop`: signed body for an EKCH event with the seed-style rule present -> `200 {"status":"processed","alerts":1}`; the identical request again -> `{"status":"duplicate","alerts":0}`; `GET /api/alerts` shows exactly one alert; `last_webhook_at` is set in `/api/status`.
- `test_hook_signature_is_checked_over_raw_bytes`: a body with extra whitespace and reordered keys signed as-is is accepted; the same bytes with the signature computed over the re-serialised (compact, sorted) JSON are rejected 401.
- `test_hook_edge_responses`: secret unknown (no subscription file) -> 503 `subscription_not_ready`; a valid-signature body of `[]` or without `event` -> 400 `invalid_payload`; a valid-signature event with `score: 5` -> `200 {"status":"ignored"}`; a body larger than 2 MiB -> 413.

`test_alerts_layersync.py` (4, `LayerSync` built directly, `respx` router `assert_all_called` where relevant, `sleep` is a recorder)
- `test_bootstrap_creates_subscription_and_persists_secret`: empty `GET /v1/subscriptions`; the `POST` body is `{"url": "http://127.0.0.1:8100/hooks/layer", "filter": {"type": ["airport_disruption","watchlist_flight"], "min_score": 0}, "secret": <43 chars>}` and the request carried `X-API-Key: layer-key-0123456789`; after the call `layer_sync.secret` equals the posted secret and `layer_subscription.json` exists with mode `0600`; a second `LayerSync` on the same dir exposes the secret before any network call.
- `test_bootstrap_reuses_matching_and_replaces_stale_subscriptions`: (a) exact normalized layer base, stored callback, and listed id+URL match -> no POST/DELETE and saved secret remains byte-for-byte unchanged; (b) `ALERTS_PUBLIC_URL` changed -> delete old only when current list confirms stored ID+old URL, then POST new; (c) `ALERTS_LAYER_URL` changed -> never reuse or delete old-layer identity, create on new layer and persist new base; (d) same stored ID listed with a different URL -> do not DELETE it, create new subscription; (e) missing stored ID is not deleted; (f) orphan cleanup touches only entries whose URL exactly equals current callback; (g) v1 record without saved layer base cannot be reused/deleted by ID alone.
- `test_backfill_walks_pages_until_watermark_oldest_first`: watermark `W`; layer serves newest-first pages with same-timestamp IDs both above and below `W`; requests pass `next_cursor` through unchanged and walk the entire watermark timestamp bucket, process unseen events oldest-first, skip exact previously processed IDs, and advance only after complete success; injected same-millisecond lower-suffix event is recovered on the next cycle; a failed write leaves watermark unchanged; 250 newer events with `max_events=100` gives `truncated=True`.
- `test_first_run_initialises_watermark_without_alerts_and_survives_layer_errors`: no state + existing events -> newest head timestamp bucket is durably ignored, watermark = newest id, 0 alerts; with `first_run_backfill_hours=2` the request carries `since=<now-2h>Z` and alerts are created; a 503 from the layer makes `backfill()` raise `LayerUnavailable`, leaves the watermark untouched, sets `last_error`, and `run_forever` (driven for 3 iterations with a recording `sleep` that raises `CancelledError` after N calls) retries the bootstrap with delays `1.0, 2.0, 4.0`.

`test_alerts_api.py` (4)
- `test_rules_crud_and_validation`: create (201, normalised target, id prefix `rul_`), list, get, PUT full replace (id/`created_at` kept, `updated_at` changed), DELETE 204 then GET 404 `rule_not_found`; assert every rules response contains only declared Rule fields and no layer API key, webhook secret, Slack URL, or secret value; bad body -> 422 native shape; 201st rule -> 409 `rule_limit_reached` (`MAX_RULES` monkeypatched to 2).
- `test_alerts_list_filter_ack_and_new_total`: three alerts via the engine (two rules); `?status=new`, `?rule_id=`, `limit=2` + `cursor` paging, `new_total`; `POST .../ack` -> `status ack`, repeated ack identical; `?status=bogus` -> 422; `?cursor=nope` -> 400 `invalid_cursor`; unknown alert -> 404 `alert_not_found`; deleting a rule keeps its alerts readable via `rule_name`.
- `test_evidence_proxy`: respx serves `GET {LAYER}/v1/events/{event_id}/evidence/ev1` with bytes whose sha256 equals the snapshot's; the app returns 200 with the same bytes, `Content-Type`, `X-Sha256`, `X-Content-Type-Options: nosniff`, and the upstream request carried `X-API-Key` while the app response contains no `X-API-Key` and no key text anywhere in headers/body; `ev9` (not in the snapshot) -> 404 and NO upstream call; sha mismatch -> 502 `evidence_integrity_error` without the bytes; layer 404 with code `evidence_file_missing` -> 404 same code; layer 503 and a connection error -> 502 `layer_unavailable`; layer 401 -> 502 `layer_rejected`.
- `test_status_seed_and_sync_endpoints`: with `seed_demo_rules=True` on a fresh dir the three seed rules exist (names and targets exactly as in Behaviour 11), a second `create_app` on the same dir does not re-seed, and after deleting one rule a restart does not bring it back; `GET /api/status` has the documented keys, never a secret; `POST /api/sync` runs a backfill (respx) and returns the counts, and answers 502 `layer_unavailable` when the layer is down.

`test_alerts_stream.py` (2)
- `test_sse_frames_replay_live_and_keepalive`: `sse_frames` driven directly as an async generator (not through ASGITransport, which buffers): first frame `retry: 3000`; Last-Event-ID replay includes its full timestamp bucket; an alert with a lower suffix created between disconnect and reconnect is replayed, and client exact-ID dedupe removes alerts it already saw; inject an alert during replay whose ID sorts below the greatest replayed ID and verify it is emitted live (server dedupes only exact IDs emitted in replay); an identical queued replay ID is not emitted twice; overflow triggers REST reconciliation; silence yields keepalive, closing unsubscribes, and a slow consumer's full queue drops the oldest item.
- `test_slack_notifier_line_and_failure_isolation`: a rule with `channels=["feed","slack"]` and a respx-mocked Slack URL: handling an event POSTs exactly `{"text": "[EKCH airport disruptions] 14 aircraft holding at EKCH, 11.7x the 90-day norm (score 0.87, confidence 0.60)"}`; a summary with `<&>` and a newline is escaped/flattened; Slack returning 500 twice (one retry) logs a WARNING and the alert is still stored and returned; a rule without `"slack"` triggers no POST; with no URL configured nothing is posted and `/api/status` shows `slack_configured: false`.

`test_alerts_isolation.py` (1)
- `test_alertsapp_never_imports_seclayer`: `ast`-parse every `*.py` under `src/alertsapp/` and assert there is no `Import`/`ImportFrom` whose module is `seclayer` or starts with `seclayer.`, and no string constant equal to such a module passed to `importlib.import_module`/`__import__`; then run `subprocess.run([sys.executable, "-I", "-c", "import sys, alertsapp.app, alertsapp.__main__; bad = [m for m in sys.modules if m == 'seclayer' or m.startswith('seclayer.')]; assert not bad, bad"], check=True)`.

## Out of scope
- UI (T14): rule forms, alert feed, track map; the optional static mount is the only hook.
- Authentication/authorisation of `/api` and multi-user rule ownership; per-user channels.
- Email, SMS or any channel other than the feed and the Slack incoming webhook.
- Retroactive alerts for new rules, alert re-open/delete, alert grouping/throttling/snooze, rate limits.
- Rules on baseline values (e.g. "ratio > 5") beyond `min_score`/`min_confidence`; rules on `callsign`, `type_code`, or `related` events; polygon (GeoJSON) areas.
- A database, queue, or multiple workers; persistence of pending Slack sends across restarts.
- Any change to the layer, its Contract, or `pyproject.toml`/`uv.lock` by the implementer.

## Review
CHANGES
1. **MEDIUM — SSE replay/live dedupe can drop a new alert.** `sse_frames` subscribes before replay, then skips queued alerts whose id is `<=` the highest replayed id. Alert ids are ULIDs with random bits within a timestamp, not a monotonic sequence; an alert created during replay can sort below the last replayed id and be skipped despite not being in the replay snapshot. Track the IDs actually replayed (or otherwise dedupe exact IDs), rather than treating every lower id as already delivered.
2. **LOW — 5000-ID seen bound conflicts with unconditional no-retro-alert claim.** After FIFO eviction, a delayed duplicate webhook for an old event can be processed against rules created since its first handling. Clarify this bounded-cache edge in the stated limits and phrase “rules created after an event was seen do not retro-alert” as applying while the event remains in the dedupe window; alternatively preserve a durable dedupe guarantee.

Second review: T13a APPROVE; T13b CHANGES
1. **T13b blocker — subscription cleanup can delete a subscription not owned by this app after reconfiguration.** Step 4 unconditionally calls `delete_subscription(stored.id)` before checking that the ID is present in the current layer's subscription list with the expected callback URL. If `ALERTS_LAYER_URL` now points at another layer, or the old ID is reused there, that ID can belong to a different callback; this contradicts “Never touch subscriptions whose URL differs.” Only delete the stored ID when the current layer's listed record has both that ID and the expected callback URL. `ALERTS_LAYER_URL` is not persisted, so do not infer ownership from the old local file alone.

Final T13b review: APPROVE
- Non-blocking integration note: `create_app` permits an injected `LayerClient`, while the persisted ownership identity is derived from `settings.layer_url`. Keep those origins aligned in tests and callers, or validate the injected client's normalized base URL against settings; otherwise a deliberately mismatched injected client would record the wrong layer identity. Production construction from settings is consistent.

## Deviations
- The tests share `tests/alerts/alerts_fixtures.py` to avoid import collisions with other pytest `conftest.py` files.
