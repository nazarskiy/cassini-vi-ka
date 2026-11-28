# T21 Live AIS ingest (Digitraffic Marine) to vessel-state Parquet
Status: done
Brief: A library and CLI that polls Digitraffic Marine AIS positions and vessel metadata, normalizes them, and stores them as hourly Parquet (`data/vessels/`), with a range scan reader.

## Goal
Maritime counterpart of T02/T03 (CLAUDE.md §4.5 maritime sources). Deliver: a Digitraffic client, normalization with AIS sentinel handling, a position writer plus `scan_vessel_states`, a latest-per-MMSI static metadata table, a poller with injectable clock and httpx client, and a CLI. Detectors (`watchlist_vessel`), live-runner wiring (T24), REST `/v1/status` and the site registry are out of scope.

## Files
- create: `src/seclayer/ingest/ais/__init__.py`, `client.py`, `normalize.py`, `writer.py`, `poller.py`, `settings.py`, `status.py`, `__main__.py`
- create: `tests/ingest/ais/__init__.py` (empty, only if the other test dirs use one; check `tests/ingest/`), `tests/ingest/ais/test_ais_normalize.py`, `test_ais_client.py`, `test_ais_writer.py`, `test_ais_static.py`, `test_ais_poller.py`, `test_ais_cli.py`, `conftest.py` (network block, see Tests)
- create: `tests/fixtures/ais/locations_sample.json`, `tests/fixtures/ais/vessels_sample.json` (copy the two JSON blocks in "Data examples" verbatim; they are real, trimmed responses from 28 Nov 2026)
- modify: nothing. Do not edit existing ingest modules or `pyproject.toml` (hatch `packages` already includes `src/seclayer` subpackages). Importing from `seclayer.models` (`utcnow`, `UtcDatetime`, `_Base`), `seclayer.config.get_settings`, and `seclayer.ingest.poller` (`Clock`, `SystemClock`) is fine.

## Interfaces

### Verified endpoint facts (curl, 28 Nov 2026 14:07 UTC, header `Digitraffic-User: seclayer/0.1`)
- `GET https://meri.digitraffic.fi/api/ais/v1/locations`: 200, GeoJSON `{type:"FeatureCollection", dataUpdatedTime:"2026-11-28T14:07:02Z", features:[…]}`. 1080 features, 450 KB uncompressed, about 43 KB gzipped.
- `GET .../locations?from=<epoch_ms>`: the parameter is real. It returns only features whose `properties.timestampExternal >= from` (test: `from` = now-120 s gave 624 of 1080 features, all newer than `from`; `from` = about 6 min old gave 817). Non-numeric `from` returns HTTP 406. The swagger file is not publicly readable (S3 AccessDenied), so this was verified empirically. `/locations` is the live last-known position per vessel (no history); `from` is just a filter on it.
- `GET .../vessels`: 200, JSON array, 965 entries, 315 KB uncompressed.
- **Gzip is mandatory**: a request without `Accept-Encoding: gzip` returns HTTP 406 with the text "Use of gzip compression is required with Accept-Encoding: gzip header." httpx sends gzip by default; the client must also set it explicitly so a test can assert it.
- Headers seen: `cache-control: max-age=60`, `last-modified`, `etag`, `expires` (CloudFront cached). No `RateLimit-*` or `Retry-After` on 200. Polling more often than 60 s is pointless (cached); the default 60 s interval matches.
- All 1080 observed MMSIs were 9 digits. Observed sentinels in one snapshot: heading 511 in 155 rows, sog 102.3 in 5, cog 360.0 in 101 (cog 360.0 also appears with sog 0.0, a valid stationary report that is "COG not available"), navStat 15 in 49, imo 0 in 277 of 965 vessels. `rot` -128 / -127 appear (not used). `sog`/`cog` are floats. `eta` is a packed integer (ignored).

### settings.py
```python
class AisSettings(BaseSettings):   # env prefix SECLAYER_AIS_, same model_config options as IngestSettings
    base_url: str = "https://meri.digitraffic.fi/api/ais/v1"
    positions_interval_s: float = 60.0
    static_interval_s: float = 600.0
    request_timeout_s: float = 30.0
    user_agent: str = "seclayer/0.1"      # sent as header "Digitraffic-User" and as User-Agent; generic, no personal data
    backoff_max_s: float = 300.0
    use_from: bool = True                  # incremental `from` query on /locations
    from_overlap_s: float = 120.0          # re-request this much before the newest seen t (safety margin)
    retry_after_cap_s: float = 900.0
```

### client.py
```python
def make_client(settings: AisSettings, *, transport: httpx.BaseTransport | None = None) -> httpx.Client
    # base_url, timeout, headers {"Digitraffic-User": ua, "User-Agent": ua, "Accept-Encoding": "gzip"}

class AisHttpError(Exception):
    status: int | None            # None for network errors/timeouts
    retry_after_s: float | None   # parsed from Retry-After (delta-seconds only; HTTP-date -> None)

class DigitrafficClient:
    def __init__(self, client: httpx.Client, settings: AisSettings): ...
    def fetch_locations(self, from_ms: int | None = None) -> tuple[dict, httpx.Headers]
    def fetch_vessels(self) -> tuple[list[dict], httpx.Headers]
```
Both raise `AisHttpError` for: non-2xx (429, 5xx, 406, others), `httpx.TransportError`/timeouts, invalid JSON, or an unexpected top-level shape (locations must be a dict with list `features`; vessels must be a list).

