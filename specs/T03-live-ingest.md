# T03 Live ADS-B ingest from public APIs
Status: done
Brief: Poll public ADS-B APIs (adsb.fi primary, adsb.lol fallback) around monitored airfields and write normalized state vectors to hourly Parquet partitions; feeds the live demo (T07). No own receiver.

Facts marked **[verified]** were checked with real HTTP requests on 27 Nov 2026 (23:05 to 23:13 UTC) with a generic User-Agent. **[docs]** means vendor documentation I read but did not exercise. **[unverified]** means memory or assumption. Revision 1 follows the reviewer's CHANGES and the orchestrator's decisions (provider order, one generic provider class, airfields from T01, scope cut to about 2 h).

## Goal
A long-running poller (`python -m seclayer.ingest.live --airfield LKPR --radius-nm 40`) that every `interval_s` (default 15) asks a public ADS-B aggregator for all aircraft within a radius of each monitored airfield, normalizes them to the shared state-vector schema (the same one T02 writes), drops duplicates, and writes them to hourly-partitioned Parquet after every cycle. It switches provider on error or rate limit and exposes `last_ingest_at` for `/v1/health`. T07 reads the files with `scan_states()`.

### API facts that shape the design
1. **adsb.fi** (primary).
   - `GET https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{dist_nm}` returned `200`, no key, no `x-ratelimit-*` headers **[verified, twice]**. Top-level keys: `msg, now, total, ctime, ptime, ac` **[verified]**. The list key is **`ac`** (not `aircraft`), `now` is ms since epoch. 40 NM around LKPR returned 9 to 14 aircraft, about 5 KB. (The old `v2/lat/...` path uses `aircraft` and `now` in float seconds **[verified]**; it is deprecated, so do not use it.)
   - Limit: 1 request per second per IP; 400/401/403/404/429 responses count against it and repeated invalid requests bring a temporary IP restriction **[docs, adsbfi/opendata README]**.
   - Terms: personal, non-commercial use; cite adsb.fi and link its home page **[docs]**.
2. **adsb.lol** (fallback; licence ODbL 1.0 **[verified]** from the OpenAPI `info.license`).
   - `GET https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}`, list key `ac`, `now` ms **[verified]**. Radius above 250 NM returns `403 radius exceeds 250 NM` and still counts against the quota **[verified]**. No User-Agent is needed. The main host `adsb.lol` blocks automated clients; use `api.adsb.lol` only **[verified]**.
   - **Unkeyed quota: 500 requests/day per IP [verified]** via headers `x-ratelimit-limit: 500, 500;w=86400`, `x-ratelimit-remaining: 491`, `x-ratelimit-reset: 3272` (seconds until the window resets). The window is a fixed 24 h bucket, not midnight-aligned **[docs]**. Over quota gives `429` with `Retry-After` **[docs, not triggered on purpose]**. A venue NAT may share the quota with other teams.
   - Optional key in header `x-api-key` **[docs]**. Tiers **[docs]**: adhoc (free, form at `https://www.adsb.lol/request`, email verified within 24 h, ODbL-compliance explanation required) 1,000/day; feeder 7,200/day; sponsor EUR 20 and up, 3,600/day and up.
3. **airplanes.live** (not in the default list). Every request I sent to `https://api.airplanes.live/v2/...` returned `403 {"error": "Please contact us at contact@airplanes.live. Your email MUST include any links, a description of the project, ..."}` **[verified]**; it may be an IP-level block on my network. Path and format are **[unverified]** (assumed readsb-style, same as the others). It exists only as a preset in the generic provider; no tests.
4. **Position freshness.** Each aircraft has `seen_pos` (seconds since the last position, observed 0.05 to 60 s) and `seen` (seconds since any message) **[verified]**. State time is `t = now - seen_pos`. A point query returns only the latest state per aircraft, so a poll every 15 s gives a track sampled at about 15 s. Honest limit: much coarser than T02's historical data; detectors must be sampling-rate agnostic (accepted by the orchestrator).
5. **Honest limit of the fallback budget.** With N points and a healthy adsb.fi, adsb.lol receives zero requests. If adsb.fi is down, adsb.lol is hit N times per cycle. For 6 points at 15 s that is 24 requests/min, so the unkeyed 500/day lasts about 20 minutes (then it is cooled down until reset, and the cycle yields nothing until adsb.fi returns). This is accepted. The poller logs it (Behaviour §3 step 6). An adhoc key (open question 1) only enlarges this last-resort budget.

## Files
- create: `src/seclayer/ingest/__init__.py` (T03 owns it; T02 must not create it, only import `seclayer.ingest.schema`)
- create: `src/seclayer/ingest/schema.py` (shared state-vector schema; T02 imports it)
- create: `src/seclayer/ingest/settings.py` (`IngestSettings`)
- create: `src/seclayer/ingest/providers.py` (`Point`, `ReadsbProvider`, presets, errors, `build_providers`)
- create: `src/seclayer/ingest/normalize.py`
- create: `src/seclayer/ingest/writer.py` (`states_dir`, `write_states_atomic`, `scan_states`)
- create: `src/seclayer/ingest/status.py` (pydantic status models, `write_status`, `read_status`, `read_last_ingest_at`)
- create: `src/seclayer/ingest/poller.py` (`Deduper`, `Clock`, `LivePoller`)
- create: `src/seclayer/ingest/live.py` (CLI, airfield to `Point` resolution)
- create: `tests/ingest/test_normalize.py`, `test_dedupe.py`, `test_providers.py`, `test_writer.py`, `test_poller.py`, `test_cli.py`
- create: `tests/fixtures/live/adsbfi_v3_point_lkpr.json`: the real capture below (envelope plus the 9 records trimmed to the listed keys). No other fixture files.
- modify: `pyproject.toml`: add `httpx>=0.27` to `[project].dependencies` (T01 has it only in the dev group, and the poller needs it at runtime); `uv.lock`: regenerate with `uv sync`; `.env.example`: append `SECLAYER_INGEST_ADSBLOL_API_KEY=` (optional) and `SECLAYER_INGEST_PROVIDERS=adsb.fi,adsb.lol`.
- no other T01 file is modified. Tests run with `uv run pytest`.

**Dependencies on T01 (as it stands, plus orchestrator decisions).** From `seclayer.config`: `get_settings().data_dir` (resolved), `get_settings().log_level`. From `seclayer.models`: `utcnow`, `UtcDatetime`, and the frozen `_Base` model config (if `_Base` is not importable, copy its `ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)`). From `seclayer.airfields` (T01, per orchestrator decision): `Airfield(icao, name, lat, lon, elev_ft, h3)` and `MONITORED: dict[str, Airfield]`. **Note: `specs/T01-skeleton.md` as read on 28 Nov does not list `airfields.py`; T01 must add it before T03 can be implemented.**

## Interfaces

### `schema.py`
```python
import polars as pl

STATE_SCHEMA: dict[str, pl.DataType]  # ordered; the on-disk Parquet schema (T01's EVENT_SCHEMA uses Datetime("us"); state rows use "ms", deliberately)
# icao24         pl.String   lowercase 6-hex, never null
# t              pl.Datetime("ms", "UTC")  position time, never null
# lat, lon       pl.Float64  never null
# alt_baro_ft    pl.Int32    null when on_ground or unknown
# alt_geom_ft    pl.Int32    null when on_ground or unknown
# gs_kt          pl.Float32
# track_deg      pl.Float32  [0, 360)
# baro_rate_fpm  pl.Int32
# callsign       pl.String   trimmed, null if empty
# registration   pl.String
# type_code      pl.String   ICAO type designator, e.g. "A21N"
# squawk         pl.String   4 octal digits
# on_ground      pl.Boolean  never null
# nic            pl.Int8     0..11 (0 = unknown)
# nacp           pl.Int8     0..11
# source         pl.String   "adsb.fi" | "adsb.lol" | "airplanes.live" | (T02: its own value)
# pos_type       pl.String   raw API `type` lowercased: adsb_icao, adsb_icao_nt, mlat, tisb_*, mode_s ... (T02 may leave null)

STATE_COLUMNS: list[str]
REQUIRED_COLUMNS: frozenset[str]   # {"icao24", "t", "lat", "lon", "on_ground", "source"}

def empty_states() -> pl.DataFrame: ...
def conform(df: pl.DataFrame) -> pl.DataFrame:
    """Cast to STATE_SCHEMA, add missing nullable columns as null, order columns.
    Raises SchemaError if a REQUIRED column is missing or contains nulls."""
class SchemaError(ValueError): ...
```
`pos_type` is the one column beyond the brief's list (MLAT and TIS-B rows are less trustworthy and have `nic = 0`).

### `settings.py`
```python
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class IngestSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_INGEST_", env_file=".env", env_file_encoding="utf-8",
        extra="ignore", env_ignore_empty=True)       # same options as seclayer.config.Settings

    providers: str = "adsb.fi,adsb.lol"   # CSV, preference order; parsed in build_providers (a str, because pydantic-settings would JSON-decode a list)
    interval_s: float = 15.0              # target cycle time (all points once); flush happens every cycle
    request_timeout_s: float = 10.0
    user_agent: str = "seclayer-ingest/0.1"   # generic, no personal data
    adsblol_api_key: SecretStr | None = None  # header x-api-key, only sent to adsb.lol
    quota_reserve: int = 20               # a provider reporting remaining <= reserve is cooled down until reset
    dedupe_min_dt_ms: int = 1000
    max_seen_pos_s: float = 60.0          # drop positions older than this
    backoff_max_s: float = 120.0          # cap for Unavailable backoff
```
Hard-coded constants in `poller.py`: `FORBIDDEN_COOLDOWN_S = 900`, `MAX_COOLDOWN_S = 21_600` (cap on any Retry-After or reset), `DEFAULT_RETRY_AFTER_S = 60`.

### `providers.py`
```python
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
import httpx

@dataclass(frozen=True)
class Point:
    name: str          # airfield ICAO or user label
    lat: float
    lon: float
    radius_nm: float   # 1 <= r <= 250, else ValueError in __post_init__ (adsb.lol counts a bad radius against its quota)

@dataclass(frozen=True)
class QuotaInfo:
    limit: int | None
    remaining: int | None
    reset_s: float | None            # seconds until the window resets

@dataclass(frozen=True)
class FetchResult:
    provider: str
    point: Point
    now_ms: int                      # server snapshot time, always ms since epoch
    aircraft: list[dict[str, Any]]   # raw readsb-style records, unmodified
    quota: QuotaInfo | None
    http_status: int
    elapsed_s: float
    retrieved_at: datetime           # UTC, client clock

class ProviderError(Exception):
    provider: str
class RateLimited(ProviderError):    # HTTP 429
    retry_after_s: float
class Forbidden(ProviderError): ...  # HTTP 401/403 (blocked, bad key, "contact us")
class BadRequest(ProviderError): ... # other 4xx: our request is wrong
class Unavailable(ProviderError): ...# 5xx, timeout, transport error, invalid JSON, no list key

@dataclass(frozen=True)
class ReadsbProvider:
    """One class for every readsb-style API (adsb.fi, adsb.lol, airplanes.live)."""
    name: str                        # the `source` value and the provenance source name
    url_template: str                # placeholders {lat} {lon} {radius}; lat/lon formatted .4f, radius int(round())
    license: str                     # copied to provenance.sources[].license (keep short)
    min_gap_s: float = 1.0           # minimum seconds between requests to this provider (WAIT, never skip)
    headers: dict[str, str] = field(default_factory=dict)   # e.g. {"x-api-key": "..."}
    list_keys: tuple[str, ...] = ("ac", "aircraft")         # first key whose value is a list wins
    def fetch_point(self, point: Point, client: httpx.Client) -> FetchResult: ...

PROVIDER_PRESETS: dict[str, ReadsbProvider] = {
    "adsb.fi": ReadsbProvider("adsb.fi",
        "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{radius}",
        "adsb.fi open data (non-commercial, attribution)", min_gap_s=1.1),
    "adsb.lol": ReadsbProvider("adsb.lol",
        "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}", "ODbL-1.0", min_gap_s=1.0),
    # Unverified: returned 403 "contact us" on 27 Nov. Not in the default list; if enabled it uses the same class.
    "airplanes.live": ReadsbProvider("airplanes.live",
        "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius}", "unverified", min_gap_s=1.1),
}

def build_providers(settings: "IngestSettings") -> list[ReadsbProvider]:
    """Split settings.providers on commas (strip, drop empties), look each up in PROVIDER_PRESETS
    (unknown name -> ValueError listing valid names; duplicates dropped; empty list -> ValueError).
    Adds header x-api-key to adsb.lol if adsblol_api_key is set (dataclasses.replace)."""

def make_client(settings: "IngestSettings") -> httpx.Client:
    """httpx.Client(timeout=..., headers={'User-Agent': user_agent, 'Accept': 'application/json'}, follow_redirects=False)"""

def parse_quota(headers: httpx.Headers) -> QuotaInfo | None:
    """x-ratelimit-limit may look like '500, 500;w=86400' (take the first integer). None if no x-ratelimit-* header."""
```
Status mapping in `fetch_point`: `200` + valid JSON object + a list under one of `list_keys` gives `FetchResult` (`now_ms = parse_now_ms(body["now"])`, in `normalize.py`; if `now` is missing, use the client clock). `429` gives `RateLimited(retry_after_s)`, taken from `Retry-After` when it is an integer, else `quota.reset_s`, else 60. `401`/`403` give `Forbidden` (message includes the first 200 chars of the body). Other `4xx` give `BadRequest`. `5xx`, `httpx.TimeoutException`, `httpx.TransportError`, invalid JSON, or no list key give `Unavailable`.

### `normalize.py`
```python
from typing import Any, Mapping, Sequence
import polars as pl

def parse_now_ms(now: float | int) -> int:
    """now < 1e11 means seconds (the deprecated v2 shape), else ms. Returns int ms."""

def normalize_aircraft(
    aircraft: Sequence[Mapping[str, Any]],
    *,
    now_ms: int,
    source: str,
    max_seen_pos_s: float | None = 60.0,
) -> pl.DataFrame:
    """Pure. Returns a DataFrame with schema == STATE_SCHEMA (possibly empty). Logs one DEBUG line with the
    counts of dropped records. Never raises on a malformed record; raises TypeError if `aircraft` is not a list."""
```

### `writer.py`
```python
from datetime import datetime
from pathlib import Path
import polars as pl

def states_dir(data_dir: Path) -> Path: ...      # data_dir / "states"  (beside T01's events_dir)

def write_states_atomic(df: pl.DataFrame, data_dir: Path, *, flush_at: datetime | None = None) -> list[Path]:
    """Split df by floor(t, 1h); per hour write <states_dir>/dt=YYYY-MM-DD/hour=HH/part-live-<flush_ms>-<uuid8>.parquet.
    Empty df writes nothing and returns []. Returns the final paths."""

def scan_states(data_dir: Path, start: datetime, end: datetime) -> pl.LazyFrame:
    """Rows with start <= t < end, STATE_SCHEMA columns, unique on (icao24, t) (first wins), sorted by (icao24, t).
    Lists only '*.parquet' in the hour directories the range touches (never '.tmp'); no files -> empty LazyFrame
    with STATE_SCHEMA. The read API for T07 (and T04). A 2 h window globs about 480 files per call (one per
    cycle per hour at 15 s), which is acceptable; there is no compaction in T03."""
```
Directory convention follows T01 (`dt=YYYY-MM-DD`) plus an `hour=HH` level. The directory names are for humans and globbing; `scan_states` lists hour directories explicitly and never uses Hive partition columns.