### normalize.py
```python
POSITION_SCHEMA = {  # on-disk schema, in this order
    "mmsi": pl.String(),                 # 9 digits, zero-padded, never null
    "t": pl.Datetime("us", "UTC"),       # from timestampExternal (epoch ms), never null
    "lat": pl.Float64(), "lon": pl.Float64(),   # never null
    "sog": pl.Float64(),                 # knots, null if unavailable
    "cog": pl.Float64(),                 # degrees [0, 360), null if unavailable
    "heading": pl.Float64(),             # degrees [0, 360), null if unavailable
    "nav_status": pl.Int8(),             # 0..14, null if 15 or out of range
    "source": pl.String(),               # "digitraffic"
    "retrieved_at": pl.Datetime("us", "UTC"),
}
STATIC_SCHEMA = {
    "mmsi": pl.String(), "imo": pl.String(), "name": pl.String(), "callsign": pl.String(),
    "ship_type": pl.Int16(), "destination": pl.String(), "draught_m": pl.Float64(),
    "updated_at": pl.Datetime("us", "UTC"),    # from vessel `timestamp` (epoch ms)
}
def empty_positions() -> pl.DataFrame
def empty_static() -> pl.DataFrame
def normalize_mmsi(v: object) -> str | None
def normalize_locations(payload: dict, retrieved_at: datetime) -> tuple[pl.DataFrame, NormStats]
def normalize_vessels(payload: list[dict]) -> tuple[pl.DataFrame, NormStats]
@dataclass class NormStats: rows_in: int; rows_out: int; dropped: int   # dropped = invalid rows skipped
```

### writer.py
```python
def vessels_dir(data_dir: Path) -> Path                       # data_dir / "vessels"
def write_positions_atomic(df: pl.DataFrame, data_dir: Path, *, flush_at: datetime | None = None) -> list[Path]
def scan_vessel_states(data_dir: Path, start: datetime, end: datetime) -> pl.LazyFrame
def static_path(data_dir: Path) -> Path                       # data_dir / "vessels" / "static.parquet"
def read_static(data_dir: Path) -> pl.DataFrame               # empty_static() if missing/unreadable
def merge_static(old: pl.DataFrame, new: pl.DataFrame) -> pl.DataFrame
def write_static_atomic(df: pl.DataFrame, data_dir: Path) -> Path
```

### status.py (new module `seclayer/ingest/ais/status.py`; add to Files)
Pydantic like `seclayer/ingest/status.py` (`_Base`, `UtcDatetime`):
```python
class EndpointStatus(_Base):
    last_ok_at: UtcDatetime | None
    last_error: str | None            # cleared only by a success of the SAME endpoint
    last_error_at: UtcDatetime | None
    ok: int; failed: int
    rows_new: int                     # locations: new rows written by the last ok poll; vessels: rows in the static table
class AisStatus(_Base):
    updated_at: UtcDatetime
    locations: EndpointStatus
    vessels: EndpointStatus
    rows_new_total: int
    vessels_known: int
    last_ok_at / last_error              # derived (@property): locations.last_ok_at; the most recent non-null error of the two
def status_path(data_dir: Path) -> Path      # data_dir / "status" / "ais_ingest.json" (does not collide with live_ingest.json)
def write_status(data_dir: Path, status: AisStatus) -> None   # atomic: .tmp + os.replace
def read_status(data_dir: Path) -> AisStatus | None           # None if missing/corrupt
```

### poller.py
```python
class AisPoller:
    def __init__(self, settings: AisSettings, data_dir: Path, *, client: httpx.Client | None = None,
                 clock: Clock | None = None, stop: threading.Event | None = None): ...
    def poll_positions(self) -> int        # one cycle, returns rows_new; never raises (catches Exception, see below)
    def poll_static(self) -> int           # returns rows in the static table after the merge; never raises
    def tick(self) -> None                 # runs whichever of the two is due according to the clock
    def run(self, *, max_ticks: int | None = None) -> None
    def status(self) -> AisStatus          # snapshot built under a threading.Lock
    def close(self) -> None                # closes the client only if the poller created it
```
`Clock`, `SystemClock` come from `seclayer.ingest.poller`. When no clock is injected, the poller builds `SystemClock(stop)` with its own `stop` event (the one passed in, or a new one); `poller.stop` is exposed (`threading.Event`) so callers can set it. All counter mutation and the status snapshot are guarded by one `threading.Lock`.

### __main__.py
`python -m seclayer.ingest.ais [--once] [--interval-s N] [--static-interval-s N] [--data-dir PATH] [--no-from]`. Data dir defaults to `get_settings().data_dir` (env `SECLAYER_DATA_DIR`). `--interval-s` overrides `positions_interval_s`. Exit code 0 on success, 2 on bad arguments, `--once` exits 1 if either the positions or static fetch failed.

## Behaviour