### `status.py`
```python
from typing import Literal
from pathlib import Path
from seclayer.models import UtcDatetime, _Base

class ProviderStatus(_Base):
    name: str
    state: Literal["ok", "cooldown"]
    quota_remaining: int | None = None

class IngestStatus(_Base):
    updated_at: UtcDatetime
    last_ingest_at: UtcDatetime | None   # wall clock of the last successful, parsed API response (even with 0 new rows)
    last_provider: str | None
    polls_ok: int
    polls_failed: int                    # per point: polls where every provider failed or was cooling down
    providers: list[ProviderStatus]

def status_path(data_dir: Path) -> Path: ...                       # data_dir / "status" / "live_ingest.json"
def write_status(data_dir: Path, status: IngestStatus) -> None: ...  # atomic: tmp + os.replace; status.model_dump_json()
def read_status(data_dir: Path) -> IngestStatus | None: ...        # None if missing or invalid
def read_last_ingest_at(data_dir: Path) -> datetime | None: ...    # what T11 puts in /v1/health
```
T11 decides staleness (suggested warning when older than 3x `interval_s`).

### `poller.py`
```python
import logging, random, threading
from dataclasses import dataclass
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol
import httpx
import polars as pl

class Clock(Protocol):
    def now(self) -> datetime: ...          # wall clock UTC
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
class SystemClock: ...                      # now() returns seclayer.models.utcnow(); sleep may use an Event

class Deduper:
    def __init__(self, min_dt_ms: int = 1000, evict_after_s: int = 3600) -> None: ...
    def filter(self, df: pl.DataFrame) -> pl.DataFrame:
        """Rows that are new. Does not mutate the input. Also purges entries older than evict_after_s."""
    def __len__(self) -> int: ...

@dataclass
class PointReport:
    point: str
    provider: str | None                    # None if every provider failed or was cooling down
    rows_in: int                            # after normalize
    rows_new: int                           # after dedupe

class LivePoller:
    def __init__(
        self,
        points: Sequence[Point],
        providers: Sequence[ReadsbProvider],
        settings: IngestSettings,
        data_dir: Path,
        *,
        client: httpx.Client | None = None,
        clock: Clock | None = None,
        rng: random.Random | None = None,       # backoff jitter, seedable
    ) -> None: ...
    def poll_once(self) -> list[PointReport]: ...   # one cycle over all points; appends new rows to an in-memory buffer
    def flush(self) -> list[Path]: ...              # write buffer via write_states_atomic, clear it, write status
    def run(self, *, max_polls: int | None = None, stop: threading.Event | None = None) -> None: ...
    def close(self) -> None: ...                    # final flush + status
    def status(self) -> IngestStatus: ...
```

### `live.py` (CLI)
```
python -m seclayer.ingest.live [--airfield ICAO]... [--point NAME:LAT:LON]... [--radius-nm 40] [--interval-s 15] [--once]
```
`def main(argv: Sequence[str] | None = None) -> int`. At least one `--airfield` or `--point` is required. `--airfield` resolves via `seclayer.airfields.MONITORED[icao]` to `Point(icao, a.lat, a.lon, radius_nm)`. `--point TEST:50.1:14.2` builds a custom `Point`. `--interval-s` overrides settings; `--once` runs one cycle, flushes, exits. Providers come from `IngestSettings`; the data dir is `get_settings().data_dir`; the log level is `get_settings().log_level`. Exit codes: 0 clean stop (SIGINT, SIGTERM or `--once`, after the final flush); 2 bad arguments, unknown airfield, or invalid provider list. The process never exits because providers fail.

## Behaviour

### 1. Startup
1. Parse args, build `IngestSettings()`, apply `--interval-s`, configure logging from `get_settings().log_level`. Resolve the points (de-duplicate by name). Build providers with `build_providers`; log the enabled ones and whether an adsb.lol key is set.
2. `make_client`, `Deduper(settings.dedupe_min_dt_ms)`, SIGINT/SIGTERM handlers that set a `threading.Event`. Write an initial status.
3. No reading of existing files at startup. After a restart the first poll repeats the last `(icao24, t)`, which `scan_states` removes.

### 2. Cycle (`poll_once`) and run loop
For each point in order:
1. `result = self._fetch_with_fallback(point)`. On `None`: `polls_failed += 1`, `PointReport(provider=None, 0, 0)`, continue.
2. `df = normalize_aircraft(result.aircraft, now_ms=result.now_ms, source=result.provider, max_seen_pos_s=settings.max_seen_pos_s)`.
3. `new = deduper.filter(df)`; append to the buffer if not empty. `polls_ok += 1`, `last_ingest_at = clock.now()`, `last_provider = result.provider`.

`run`:
```
while not stop.is_set() and (max_polls is None or n < max_polls):
    t0 = clock.monotonic(); poll_once(); flush(); n += 1        # flush after EVERY cycle
    clock.sleep(max(0, interval_s - (clock.monotonic() - t0)))   # interruptible by stop
close()
```
Flushing every cycle keeps data latency at one cycle for T07 (about 240 small files per hour; no compaction).

### 3. Provider selection, fallback, backoff (`_fetch_with_fallback`)
Per-provider state: `cooldown_until` (monotonic), `consecutive_failures`, `next_free` (monotonic), `quota_remaining`.
1. Try providers in configured order on every call (no sticky failover: adsb.fi is used again as soon as its cooldown ends).
2. **Skip** a provider only if `monotonic() < cooldown_until`. `min_gap_s` is never a reason to skip.
3. **Wait** for `min_gap_s`: before each request, `if next_free > monotonic(): clock.sleep(next_free - monotonic())`; after the request, `next_free = monotonic() + min_gap_s`. So with two points and a healthy adsb.fi, the second point waits about 1.1 s and adsb.lol receives no request. If `len(points) * min_gap_s > interval_s`, log one WARNING at startup; the cycle then runs back to back (the sleep remainder is simply 0).
4. Outcomes of `fetch_point`:
   - success: `consecutive_failures = 0`; store `quota_remaining`. If `quota` has `remaining <= quota_reserve` (and `reset_s` known): `cooldown_until = now + min(reset_s, MAX_COOLDOWN_S)`. Otherwise no pacing.
   - `RateLimited`: `cooldown_until = now + min(max(retry_after_s, 5), MAX_COOLDOWN_S)` (default 60 s when the header is absent); WARNING once per cooldown; try the next provider immediately.
   - `Forbidden`: `cooldown_until = now + FORBIDDEN_COOLDOWN_S` (900); ERROR once with the body excerpt; next provider.
   - `BadRequest`: ERROR; no cooldown; next provider for this call only.
   - `Unavailable`: `consecutive_failures += 1`; `cooldown_until = now + min(backoff_max_s, 2**consecutive_failures) * jitter` with jitter uniform 0.8..1.2 from `rng`; next provider.
5. If every provider was skipped or failed, return `None`; the loop just waits for the next cycle (a total outage costs no extra requests).
6. Logging: INFO once per provider switch ("fallback: adsb.fi RateLimited, serving from adsb.lol"). While a provider other than the first serves, log at most once per minute, at WARNING for adsb.lol: "adsb.lol serving N points: about X requests/min, quota remaining R" (`X = N * 60 / interval_s`), so the operator sees the budget burning (honest limit 5).

### 4. Normalization rules
Per record; a record that violates a drop rule is skipped and counted only in the DEBUG log line.

| Column | Source field | Rule |
|---|---|---|
| `icao24` | `hex` | strip, lowercase; must match `^[0-9a-f]{6}$` else drop (so `~`-prefixed non-ICAO TIS-B addresses are dropped [docs: readsb convention, not observed]) |
| `t` | response `now`, record `seen_pos` | `t_ms = now_ms - round(seen_pos * 1000)`. If `seen_pos` is missing, use `seen` (lossy: time since any message, so `t` may be too recent). If both are missing, drop the row. The same stale rule applies to whichever value is used: drop if it exceeds `max_seen_pos_s`. Stored as UTC datetime, ms precision |
| `lat`, `lon` | `lat`, `lon` | required numeric, `|lat| <= 90`, `|lon| <= 180`, else drop. readsb `lastPosition` objects are ignored |
| `alt_baro_ft` | `alt_baro` | int feet; the string `"ground"` gives null; any other non-number gives null; range `-2000..60000` else null |
| `alt_geom_ft` | `alt_geom` | int feet; null when `on_ground` (verified: a B738 on the ground reports `alt_geom 1375`); range `-2000..65000` else null |
| `gs_kt` | `gs` | float, range `0..1500` else null |
| `track_deg` | `track` | `round(track, 2) % 360` (so a value like 359.9999999 becomes 0.0, never 360.0 after the Float32 cast); non-finite gives null |
| `baro_rate_fpm` | `baro_rate` | int, range `-20000..20000` else null (an MLAT ground vehicle in the first capture reported 43735) |
| `callsign` | `flight` | strip; empty gives null; all zeros (`"00000000"`, seen on an MLAT row) gives null |
| `registration` | `r` | strip, upper; empty gives null; the pseudo values `TWR` and `GND` give null (verified: ground vehicles carry `r:"TWR"` or `r:"GND"`) |
| `type_code` | `t` (type designator) | strip, upper; null if it is `TWR` or `GND`, or does not match `^[A-Z0-9]{2,4}$` |
| `squawk` | `squawk` | exactly 4 digits `0-7`, else null |
| `on_ground` | `alt_baro` | `True` iff `alt_baro == "ground"`, else `False` (never null) |
| `nic` | `nic` | int 0..11 else null |
| `nacp` | `nac_p` | int 0..11 else null (absent on MLAT rows) |
| `source` | provider name | constant per fetch |
| `pos_type` | `type` | lowercased string as is |

A field with the wrong Python type counts as missing (for example `gs:"fast"` gives null). Not stored: `category`, `rssi`, `dst`, `dir`, `messages`, speeds other than `gs`, headings, `nav_*`, `desc`, `emergency`, `alert`, `spi`.

### 5. Dedupe (`Deduper.filter`)
The key is `(icao24, t)` at `min_dt_ms` resolution. A repeated, stale position gives an identical `t`; different aggregators timestamp the same message within milliseconds.
1. Sort rows by `(icao24, t)`. Implementation: a plain Python loop over the sorted rows with `last_t: dict[str, int]` (ms). It is a sequential scan on purpose.
2. Keep a row only if `t_ms >= last_t.get(icao24, -inf) + min_dt_ms`; on keep, set `last_t[icao24] = t_ms`. Identical `t` is dropped; an older `t` is dropped; a row within `min_dt_ms` of the last kept one is dropped.
3. A point query returns one state per aircraft, so within-batch duplicates only arise from overlapping points (for example EBBR and EBLG at 40 NM) and from a provider switch.
4. At the start of each call, purge entries with `last_t` older than `evict_after_s` relative to the batch's newest `t`.
5. Cross-provider duplicates more than `min_dt_ms` apart can survive; `scan_states` removes exact `(icao24, t)` duplicates and detectors tolerate the rest.

### 6. Atomic write
1. `flush()` concatenates the buffer and calls `write_states_atomic`. Rows go to the hour of `t`, not of the flush time (a row at 22:59:58 flushed at 23:00:05 lands in `hour=22`).
2. For each hour group:
   ```
   tmp = final.with_name("." + final.name + ".tmp")
   try:
       with open(tmp, "wb") as f:
           df.write_parquet(f, compression="zstd")
           f.flush(); os.fsync(f.fileno())
       os.replace(tmp, final)
   finally:
       tmp.unlink(missing_ok=True)       # no-op after a successful replace
   ```
   A directory fsync is optional.
3. If the write raises, keep the buffer, log ERROR, retry on the next cycle; cap the buffer at 500,000 rows, then drop the oldest with an ERROR log.
4. `close()` and a shutdown signal: finish the current cycle, flush, write the final status. Status is written (atomically) after every flush.

## Data examples
**Request:** `GET https://opendata.adsb.fi/api/v3/lat/50.1008/lon/14.2600/dist/40` (verified capture, 27 Nov 23:13 UTC, 9 records; 3 shown, keys trimmed). The fixture file holds the envelope and all 9 records.
```json
{"msg":"No error","now":1795821216001,"total":9,"ctime":1795821216001,"ptime":0,"ac":[
 {"hex":"472fd0","type":"adsb_icao","flight":"JSD815  ","r":"HA-SCU","t":"C650","alt_baro":12825,"alt_geom":12800,
  "gs":314.0,"track":213.44,"baro_rate":1536,"squawk":"1466","lat":49.895508,"lon":13.894742,"nic":5,"nac_p":5,
  "seen_pos":0.052,"seen":0.1},
 {"hex":"49d328","type":"adsb_icao","flight":"ISR769  ","r":"OK-TSU","t":"B738","alt_baro":"ground","alt_geom":1375,
  "gs":49.5,"track":306.87,"baro_rate":-192,"squawk":"1000","lat":50.100135,"lon":14.261701,"nic":8,"nac_p":9,
  "seen_pos":18.235,"seen":18.2},
 {"hex":"49f01f","type":"adsb_icao_nt","r":"GND","t":"GND","alt_baro":"ground","gs":16.5,"track":140.62,
  "lat":50.109478,"lon":14.266885,"nic":10,"nac_p":10,"seen_pos":26.122,"seen":26.1}]}
```
**Normalized rows** (`source="adsb.fi"`):

| icao24 | t (UTC) | lat | lon | alt_baro_ft | alt_geom_ft | gs_kt | track_deg | baro_rate_fpm | callsign | registration | type_code | squawk | on_ground | nic | nacp | pos_type |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 472fd0 | 2026-11-27T23:13:35.949Z | 49.895508 | 13.894742 | 12825 | 12800 | 314.0 | 213.44 | 1536 | JSD815 | HA-SCU | C650 | 1466 | false | 5 | 5 | adsb_icao |
| 49d328 | 2026-11-27T23:13:17.766Z | 50.100135 | 14.261701 | null | null (1375 discarded, on ground) | 49.5 | 306.87 | -192 | ISR769 | OK-TSU | B738 | 1000 | true | 8 | 9 | adsb_icao |
| 49f01f | 2026-11-27T23:13:09.879Z | 50.109478 | 14.266885 | null | null | 16.5 | 140.62 | null | null | null (GND) | null (GND) | null | true | 10 | 10 | adsb_icao_nt |

`t` for 472fd0 is `1795821216001 - 52 = 1795821215949`. All three rows go to `states/dt=2026-11-27/hour=23/part-live-<flush_ms>-<uuid8>.parquet`. A second poll 15 s later with a newer `seen_pos`-based `t` more than 1000 ms after the last kept `t` is new; the identical record with a larger `seen_pos` has the same `t` and is dropped.

**Status file** `data/status/live_ingest.json` after that cycle (abbreviated; `quota_remaining` is only set for providers that send quota headers):
```json
{"updated_at":"2026-11-27T23:13:36.700Z","last_ingest_at":"2026-11-27T23:13:36.600Z","last_provider":"adsb.fi",
 "polls_ok":1,"polls_failed":0,"providers":[{"name":"adsb.fi","state":"ok","quota_remaining":null},
 {"name":"adsb.lol","state":"ok","quota_remaining":491}]}
```
(example only; `adsb.lol` would carry `quota_remaining` only after it served a request)

**Fallback sequence:** adsb.fi answers `429` with `Retry-After: 30`, so adsb.fi is in cooldown for 30 s and the same call goes to adsb.lol: `GET https://api.adsb.lol/v2/point/50.1008/14.2600/40` returns `{"now":...,"total":18,"ac":[...]}` with `x-ratelimit-remaining: 491`; rows get `source="adsb.lol"`, `last_provider` is `"adsb.lol"`, and a WARNING reports the burn rate. After 30 s the next cycle tries adsb.fi again.