### Normalize locations (`normalize_locations`)
For each feature in `payload["features"]` (skip and count as dropped when any rule fails; one bad feature never fails the batch):
1. `mmsi`: take `properties.mmsi`, falling back to the feature-level `mmsi`. `normalize_mmsi(v)`: accept an int (not bool) or a string of ASCII digits; convert to `str`, and the result must be exactly 9 characters (a string such as `"012345678"` keeps its leading zero; an int always has 9 digits only if >= 100000000). Anything else (fewer or more digits, zero, negative, float, None) returns None and the row is dropped. Hence 5-8 digit ids (base stations, SAR, short ids) are dropped on purpose; `zfill` is never applied to fix short numbers.
2. Geometry: `type == "Point"`, coordinates `[lon, lat]` both numbers, `-90 <= lat <= 90`, `-180 <= lon <= 180`. AIS "not available" values lat 91 and lon 181 fall outside and drop the row.
3. `t = properties.timestampExternal` (must be `int`, bool rejected; epoch ms) -> `pl.Datetime("us","UTC")`. Missing or non-int -> drop. Do NOT use `timestamp` (seconds-of-minute, not a time).
3b. Drop rows with `t > retrieved_at + 10 min` (counted as dropped, and they never contribute to the poller's `max_t_ms`).
4. Sentinels to null: `sog == 102.3` or `sog < 0` or `sog > 102.2` -> null; `cog == 360` or outside `[0, 360)` -> null; `heading == 511` or outside `[0, 359]` -> null. Values are cast to Float64.
5. `nav_status = properties.navStat`: keep integers 0..14; 15 (undefined) and anything else -> null. Decision: 15 means "not defined", so it is stored as null rather than as a real status.
6. `source = "digitraffic"`, `retrieved_at` = the argument (must be tz-aware UTC; convert to UTC).
Drop `rot`, `posAcc`, `raim`, `timestamp`. Build frames with an explicit `schema=POSITION_SCHEMA` and `strict=False`; epoch ms -> `Datetime("ms","UTC")` then cast to `Datetime("us","UTC")`. Output is sorted by `(mmsi, t)` and conforms to `POSITION_SCHEMA`. Within one payload, duplicate `(mmsi, t)` keep the first.

### Normalize vessels (`normalize_vessels`)
For each dict (drop invalid, count): `mmsi` via `normalize_mmsi` (required); `updated_at` from `timestamp` epoch ms (required).
- `imo`: int or numeric string; `0` -> null; otherwise must be in 1_000_000..9_999_999, kept as 7-char string; else null.
- `name`, `callsign`, `destination`: string cleaning `clean_text(s)`: replace every `@` with a space (AIS 6-bit padding), strip whitespace, collapse internal runs of whitespace to one space, empty -> null. E.g. `"WAXHOLM 2  "` -> `"WAXHOLM 2"`, `"ABC@@@@"` -> `"ABC"`.
- `ship_type`: int (bool and non-int rejected, as for `imo`); `0` (not available) -> null; otherwise kept if 1..99, else null. Int16.
- `draught_m = draught / 10` when `draught > 0`, else null (0 means not available). Float64.
- Other keys (`eta`, `posType`, `referencePoint*`) are dropped.
Duplicate mmsi within one payload: keep the row with the greatest `updated_at`.

### Writer
- Layout: `<data_dir>/vessels/dt=YYYY-MM-DD/hour=HH/part-live-<flush_ms>-<uuid8>.parquet`, where `<flush_ms>` is `flush_at` (default `utcnow()`) in epoch ms and `<uuid8>` is `uuid.uuid4().hex[:8]` generated per file (as in `write_states_atomic`; no counters, no module-global state, so two flushes never collide and never overwrite). Rows are split by `floor(t, 1h)` UTC. (Same `dt=`/`hour=` convention as the aircraft writer; its private helper `_hour_dir` is not generic, so mirror it with `vessels_dir(data_dir)` as the root; the rest mirrors `write_states_atomic`.)
- Each file: write to hidden `.<name>.tmp`, `fsync`, `os.replace`, `unlink(missing_ok=True)` in `finally`; zstd compression. Empty df writes nothing and returns `[]`. `conform` the frame to `POSITION_SCHEMA` first (raise `ValueError` if a never-null column `mmsi`, `t`, `lat`, `lon` is missing or contains nulls). Never creates a directory for an empty write.
- `scan_vessel_states(data_dir, start, end)`: mirror `scan_states`: list `*.parquet` (never `.tmp`, never hidden) in the hour directories touched by `[start, end)`; no files -> `empty_positions().lazy()`; else `pl.scan_parquet(files, schema=POSITION_SCHEMA)`, filter `start <= t < end`, `unique(subset=["mmsi","t"], keep="first", maintain_order=True)`, sort by `(mmsi, t)`. `start`/`end` must be tz-aware (naive -> `ValueError`).
- `merge_static(old, new)`: concat, then per `mmsi` keep the row with the greatest `updated_at` (ties: the one from `new`). For fields where the winner is null but an older row has a value (e.g. IMO), fill the null from the most recent non-null older value (`imo`, `name`, `callsign`, `ship_type`); `destination` and `draught_m` are NOT filled (they are voyage data, null is a real value). Sorted by `mmsi`.
- `write_static_atomic`: `data_dir/vessels/static.parquet` via `.tmp` + `fsync` + `os.replace`. `read_static` returns `empty_static()` for a missing file, and also (with a logged warning) for a corrupt one.

### Poller
State: `last_t: dict[str,int]` (per-mmsi newest kept `t` in us; evict entries more than 1 h behind the newest kept t on each successful poll), `max_t_ms` (newest `t` among rows KEPT after validation and dedupe, written successfully; never from dropped or far-future rows), per-endpoint `{failures, next_due_mono}`; the static table loaded from disk at construction (`read_static`).

`poll_positions()` (whole body in `try/except Exception`):
1. `from_ms = None` for the first poll after start, if `use_from` is false, or if `max_t_ms` is None; else `from_ms = min(max_t_ms, clock.now() in ms) - from_overlap_s*1000`.
2. `fetch_locations(from_ms)`; `retrieved_at = clock.now()`; normalize; keep rows with `t > last_t[mmsi]` (strictly newer; dedupes across polls and the overlap).
3. Write kept rows with `write_positions_atomic`. ONLY after the write succeeded: update `last_t`, `max_t_ms`, `rows_new`, `rows_new_total`, `locations.last_ok_at = clock.now()`, clear `locations.last_error`, `failures = 0`, schedule next at `interval`.
4. Empty result is a success with 0 rows (no file written).
5. On `AisHttpError` or any other `Exception` (disk error, normalize bug): log (`log.exception` for non-HTTP), `failures += 1`, `locations.last_error = "<text>"`, `last_error_at`, `failed += 1`, schedule with backoff; return 0. `last_t`/`max_t_ms` are untouched, so the retry is not deduped away. Never re-raise (`KeyboardInterrupt`/`SystemExit` are not caught).
6. After every outcome (success or failure) write the status file (`write_status`; an exception while writing the status is logged and swallowed).
Backoff (per endpoint, after a failure): `delay = max(interval, min(backoff_max_s, interval * 2**(failures-1)))` (positions with interval 60: 60, 120, 240, 300; static with interval 600: always 600); if the error carries `retry_after_s` (429/503), `delay = max(delay, min(retry_after_s, retry_after_cap_s))`. After a success the next due time is `interval`. A 406 is a normal error.
`poll_static()`: same structure and guarantees: `fetch_vessels()`, `normalize_vessels`, `merge_static`, `write_static_atomic`; the in-memory table is replaced only after the write succeeded; updates `vessels` endpoint status (`rows_new` = table size), `vessels_known`; status file written after every outcome. Both polls are single-threaded (called from one thread); only `status()` may be called from others.
`tick()`: using `clock.monotonic()`: run `poll_static()` first if due (due at the very first tick), then (if `stop` is not set) `poll_positions()` if due.
`run(max_ticks=None)`: `try: while not stop.is_set(): tick(); delay = max(0.5, min(next_due) - monotonic); clock.sleep(delay)` (with `SystemClock(stop)` the sleep is `stop.wait`, so setting `stop` returns immediately) `finally: write final status (updated_at now)`. `run()` does not close the client; the owner calls `close()`. An in-flight HTTP request can delay stop by up to `request_timeout_s` (document in the docstring). Stops also after `max_ticks` ticks.
Limits: only one process may write a given data dir (`static.parquet` is single-writer, last writer wins; do not run the CLI and the layer against the same data dir together). Reports that reach Digitraffic later than 120 s after their own time can be missed when `from` is used; the overlap covers typical ingest lag.

### CLI
Builds `AisSettings` (applying flags), `AisPoller`, logging at INFO to stderr. `--once`: `poll_static()` then `poll_positions()` once, print one line `positions_new=<n> vessels=<m>` to stdout, exit 0 (1 if either failed). Without `--once`: install SIGINT/SIGTERM handlers that set `poller.stop` (only when `threading.current_thread() is threading.main_thread()`; `main()` called from other threads or tests installs none), call `run()`, then `close()` in `finally`; exit 0. Print no secrets (there are none).

## Data examples
`tests/fixtures/ais/locations_sample.json` (real, trimmed; 4 features: normal, heading 511 + sog 102.3 + cog 360 (twice, a duplicate row), cog 360 with a valid heading):
```json
{"type":"FeatureCollection","dataUpdatedTime":"2026-11-28T14:07:02Z","features":[{"mmsi":305064300,"type":"Feature","geometry":{"type":"Point","coordinates":[20.315523,58.048782]},"properties":{"mmsi":305064300,"sog":12.4,"cog":205.4,"navStat":0,"rot":0,"posAcc":false,"raim":false,"heading":205,"timestamp":33,"timestampExternal":1795874312018}},{"mmsi":273336330,"type":"Feature","geometry":{"type":"Point","coordinates":[28.485763,59.679455]},"properties":{"mmsi":273336330,"sog":102.3,"cog":360.0,"navStat":0,"rot":-128,"posAcc":false,"raim":false,"heading":511,"timestamp":41,"timestampExternal":1795874441266}},{"mmsi":265033420,"type":"Feature","geometry":{"type":"Point","coordinates":[19.080752,59.751868]},"properties":{"mmsi":265033420,"sog":0.0,"cog":360.0,"navStat":0,"rot":0,"posAcc":true,"raim":false,"heading":295,"timestamp":18,"timestampExternal":1795874718966}},{"mmsi":273336330,"type":"Feature","geometry":{"type":"Point","coordinates":[28.485763,59.679455]},"properties":{"mmsi":273336330,"sog":102.3,"cog":360.0,"navStat":0,"rot":-128,"posAcc":false,"raim":false,"heading":511,"timestamp":41,"timestampExternal":1795874441266}}]}
```
Normalized with `retrieved_at = 2026-11-28T14:07:05Z` (3 rows after dedupe of the repeated `(273336330, t)`; `t` of the first row is `2026-11-28T13:58:32.018Z` = 1795874312018 ms):

| mmsi | t | lat | lon | sog | cog | heading | nav_status |
|---|---|---|---|---|---|---|---|
| 265033420 | 2026-11-28T14:05:18.966Z | 59.751868 | 19.080752 | 0.0 | null | 295.0 | 0 |
| 273336330 | 2026-11-28T14:00:41.266Z | 59.679455 | 28.485763 | null | null | null | 0 |
| 305064300 | 2026-11-28T13:58:32.018Z | 58.048782 | 20.315523 | 12.4 | 205.4 | 205.0 | 0 |

(The implementer must compute the `t` values from the epoch ms with Python and assert those, not these hand-written strings; verify them once.)

`tests/fixtures/ais/vessels_sample.json` (real, trimmed; 3 vessels: normal, padded name, imo 0):
```json
[{"callSign":"9LU2873","destination":"RUULU","draught":86,"eta":764672,"imo":9285835,"mmsi":667002070,"name":"KOUSAI","posType":15,"referencePointA":209,"referencePointB":41,"referencePointC":23,"referencePointD":21,"shipType":80,"timestamp":1795789035760},{"callSign":"SKNW","destination":"","draught":27,"eta":1596,"imo":8224999,"mmsi":265522510,"name":"WAXHOLM 2  ","posType":1,"referencePointA":8,"referencePointB":28,"referencePointC":4,"referencePointD":5,"shipType":60,"timestamp":1795793097813},{"callSign":"OJ7310","destination":"VAASA PILOT CH09","draught":0,"eta":1596,"imo":0,"mmsi":230012280,"name":"PILOT L231","posType":1,"referencePointA":10,"referencePointB":2,"referencePointC":2,"referencePointD":2,"shipType":50,"timestamp":1795790022262}]
```
Normalized static rows: `(667002070, "9285835", "KOUSAI", "9LU2873", 80, "RUULU", 8.6)`, `(265522510, "8224999", "WAXHOLM 2", "SKNW", 60, null, 2.7)`, `(230012280, null, "PILOT L231", "OJ7310", 50, "VAASA PILOT CH09", null)`.

## Errors and edge cases
- 406 (no gzip), 429, 5xx, timeouts, invalid JSON, wrong shape: `AisHttpError`; the poller records `last_error`, backs off, and keeps running. Network errors never kill `run()`.
- A feature with a missing/invalid field is dropped and counted in `NormStats.dropped`; the poller logs the count at INFO when non-zero. A payload with zero valid features is a successful empty poll.
- Clock going backwards or Digitraffic delivering an old `t`: rows with `t <= last_t[mmsi]` are skipped. Future-dated `t` (more than 10 minutes after `clock.now()`) is dropped as invalid.
- `from_ms` larger than everything: Digitraffic returns an empty `features` list; treated as success.
- After a restart the first poll fetches the full set; any overlap with files already written is resolved by `scan_vessel_states` dedupe on `(mmsi, t)`.
- Static endpoint failing never blocks positions, and vice versa; the previously persisted `static.parquet` is kept.
- Corrupt `static.parquet`: treated as empty, replaced on the next successful static poll.
- Datasets are tiny (about 1000 rows per minute, about 1.5 MB per day compressed); no compaction in T21.
- Licence: Digitraffic data is CC BY 4.0; the `source = "digitraffic"` column carries attribution, and the later evidence/provenance code must name "Fintraffic / Digitraffic, CC BY 4.0".

## Tests
All offline: `httpx.MockTransport`, a fake `Clock` (manual `now`/`monotonic`/`sleep` that advances time), `tmp_path`, an autouse fixture that clears `SECLAYER_*` env and `chdir`s to `tmp_path` (as `tests/ingest/test_ingest_poller.py` does). `tests/ingest/ais/conftest.py` has an autouse fixture that monkeypatches `httpx.HTTPTransport.handle_request` (and `httpx.AsyncHTTPTransport.handle_async_request`) to raise `AssertionError("network access in test")`; `MockTransport` is unaffected. Run: `uv run pytest tests/ingest/ais -q`, then the full suite.

`test_ais_normalize.py`
- `test_locations_fixture_normalizes`: sample -> 3 rows (duplicate dropped), schema equals `POSITION_SCHEMA` exactly, values as in the table above (t from epoch ms), `source == "digitraffic"`, `retrieved_at` as given.
- `test_sentinels_become_null`: heading 511, sog 102.3, cog 360, navStat 15 -> null; heading 0 and 359 kept; cog 359.9 kept; sog 0.0 kept.
- `test_heading_out_of_range_null`: heading 360 and -1 -> null.
- `test_bad_features_dropped_not_fatal`: non-Point geometry, lat 91, lon 181, missing `timestampExternal`, mmsi 12345, mmsi 1234567890, mmsi `True`, mmsi as string `"230012280"` (kept) -> only valid rows remain; `NormStats.dropped` matches.
- `test_mmsi_zero_padding_string`: `"012345678"` -> `"012345678"`; `12345678` (8 digits int) -> None.
- `test_future_t_dropped`: `t` > retrieved_at + 10 min dropped.
- `test_vessels_fixture_normalizes`: the three static rows above; `STATIC_SCHEMA`; imo 0 -> null; `draught_m` 8.6 and 2.7 and null for 0; empty destination -> null.
- `test_clean_text`: `"ABC@@@@"` -> `"ABC"`, `"  A   B  "` -> `"A B"`, `"@@@"` -> null, `""` -> null.
- `test_imo_validation`: `1234567` -> `"1234567"`, `123` -> null, `"9285835"` -> `"9285835"`, `12345678` -> null.
- `test_ship_type_zero_null`.
- `test_vessels_duplicate_mmsi_keeps_newest`.
- `test_nav_status_out_of_range`: 16 and -1 -> null; 14 kept; 15 -> null.
- `test_boundaries`: sog 102.2 kept, 102.3 null; lat -90/90 and lon -180/180 kept, lat 90.0001 / lon 180.0001 dropped; heading 359 kept.
- `test_feature_level_mmsi_fallback`: `properties` without `mmsi`, feature-level `mmsi` used.
- `test_timestamp_external_bool_rejected`.
- `test_empty_payload`: `{"features": []}` -> empty frame with the right schema.

`test_ais_client.py`
- `test_headers_sent`: the mock handler asserts `Digitraffic-User == "seclayer/0.1"` and `"gzip" in Accept-Encoding`.
- `test_from_param_passed`: `fetch_locations(1795874000000)` requests `?from=1795874000000`; no `from` when None.
- `test_gzip_body_decoded`: handler returns a gzip-compressed JSON body with `Content-Encoding: gzip`; parsed correctly.
- `test_errors_map_to_ais_http_error`: 406, 429 with `Retry-After: 30` (`retry_after_s == 30.0`), 503, invalid JSON, wrong shape, `httpx.ConnectTimeout` (status None).
- `test_retry_after_http_date_ignored`.

`test_ais_writer.py`
- `test_write_roundtrip_and_schema`: write, read with `pl.read_parquet`, schema equals `POSITION_SCHEMA`.
- `test_layout_and_hour_split`: rows at 13:59 and 14:01 produce one file each in `dt=2026-11-28/hour=13` and `hour=14`, names matching `part-live-<flush_ms>-<8 hex>.parquet`.
- `test_two_flushes_same_instant_do_not_collide`: two writes with the same `flush_at` into the same hour produce two distinct files; both read back.
- `test_atomicity`: if `os.replace` raises, no `*.parquet` and no `.tmp` remain.
- `test_empty_writes_nothing`: returns `[]`, `vessels/` not created.
- `test_scan_range_dedupe_sort`: two files with a duplicate `(mmsi, t)`; the range cuts at `end` exclusive and `start` inclusive; sorted by `(mmsi, t)`; hidden `.tmp` file in the dir is ignored.
- `test_scan_empty`: no files -> empty frame with `POSITION_SCHEMA`.
- `test_scan_naive_datetime_rejected`.
- `test_scan_spans_hours_with_missing_dir`: rows in hours 13 and 15, none in 14 (missing dir); a 13:00-16:00 scan returns both.
- `test_conform_rejects_null_mmsi`.

`test_ais_static.py`
- `test_merge_keeps_latest_per_mmsi`.
- `test_merge_fills_imo_and_name_from_older`; `destination` and `draught_m` are not filled.
- `test_static_roundtrip_atomic`: write/read equal; a failing `os.replace` leaves the old file intact.
- `test_read_static_missing_or_corrupt`: empty frame in both cases.
- `test_read_static_ignores_stale_tmp`: a leftover `.static.parquet.tmp` does not affect `read_static`.

`test_ais_poller.py`
- `test_poll_positions_writes_rows`: transport serves the fixture; `rows_new == 3`; `scan_vessel_states` returns 3 rows; `status().locations.last_ok_at` set, `last_error is None`; `read_status(data_dir)` returns the same.
- `test_second_poll_dedupes`: same payload twice -> second `rows_new == 0`, no new file; a payload with one newer report for an existing mmsi -> `rows_new == 1`.
- `test_incremental_from_used`: first request has no `from`; second request has `from == max_t_ms - 120000`; with `use_from=False` never.
- `test_empty_response_is_success`.
- `test_backoff_on_429_retry_after`: 429 with `Retry-After: 120`; poller returns 0, `last_error` mentions 429, `locations.failed == 1`; `tick()` before the clock advanced by 120 s does not issue a request; after it does. A 5xx sequence produces delays 60, 120, 240, 300 (cap) for the positions interval 60 and `backoff_max_s` 300; a success resets to 60.
- `test_retry_after_capped`: `Retry-After: 99999` -> delay capped at `retry_after_cap_s`.
- `test_error_then_recovery`: `last_error` set after a failure, cleared after the next success.
- `test_static_poll_merges_and_persists`: `poll_static` writes `static.parquet`, `vessels_known == 3`; a second poll with changed destination updates it; a poller created on the same data dir loads the table.
- `test_static_failure_keeps_positions_running`: `/vessels` returns 500, `/locations` 200 -> positions rows written, `vessels.failed == 1` and `locations.last_error is None`.
- `test_tick_schedule`: fake clock: first `tick()` runs static then positions; after +60 s only positions; after +600 s both.
- `test_run_max_ticks_and_stop`: `run(max_ticks=3)` returns; a `stop` event set from the fake clock's `sleep` ends the loop; a final status is written.
- `test_network_error_does_not_raise`.
- `test_future_vessel_does_not_push_from`: poll 1 contains a vessel with `t = now + 9 min` (kept) and a normal one; the next request's `from <= now_ms - 120000`; a vessel with `t = now + 11 min` is dropped and never affects `max_t_ms`.
- `test_write_failure_then_retry_keeps_rows`: `write_positions_atomic` raises `OSError` on poll 1 (`last_error` set, `failed == 1`, no rows, status file updated with the error), succeeds on poll 2 with `rows_new == 3` (not deduped away). A write failure in `poll_static` leaves the old table in memory and on disk.
- `test_unexpected_exception_does_not_kill_run`: a normalize that raises `ValueError` is recorded, `run(max_ticks=2)` returns.
- `test_stop_interrupts_real_sleep`: real `SystemClock`, `stop` set from a `threading.Timer(0.2)`; `run()` returns in under 1 s (positions interval 60).
- `test_static_error_not_cleared_by_positions_success`: `/vessels` 500 then `/locations` 200: `vessels.last_error` still set, `locations.last_error is None`.
- `test_static_backoff_never_below_interval`: `static_interval_s=600`, `/vessels` 500: next due after 600 s, then 600 (not 300); `Retry-After: 900` gives 900.
- `test_status_snapshot_thread_safe`: call `status()` from a second thread while a poll runs (smoke, no exceptions).
- `test_status_file_written_on_failure`: after a 500 the file shows `locations.failed == 1` and a `last_error`.
- `test_restart_full_fetch_duplicates_deduped`: a second poller on the same data dir sends no `from` on its first poll, rewrites the same rows, and `scan_vessel_states` returns each `(mmsi, t)` once.
- `test_deduper_eviction`: after a poll whose newest `t` is 1 h 1 min later, entries older than 1 h are evicted (`len` of the dict), and a returning old mmsi is treated as new.

`test_ais_cli.py`
- `test_once_writes_and_prints`: patch `make_client`/`AisPoller` to use the mock transport (inject through a module-level `_client_factory` hook or `monkeypatch`); `main(["--once", "--data-dir", str(tmp_path)])` returns 0, prints `positions_new=3 vessels=3`, files exist.
- `test_once_returns_1_on_failure`.
- `test_data_dir_from_env`: `SECLAYER_DATA_DIR` used when `--data-dir` is absent.
- `test_bad_args_exit_2`: e.g. `--interval-s 0` or `--interval-s abc` (`SystemExit(2)` from argparse). Positive intervals only.
- `test_flags_static_interval_and_no_from`: `--static-interval-s 5` and `--no-from` reach the settings (inspect via a patched poller factory).
- `test_sigterm_sets_stop`: in the main thread, `main([...])` with a patched poller whose `run` blocks on `stop`; send `os.kill(os.getpid(), SIGTERM)` from a timer; `main` returns 0. From a non-main thread no handler is installed (no exception).
- `test_env_settings`: `SECLAYER_AIS_POSITIONS_INTERVAL_S=30` is read; the `--interval-s` flag overrides it.
`main(argv: Sequence[str] | None = None) -> int` must be importable so tests call it directly (no subprocess).

## Out of scope
- Any detector (`watchlist_vessel`, port disruption), score/confidence, events, evidence, REST/MCP/A2A, `/v1/status` wiring, site registry and port zones, alerts UI, the live runner integration (T24).
- AIS history or backfill; other AIS sources; spoofing and dark-vessel detection.
- OpenSanctions maritime watchlist; flag derivation from MMSI MID (later task).
- Compaction of small Parquet files; retention/cleanup; tile/bbox filtering by port (the full Digitraffic area is stored).
- Changes to existing ingest modules, settings, or `pyproject.toml`.

## Review
CHANGES

1. `from` can lose data (poller step 1). `max_t_ms` is "newest timestampExternal seen". One vessel with a clock up to +10 min ahead (kept by the 10-min rule) pushes `from` into the future, so for minutes every normal report is filtered out server-side. A dropped far-future row (if counted before the drop) would be worse. Fix: compute `max_t_ms` only from kept (post-validation) rows, and use `from_ms = min(max_t_ms, clock.now_ms) - from_overlap_s*1000`. Add a test with one future-dated vessel and a normal vessel in the next poll.
2. Thread killer: `poll_positions`/`poll_static` only catch `AisHttpError`. A disk error from `write_positions_atomic`/`write_static_atomic`, or an unexpected normalize exception, ends the T24 thread silently. Fix: catch `Exception` in both polls, record it as `last_error`, count it as failed, and back off. Advance `last_t`/`max_t_ms` only after the write succeeded, so the retry is not deduped away (the aircraft poller keeps its buffer for this reason). Add a test where the write raises on poll 1 and succeeds on poll 2 with `rows_new == 3`.
3. Stop semantics: `run()` defaults to `SystemClock()`, whose `sleep` waits on its own private event, not on the `stop` passed to `run`. Setting `stop` in the layer would not interrupt a 60 s sleep. Fix: in `run`, wait with `stop.wait(delay)` (or build `SystemClock(stop)` when no clock is injected), check `stop` between the static and positions steps, and document that an in-flight request can last up to `request_timeout_s`. Say whether `run()` closes the client and writes the final status in a `finally`. The CLI signal handler must install only in the main thread. Add a test with the real `SystemClock` and `stop` set from another thread (returns in <1 s).
4. Status interface does not fit T24. (a) `AisStatus` is a plain dataclass, but T24 reads a file in another module and needs `read_status`/`status_path` and a Pydantic model (`_Base`, `UtcDatetime`) like `ingest/status.py`; specify them. (b) A single `last_error` shared by two endpoints is ambiguous (a positions success should not clear a static error). Use `positions_last_error` and `static_last_error`, with `last_error` as a derived property or field. (c) The status file is written only on a positions success (step 3); failures never reach `/v1/status`. Write it after every poll outcome, including `poll_static`. (d) `status()` can be called from another thread while the poller mutates counters; build the snapshot under a `threading.Lock`.
5. File-name collision can overwrite data. `part-<run_id>-<n>`: the counter is described as per-process, but the test expects `000000` and `000001` within one call. If the poller passes a fixed `run_id` and `n` restarts per call, `os.replace` silently overwrites an earlier flush. Fix: make `n` a counter that is never reused for a given `run_id` (an instance counter in the poller, or a fresh `run_id` per flush such as `<flush_ms>-<uuid8>`). Avoid a module-global counter (not thread-safe, leaks state between tests). Add a test that two flushes with the same `run_id` do not collide.
6. Backoff below the normal interval for static: `delay = min(backoff_max_s, interval*2**(failures-1))` gives 300 s for `static_interval_s=600`, so a failing `/vessels` is retried faster than the healthy cadence. Fix: `delay = max(interval, min(backoff_max_s, interval*2**(failures-1)))`. The positions numbers (60, 120, 240, 300) stay the same. Add a static backoff test.
7. Future-date rule is missing from the normalize rules (only in Edge cases and a test), and `timestampExternal` of type bool passes "int". Add rule 3b: drop `t > retrieved_at + 10 min`, and reject bool.
8. Offline guarantee: the CLI test hook (`_client_factory`) leaves the default path with a real client. Add an autouse fixture that makes any real `httpx.HTTPTransport.handle_request` raise, so a missed injection fails instead of hitting the network.
9. Test gaps: restart (new poller, full fetch, duplicates deduped by `scan_vessel_states`); deduper eviction at 1 h; `nav_status` 16/-1; boundaries sog 102.2/lat ±90/lon ±180; feature-level `mmsi` fallback; `--static-interval-s`/`--no-from`; SIGTERM/stop in the CLI; `scan` over a range spanning several hour dirs plus a missing hour dir; `read_static` ignores a stale `.static.parquet.tmp`; the status file is updated on failure.

Nits (non-blocking)
- Specify `Float64`/`Int8`/`Int16` construction with an explicit `schema=` and `strict=False`, and epoch ms to `Datetime("us","UTC")` (ms to us cast), since the tests compare schemas exactly.
- Digitraffic data arrives with ingest latency; a report older than `from` at fetch time is never seen. Note it in the limits (the 120 s overlap covers typical lag).
- `static.parquet` has a single writer; say that a CLI process and the layer must not run against the same data dir together (or accept last-writer-wins).
- Directory fsync after `os.replace` is not mentioned (the aircraft writer does not do it either, so consistent).
- `ship_type` should reject bool and non-int types like `imo` does.


### Round 2
APPROVE

All 9 issues and the nits are resolved (checked in the revised spec): `max_t`/`from` capped at now and fed only by kept, written rows; poll bodies catch `Exception` and commit state only after a successful write; `SystemClock(stop)` plus `poller.stop`, final status in `finally`; Pydantic per-endpoint status with `read_status`, written after every outcome, snapshot under a lock; collision-free `part-live-<flush_ms>-<uuid8>` names; `max(interval, ...)` backoff; future-date rule 3b and bool rejection; network-block conftest; the added tests cover the earlier gaps.

Nits (non-blocking)
- `from` is now capped by `clock.now()`, so a clock set far behind real time would re-request a lot of rows; harmless (dedupe handles it).

## Deviations
- `tests/ingest/ais/__init__.py` not created (`tests/ingest/` has none). Shared test helpers (FakeClock, mock server, `mkpoller`) live in `conftest.py` as fixtures/classes; tests import `FakeClock`, `LOCATIONS`, `VESSELS`, `BASE` from `conftest`.
- `NormStats.dropped = rows_in - rows_out`, so in-payload duplicates (same `(mmsi, t)`, or same vessel mmsi) count as dropped, not only invalid rows (fixture: 4 in, 3 out, 1 dropped).
- Extra tests beyond the list: `test_5xx_delay_sequence_and_reset` (60/120/240/300/300 then back to 60), `test_static_write_failure_keeps_old_table`, `test_no_handler_from_non_main_thread`.