## Errors and edge cases
- All providers down or cooling: each point yields `None`, `polls_failed` grows, `last_ingest_at` stops advancing, nothing is written, automatic recovery.
- Invalid JSON, truncated body, or a body without `ac`/`aircraft`: `Unavailable`, backoff, fallback.
- `200` with an empty list is a valid success (quiet airfield at night).
- `t` derives from the server `now`, so local clock skew does not shift data; the status times use the local clock.
- Hour rollover: handled by grouping on `t`.
- Restart: short gap, residual duplicate rows removed on read.
- Disk full or permission error on write: buffer retained, ERROR logged.
- Two ingest processes on one data dir are allowed (unique file names); duplicates are removed only on read.
- Radius outside 1..250: `ValueError` at startup (exit 2); adsb.lol would count it against the quota, so it is never sent.
- A key present but invalid: expected `401`/`403`, handled as `Forbidden` (15 min cooldown) **[unverified; no key was available]**.
- Ground vehicles and `adsb_icao_nt` rows are kept (`on_ground=true`); detectors that count airborne aircraft filter on `on_ground`.

## Tests
Run with `uv run pytest tests/ingest`. All HTTP goes through `httpx.MockTransport`, time through a fake `Clock` whose `sleep` advances time, files through `tmp_path`. No network. The single fixture is `tests/fixtures/live/adsbfi_v3_point_lkpr.json` (the real capture, 9 records including airborne, `"ground"`, `TWR`, `GND`, no-callsign and `adsb_icao_nt` rows). Synthetic records are built inline in tests: missing `lat`, `hex:"~1a2b3c"`, `gs:"fast"`, and the MLAT record `{"hex":"4984c4","type":"mlat","flight":"00000000","r":"TWR","t":"TWR","alt_baro":"ground","gs":146.0,"baro_rate":43735,"squawk":"6765","lat":49.780757,"lon":13.464179,"nic":0,"seen_pos":9.221}`. adsb.lol responses reuse the fixture body with headers `x-ratelimit-limit: 500, 500;w=86400`, `x-ratelimit-remaining: 491`, `x-ratelimit-reset: 3272` (values from the verified capture).

### test_normalize.py (7)
1. `test_airborne_record_maps_all_columns`: the 472fd0 record gives the first Data-example row exactly (`t == 2026-11-27T23:13:35.949Z`).
2. `test_ground_record_nulls_altitudes`: 49d328 gives `on_ground=True`, `alt_baro_ft=None`, `alt_geom_ft=None`, other fields kept.
3. `test_time_fallbacks` (parametrized): `seen_pos` present gives `now - seen_pos`; only `seen` gives `now - seen`; neither drops the row; `seen` above `max_seen_pos_s` drops the row; `parse_now_ms(1795820758.001) == 1795820758001` and `parse_now_ms(1795821216001) == 1795821216001`.
4. `test_identity_junk_nulled` (parametrized): `flight` `"        "` and `"00000000"` give null and `"WMT7U   "` gives `"WMT7U"`; `r`/`t` `TWR` and `GND` give null `registration` and `type_code`; `t="C650"` is kept and `t="TOOLONG"` gives null; squawk `"1171"` kept, `"9999"` and `"117"` null.
5. `test_out_of_range_and_wrong_types`: `baro_rate=43735` null, `gs=2000` null, `gs:"fast"` null with no exception, `track=359.9999999` gives `0.0`, `track=360.0` gives `0.0`.
6. `test_drops`: no `lat`, `hex` `"zzzzzz"`, `""`, `"~1a2b3c"` are dropped; `"4CA87C"` becomes `"4ca87c"`; a non-list input raises `TypeError`.
7. `test_schema_conformance`: `df.schema == STATE_SCHEMA` for the fixture and for an empty input.

### test_dedupe.py (4)
1. `test_same_t_across_batches_dropped`: the same record twice (second with a larger `seen_pos` but the same computed `t`) gives an empty second frame.
2. `test_min_dt_boundary`: `t` +500 ms dropped; `t` +1000 ms kept; an older `t` dropped.
3. `test_independent_per_icao24`: two aircraft with the same `t` are both kept; entries older than `evict_after_s` are purged (`len()` decreases).
4. `test_overlapping_points_collapse`: one batch holding the same aircraft from two overlapping points with `t` differing by 40 ms keeps one row.

### test_providers.py (6)
1. `test_url_headers_and_key` (parametrized adsb.fi, adsb.lol): path matches `/api/v3/lat/50.1008/lon/14.2600/dist/40` and `/v2/point/50.1008/14.2600/40`; `User-Agent == "seclayer-ingest/0.1"`; `x-api-key` present only for adsb.lol and only when `adsblol_api_key` is set.
2. `test_parse_fixture_and_quota`: the fixture parses with key `ac` (`now_ms == 1795821216001`, 9 aircraft, `quota is None`); a body with key `aircraft` also parses; adsb.lol headers give `QuotaInfo(500, 491, 3272.0)`.
3. `test_429_maps_to_rate_limited`: `Retry-After: 120` gives 120; no header with `x-ratelimit-reset: 500` gives 500; neither gives 60.
4. `test_error_mapping` (parametrized): 403 (body is the airplanes.live "contact us" text, kept as one inline string; message contains an excerpt) gives `Forbidden`; 400 gives `BadRequest`; 500, 503, `httpx.ReadTimeout`, `httpx.ConnectError`, invalid JSON, and `{"now":1}` with no list give `Unavailable`.
5. `test_radius_checked_before_request`: `Point(..., radius_nm=300)` raises `ValueError` and the transport saw zero requests.
6. `test_providers_csv_from_env`: with `monkeypatch.setenv("SECLAYER_INGEST_PROVIDERS", "adsb.fi, adsb.lol")` `build_providers` returns `["adsb.fi", "adsb.lol"]` in that order (default settings give the same); a name `"nope"` raises `ValueError`; an empty string raises `ValueError`.

### test_writer.py (5)
1. `test_write_roundtrip_and_schema`: rows at 23:13 write `states/dt=2026-11-27/hour=23/part-live-*.parquet`; reading back equals the input; schema equals `STATE_SCHEMA`.
2. `test_hour_boundary_split`: rows at 22:59:58 and 23:00:02 flushed together land in `hour=22` and `hour=23`.
3. `test_atomicity`: with `os.replace` monkeypatched to raise, no `*.parquet` and no `.tmp` remain and the exception propagates; a planted `.part-x.parquet.tmp` is ignored by `scan_states`.
4. `test_scan_states_range_dedupe_sort_empty`: two files with an overlapping `(icao24, t)` give one copy; the result is limited to `[start, end)` and sorted by `(icao24, t)`; an empty data dir gives an empty LazyFrame whose `collect_schema()` equals `STATE_SCHEMA`.
5. `test_empty_frame_writes_nothing`.

### test_poller.py (6)
1. `test_poll_flush_and_health`: one point, adsb.fi fixture; `poll_once()` then `flush()`; the Parquet holds the expected rows; `read_last_ingest_at` equals the fake clock time; `read_status` round-trips as a model.
2. `test_same_fixture_twice_written_once`: two cycles with identical responses leave one copy per aircraft in `scan_states`.
3. `test_fallback_on_429_then_primary_resumes`: adsb.fi returns 429 `Retry-After: 30`; adsb.lol serves (`source="adsb.lol"`, `PointReport.provider == "adsb.lol"`); adsb.fi gets no request in the next cycle until the clock advances 30 s, then is called again and serves (`source="adsb.fi"`).
4. `test_outage_backoff_and_total_failure`: adsb.fi returns 503 on consecutive cycles; cooldown follows `2, 4, 8 s` (jitter fixed at 1.0 via the seeded `rng`); when adsb.lol also fails, `poll_once` returns `provider=None`, `polls_failed == 1`, nothing buffered, `last_ingest_at` unchanged, no exception.
5. `test_quota_at_reserve_cools_down_until_reset`: adsb.lol answers 200 with `remaining=20, reset=3000` (reserve 20) and is then skipped for 3000 s while adsb.fi is down; after the clock advances 3000 s it is tried again.
6. `test_min_gap_waits_and_never_burns_fallback`: two points, healthy adsb.fi, adsb.lol transport that fails the test if called: zero adsb.lol requests, and the fake clock advanced at least `min_gap_s` between the two adsb.fi requests.

### test_cli.py (2)
1. `test_args_resolve_points_and_unknown_exit_2`: `--airfield LKPR` resolves through `MONITORED` (stubbed with a fake `MONITORED` entry) to a `Point` with radius 40; `--point TEST:50.1:14.2` parses; an unknown airfield exits 2; radius 300 exits 2.
2. `test_once_exits_0_with_final_flush`: `main(["--airfield","LKPR","--once"])` with an injected `MockTransport`, `get_settings` pointed at `tmp_path`, exits 0 and a Parquet file plus a status file exist; a pre-set `stop` event also stops `run()` cleanly.

### Manual smoke (not pytest; spends live quota)
`uv run python -m seclayer.ingest.live --airfield LKPR --radius-nm 40 --once`, then `uv run python -c "import polars as pl; print(pl.read_parquet('data/states/**/*.parquet'))"`: rows have `source="adsb.fi"`. At most 2 runs.

## Out of scope
- Historical backfill (T02), detectors (T04, T05), live runner and webhooks (T07).
- Compaction and retention of Parquet files.
- Quota interleaving or pacing between providers; any per-provider cooldown settings beyond `backoff_max_s`.
- Dedicated airplanes.live handling or tests; adsb.one; full-world, `/1/trace/*` and websocket endpoints.
- Startup seeding of the deduper from disk; a `.tmp` sweep.
- A local receiver (RTL-SDR); GNSS-quality analytics beyond storing `nic`, `nacp`, `pos_type`.
- Getting API keys; `/v1/health` itself (T11 only calls `read_last_ingest_at`); locking between ingest processes.

## Open questions (for the orchestrator or the user)
1. Optional: get an adsb.lol adhoc key (free, 1,000/day, real email verified within 24 h, ODbL-compliance explanation at `https://www.adsb.lol/request`). It only enlarges the last-resort fallback budget (honest limit 5).
2. Closed: provider order is adsb.fi then adsb.lol (orchestrator decision).
3. Licence obligations: ODbL share-alike and attribution for derived data served through the API; adsb.fi terms say non-commercial with attribution. Confirm acceptable for the demo and the pitch's business-value claims.
4. `schema.py` and `ingest/__init__.py` are created here; the T02 spec and writer must import them, not redefine them. `pos_type` is added to the brief's column list.
5. T01 must provide `seclayer/airfields.py` (`Airfield`, `MONITORED`); the T01 spec on disk does not list it yet.
6. CLAUDE.md §2 still describes an RTL-SDR feed; update it to public APIs.

## Review
Reviewer: fresh agent, 28 Nov 2026. Checked against CLAUDE.md §4, ORCHESTRATOR.md, specs/T01-skeleton.md and the orchestrator's decisions (adsb.fi first, adsb.lol second with optional key, airplanes.live off, ~15 s live tracks accepted). Live requests used: 1 (adsb.fi v3, 27 Nov 23:11 UTC). The epoch arithmetic in the Data example is correct (1795820728 = 2026-11-27T23:05:28Z; the three `t` values check out).

**Verdict: CHANGES**

The normalization, dedupe key and write-then-rename design are sound. But one factual claim about the new primary provider is wrong, the provider order contradicts decision 2, there is a skip-vs-wait bug that would burn the adsb.lol quota, the T01 integration is not done, and the scope is well over 2 h. Issues are ranked by severity.

### Blocking

1. **adsb.fi v3 list key is wrong; the primary provider would fail on every call.** I fetched `GET https://opendata.adsb.fi/api/v3/lat/50.1008/lon/14.2600/dist/40` and got HTTP 200 with top-level keys `msg, now, total, ctime, ptime, ac` (9 aircraft, `now` in ms, no `x-ratelimit-*` headers). There is no `aircraft` or `resultCount` key, so the spec's "[verified] list key is `aircraft`" is false (the API may have changed, or the claim was misread). As written, `AdsbFiProvider` raises `Unavailable("missing list key")` forever. Fix:
   - `fetch_point` reads `body.get("ac")` and falls back to `body.get("aircraft")`; it raises `Unavailable` only if neither is a list.
   - Update the API facts §2, the provider comment, `test_adsbfi_url_and_list_key` and the fixture description.
   - Build `adsbfi_v3_point_lkpr.json` from a real capture, not by hand.
   - Because the shapes are now identical, use ONE generic `ReadsbProvider(name, url_template, min_gap_s, headers, list_keys)` instead of three classes.

2. **Provider order contradicts decision 2.** Required changes:
   - `IngestSettings.providers` default becomes `adsb.fi, adsb.lol` (airplanes.live is not in the default list).
   - Rewrite the "Deviation from the brief" paragraph (adsb.lol is no longer primary).
   - Rewrite API fact 1's "Consequence" (adsb.lol is now the fallback; 500/day is a last-resort budget).
   - Swap the Fallback sequence example: adsb.fi 429/5xx, then adsb.lol serves.
   - Close Open question 2 as decided; keep Open question 1 (adhoc key) as the way to enlarge the fallback budget.
   - Update `test_build_providers_order…`, `test_fallback_on_429` and `test_primary_resumes_after_cooldown` (primary is now adsb.fi).
   - Document the honest limit: if adsb.fi is down and there are N points, adsb.lol is hit N times per cycle. For 6 points at 15 s that is 24 requests/min, so the unkeyed 500/day lasts about 20 minutes. This is acceptable, but the spec must say so and the poller must log it. See also issue 7 (drop the interleave pacing).

3. **`min_gap_s` is both "wait" and "skip", and the skip burns the fallback quota.** Behaviour §2 step 5 says to wait `min_gap_s` between two requests to the same provider. §3 step 2 says to skip a provider when `monotonic() < next_allowed`. With 2 or more points, the second point reaches adsb.fi about 0 s after the first, finds `next_allowed` not yet reached, skips adsb.fi, and spends an adsb.lol request. Fix:
   - `min_gap_s` is enforced by `clock.sleep(next_free - now)` inside the fetch (wait, never skip).
   - Only `cooldown_until` (429, 403, outage, quota exhausted) causes a skip.
   - Document it, and make `test_min_gap_between_requests_same_provider` also assert that adsb.lol is not called (zero adsb.lol requests with 2 points and a healthy adsb.fi).
   - Add a rule: if `N_points * min_gap_s > interval_s`, log a WARNING and run the cycle back-to-back.

4. **T01 integration (decision 1). Concrete mismatches and fixes:**
   - **Settings class.** T03 builds a standalone `IngestSettings` with only `env_prefix`. T01's `Settings` uses `env_prefix="SECLAYER_"`, `env_file=".env"`, `extra="ignore"` and `env_ignore_empty=True`. With T03's config, an adsb.lol key put in `.env` (the project convention) is never read. Copying `env_file=".env"` without `extra="ignore"` would raise on the other keys in `.env`. Fix, preferred: add the ingest fields (list below) directly to T01's `Settings` in `seclayer/config.py`, plain `SECLAYER_` prefix (T01 explicitly allows later tasks to add properties). Acceptable alternative: keep `IngestSettings` but give it exactly T01's `SettingsConfigDict` with `env_prefix="SECLAYER_INGEST_"`. Either way, list `config.py` under "modify" and add the T03 lines to `.env.example`.
   - **data_dir.** Remove `IngestSettings.data_dir` and the "if importable, else `Path('data')`" fallback. Use `from seclayer.config import get_settings` unconditionally; the poller takes `data_dir` from `get_settings().data_dir` (T01 resolves it with `expanduser().resolve()`). `--data-dir` is the only override. Add small helpers beside T01's `events_dir`, for example `states_dir = data_dir/"states"` and `status_dir = data_dir/"status"`, instead of hard-coding the paths in three modules.
   - **Log level.** The CLI `--log-level` default must be `get_settings().log_level`, not the literal INFO.
   - **pyproject.toml.** T03 says `modify: none` and "httpx exists". In T01 `httpx` is only in the dev group, so a runtime install lacks it. Fix: add `httpx>=0.27` to `[project].dependencies` (T01 already has `polars` and `pydantic-settings`), regenerate `uv.lock`, and list `pyproject.toml` and `uv.lock` under "modify". Tests run with `uv run pytest`, so replace the "log it under Deviations" hedge.
   - **Time types.** `SystemClock.now()` returns `seclayer.models.utcnow()`. Status times use T01's `…Z` format. Simplest: make `IngestStatus` and `ProviderStatus` frozen pydantic models using `UtcDatetime` and T01's `_Base` config. `model_dump_json` and `model_validate_json` then replace the hand-written ISO serializer and parser, and the tests on it shrink.
   - **Package ownership.** T02 does not exist yet. T03 creates `ingest/__init__.py` and `schema.py`. The orchestrator must tell the T02 writer to import `seclayer.ingest.schema` and not create `__init__.py`, or order T03 before T02. (State timestamps are `Datetime("ms")` here and `("us")` in T01's `EVENT_SCHEMA`. That is fine, but write it down.)
   - **Directory convention.** T01 uses `dt=YYYY-MM-DD`; T03 uses `date=YYYY-MM-DD/hour=HH`. Pick one. Recommendation: `dt=` plus `hour=` to match T01.
   - **Imports.** The `poller.py` code block uses `datetime`, `random` and `Sequence` without importing them. Fix.

5. **`providers: list[str]` cannot be set from an env var as described.** pydantic-settings decodes complex types as JSON, so `SECLAYER_INGEST_PROVIDERS=adsb.fi,adsb.lol` raises. Open question 2 and the CLI `--providers CSV` both assume CSV. Fix: store it as `providers: str = "adsb.fi,adsb.lol"` and split it in `build_providers` (validate names there), or use `Annotated[list[str], NoDecode]` plus a before-validator. Note that T01 pins `pydantic-settings>=2.5` and `NoDecode` needs 2.7 or later, so prefer the string form. Add a test: the env var CSV is accepted and an unknown name raises.

### Correctness

6. **More pseudo registration and type values than "TWR".** The same adsb.fi capture shows ground vehicles with `r:"GND", t:"GND"` (FOLLOW3, PLET 1) next to `TWR`. Fix:
   - Null `registration` and `type_code` for `{"TWR","GND"}`.
   - Also validate `type_code` against `^[A-Z0-9]{2,4}$` (else null).
   - Consider a generic rule: null both when `type == "adsb_icao_nt"` (non-transponder emitters). Choose one rule and add the real GND record to the fixture and to `test_twr_pseudo_values_nulled` (rename it to `test_pseudo_registration_nulled`).
   - Small precision point: `track % 360` in float64 then cast to Float32 can round up to 360.0 (for example 359.9999999). Clamp after the cast, or round to 2 decimals before it, and add a case to `test_track_wraps`.

7. **The writer must say how fsync and failure cleanup work.** The spec says "fsync then os.replace" but `df.write_parquet(path)` gives no file descriptor. Specify:
   - `with open(tmp, "wb") as f: df.write_parquet(f, compression="zstd"); f.flush(); os.fsync(f.fileno())`, then `os.replace`.
   - On any exception, `tmp.unlink(missing_ok=True)` in `finally`.
   - `test_failed_write_leaves_no_final_file` must also assert that no `.tmp` is left behind.
   - A directory fsync is optional.

8. **Flush cadence delays T07.** T07 reads only flushed Parquet via `scan_states`, so `flush_s=30` means every event is at least 30 s later than the data. For a live demo set `flush_s` default to `interval_s` (flush after every cycle). That is about 240 small files per hour per process, which is fine without compaction. Remove `flush_s` as a separate CLI flag. Also state in the T07 contract that `scan_states` over a 2 h window globs about 480 files per call, which is acceptable.

9. **Dedupe wording is not implementable as stated.** "Keep a row only if `t >= last_t + min_dt` against the previous kept row in the batch" is a sequential scan. Say so: a plain Python loop over `(icao24, t)` sorted rows with a `dict[str, int]` is the intended implementation. A point query returns one state per aircraft, so within-batch duplicates only come from overlapping points (EBBR/EBLG at 40 NM do overlap). Add a test for that case: two points overlapping, the same aircraft with `t` differing by 40 ms, one row kept. The key itself is correct: a repeated stale position gives an identical `t`, and different aggregators timestamp the same message within ms.

10. **`seen_pos` fallback to `seen` is lossy.** `seen` is the time since any message, not since the last position, so `t` can be too recent. This is acceptable for a rare case, but then drop rows whose `seen_pos` is missing when `type` is not `adsb_icao*`, or at least state that the same `max_seen_pos_s` stale rule applies to the fallback value.

### Scope (must fit about 2 h; the current spec is about 4-5 h and 63 tests)

11. **Cuts to make:**
    - **Drop the quota-interleave pacing (§5) and its settings** (`adsblol_max_gap_s`, the gap formula, the worked example). With adsb.fi primary it is dead weight. Keep only these rules:
      - 429: cooldown for `Retry-After` (default 60 s, cap 6 h).
      - 200 with `remaining <= reserve`: cooldown until `reset_s`.
      - Otherwise no special pacing.
    - **Collapse the cooldown settings** to `backoff_max_s` (120). Hard-code the 15 min `Forbidden` cooldown as a constant. Delete `failure_threshold`, `failure_cooldown_s`, `max_cooldown_s` and `adsblol_max_gap_s`. For `Unavailable` use plain exponential backoff, `min(120, 2**failures)` seconds.
    - **One generic provider class** (issue 1). airplanes.live is a config entry only: not in the default list, and if someone enables it the code uses the same generic class and URL with a comment that it was unverified. No dedicated tests and no `airplaneslive_enabled` flag. Drop its fixture, or keep only the 403 text as one inline string in the `Forbidden` test.
    - **Drop `airfields.py` as a module.** Put the 6-entry dict and `resolve_point` in `live.py`. Mark the coordinates as approximate (they are fine for a 40 NM radius).
    - **Drop startup deduper seeding from disk and the `.tmp` sweep** (and their two tests). After a restart the first poll repeats the last `(icao24, t)`, which `scan_states` already removes. Keep `evict` as a simple purge of entries older than 1 h on each `filter` call.
    - **Drop `NormalizeStats`.** `normalize_aircraft` returns the DataFrame, and logs one DEBUG line with the dropped counts. This removes the stats assertions from the tests.
    - **Merge `dedupe.py` into `writer.py` or `poller.py`** (about 30 lines). Merge `settings.py` into T01's `config.py` (issue 4).
    - **CLI flags:** keep `--airfield`, `--point`, `--radius-nm`, `--interval-s`, `--once`. Drop `--flush-s`, `--providers`, `--max-polls`, `--data-dir`, `--log-level`. Providers come from settings, and data dir and log level come from `Settings`.
    - **Status:** keep it, but as the pydantic models from issue 4. Drop `last_new_rows_at`, `last_row_t`, `rows_written_total`, `pid` and `points`. Keep `last_ingest_at`, `last_provider`, `polls_ok`, `polls_failed` and the per-provider `state` and `quota_remaining`.

12. **Focused test set (target about 28, down from 63; no test may be dropped from the demo path).**
    - **normalize (7):**
      - airborne record maps all columns (the 471db0 example);
      - ground record: altitudes null and `on_ground=True`;
      - `t` fallbacks (`seen_pos`, `seen`, `now`) and `parse_now_ms` as one parametrized test;
      - callsign, registration and type junk (all zeros, TWR, GND, blank) as one parametrized test;
      - out-of-range nulling (`baro_rate` 43735, `gs` 2000) plus a string-typed `gs`;
      - drops (no `lat`, bad hex, `~` hex, stale `seen_pos`);
      - schema conformance including the empty input.
    - **dedupe (4):** same `t` across batches dropped; +500 ms dropped and +1000 ms kept; two aircraft independent; overlapping points collapse (issue 9).
    - **providers (6):**
      - URL, headers and `x-api-key` only when set (adsb.fi and adsb.lol in one parametrized test);
      - parse of the real adsb.fi `ac` fixture and of the adsb.lol fixture with `QuotaInfo(500, 491, 3272.0)`;
      - 429 mapping with `Retry-After`, the `x-ratelimit-reset` fallback and the 60 s default;
      - 403 gives `Forbidden`, 400 gives `BadRequest`, and 500, timeout and invalid JSON give `Unavailable` (one parametrized test);
      - the radius check happens before any request (zero requests on the transport);
      - the env CSV for `providers` (issue 5).
    - **writer (5):**
      - write, read-back and schema;
      - the hour-boundary split;
      - atomicity: `os.replace` raising leaves no final file and no `.tmp`, and a planted `.tmp` is ignored by `scan_states`;
      - `scan_states` range filter, `(icao24, t)` dedupe, sort and the empty-directory schema;
      - empty frame writes nothing.
    - **poller (6):**
      - single poll, then flush, then rows on disk and `read_last_ingest_at`;
      - the same fixture twice writes once;
      - adsb.fi 429 leads to adsb.lol serving, adsb.fi is not called again until 60 s later, and `source` values are correct;
      - 503 backoff growth plus all providers failing returns `None` with `polls_failed == 1`;
      - `remaining <= reserve` cools adsb.lol until reset;
      - two points on healthy adsb.fi make zero adsb.lol requests and the clock advances at least `min_gap_s` (issue 3).
    - **CLI (2):** `LKPR` and `--point` resolve and an unknown airfield exits 2; `--once` exits 0 with a final flush.
    - Delete: `test_unique_file_names…`, `test_sources_filter`, `test_stale_tmp…`, `test_restart_seeds…`, `test_flush_interval…`, `test_module_entry_point`, `test_run_stops_on_event…` (keep a simple `stop` event check inside the CLI `--once` test if wanted) and the extra settings tests.

### Minor

13. The Manual smoke test says "adsb.lol" in `source`; with the new order it is `adsb.fi`. Say so, and keep the limit of 2 runs.
14. In the status JSON example `quota_reset_at` is exactly midnight. That is a coincidence of the capture time, but §API facts says the window is not midnight-aligned; add "(example only)".
15. Open question 8 (CLAUDE.md §2 still says RTL-SDR) is for the orchestrator; keep it, no spec change needed.
16. The `Provider` license strings in `PROVIDER_LICENSES` flow into T01's `Source.license`. Keep the adsb.fi string short (for example `"adsb.fi open data (non-commercial, attribution)"`) so it fits comfortably in `provenance.sources`.

After the changes above, re-review is needed only for issues 1 to 5 (the rest are mechanical).

### Round 2 (28 Nov 2026, against the revised T03 and the revised T01; no live requests)

**Verdict: CHANGES** (small and mechanical; no re-review needed beyond a diff check).

Status of round 1: issues 1 to 5 are resolved (`ac` with `aircraft` fallback and one generic `ReadsbProvider`; adsb.fi then adsb.lol, airplanes.live preset only; wait-not-skip with a zero-adsb.lol-requests test; own `IngestSettings` with T01's exact `SettingsConfigDict`, T01 `get_settings`/`utcnow`/`UtcDatetime`/`_Base`, `dt=`/`hour=` layout, pydantic status models, imports fixed; CSV string `providers` with a test). Issues 6 to 16 are handled or consciously cut (Out of scope lists the cuts). The Data example arithmetic re-checks (`t` values 23:13:35.949, 23:13:17.766, 23:13:09.879 are correct). Test count is 30, which is acceptable.

Remaining issues, by severity:

1. **Files section must drop `pyproject.toml` and `uv.lock`.** T01 now pre-declares every runtime dependency (httpx included) and forbids later tasks from editing those two files. Fix: in `## Files` replace the whole `modify:` bullet with `modify: .env.example (append the two SECLAYER_INGEST_* lines)`, and delete the clause about adding `httpx` to `[project].dependencies` and regenerating `uv.lock`. Add one sentence: "T03 does not edit `pyproject.toml` or `uv.lock`; a missing dependency goes to the orchestrator."
2. **Stale T01 notes.** The "Dependencies on T01" paragraph says `specs/T01-skeleton.md` "does not list `airfields.py`; T01 must add it before T03 can be implemented", and Open question 5 repeats this. T01 now creates `src/seclayer/airfields.py` with `Airfield` (fields `icao, name, lat, lon, elev_ft, h3`) and `MONITORED` (7 entries, including LKPR with `lat=50.1009, lon=14.2599`). Fix: delete the note and close Open question 5 as done. Also remove the "if `_Base` is not importable, copy its ConfigDict" hedge only if the orchestrator confirms `_Base` is exported (it is defined in T01 `models.py` but not listed in T01's public API; the hedge is fine to keep).
3. **Test isolation (same trap T01 documented).** `IngestSettings` reads `.env` from the cwd and the user's shell may define `SECLAYER_INGEST_*`. Fix: state that `test_providers_csv_from_env` and the CLI tests start with `monkeypatch.chdir(tmp_path)` and `monkeypatch.delenv` for every `SECLAYER_INGEST_*` variable, and that the CLI tests call `get_settings.cache_clear()` (or patch `get_settings`) when pointing `data_dir` at `tmp_path`.
4. **CLI test wording.** `test_args_resolve_points_and_unknown_exit_2` says to stub `MONITORED` with a fake LKPR entry. T01's real `MONITORED` contains LKPR; use it and assert the `Point` equals `MONITORED["LKPR"].lat/lon` with radius 40. No stub needed.
5. **Status written on every flush, even an empty one.** §6 says status is written after every flush, but `write_states_atomic` returns `[]` for an empty frame. State explicitly that `flush()` writes the status file on every call, including when the buffer is empty or every provider failed, so `polls_failed` and provider cooldowns stay visible to `/v1/health`.
6. **Trivial.** The status example shows `adsb.lol` with `quota_remaining: 491` and `state: ok` after a cycle that only adsb.fi served; the "(example only)" note covers it, but use `null` to be consistent with the sentence below it.

## Deviations
Implemented by the T03 implementer, 28 Nov 2026. Round 2 review issues 1 to 6 were applied in the code (no pyproject.toml or uv.lock change; isolation via chdir + env cleanup in settings-dependent tests; real `MONITORED` used in the CLI test; `flush()` writes status on every call; status example null is a spec-text matter only, spec body left unedited per the brief).
- Fixture has 3 records, not 9: the spec text only contains the 3 verified records, and the full capture was not available to the implementer (no extra live request spent on it). `total` is set to 3. The TWR/MLAT record is inline in `test_ingest_normalize.py`; GND, ground, no-callsign and `adsb_icao_nt` rows are in the fixture. Tests that said "9 aircraft" assert 3.
- Test files are renamed `tests/ingest/test_ingest_*.py` (orchestrator override). 61 tests in total (the spec listed 30): added the MLAT-vehicle case, a forbidden-excerpt test and a preset-stop-event test.
- `make_client(settings, *, transport=None)` gained an optional `transport` argument so tests can inject `httpx.MockTransport`. CLI tests monkeypatch `seclayer.ingest.live.make_client`.
- `SystemClock(stop=None)` takes an optional stop event so its `sleep` is interruptible by SIGINT/SIGTERM; the CLI passes the same event it hands to `run()`.
- `LivePoller.run` leaves the loop right after the last poll when `max_polls` is reached (no trailing sleep), so `--once` exits immediately.
- `LivePoller.__init__` also accepts providers/points as lists or tuples; extra `PointReport`/`Point` behaviour is as specified.
- The CLI catches argparse `SystemExit` and returns its code, so `main()` always returns an int (2 for bad arguments, unknown airfield, bad radius, invalid provider list, invalid settings).
- `Point.__post_init__` rejects a bad radius, so the "radius checked before request" test shows that no `Point` (and no request) can exist; the CLI exits 2 before any client is built.
- `httpx` logs each request URL at INFO (standard httpx logger); not silenced.
- Manual smoke (1 real request): `--airfield LKPR --radius-nm 40 --once` against adsb.fi returned 200, wrote 14 rows (`source="adsb.fi"`, schema equals `STATE_SCHEMA`) to a temp data dir; status file shows `polls_ok=1`.
