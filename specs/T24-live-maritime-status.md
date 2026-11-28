# T24 Live maritime loop, vessel demo replay, `/v1/status`, MCP `get_status`, A2A text additions
Status: done
Brief: The layer process ingests Digitraffic AIS and runs the `watchlist_vessel` detector on a live loop (events reach webhooks and A2A watches), can emit a labelled synthetic vessel event (`--demo-replay-vessel`), and serves a cheap, cached live snapshot (`GET /v1/status`, MCP `get_status`, A2A `status`).

Two parts with disjoint file lists, implementable in parallel (they only meet through files on disk and `app.state.live_runner`):
- **T24a** live runner maritime loop + `--demo-replay-vessel` (writes events).
- **T24b** status snapshot: REST, MCP, A2A (reads state).

## Goal
CLAUDE.md §4.5: "monitor different ports and airports in real time". After T20/T21/T22/T23 all parts exist but nothing runs the vessel pipeline inside the layer process, and nothing summarises live state. T24a wires AIS ingest + vessel detection into the existing `LiveRunner` lifecycle (same stop event, same `_DispatchStore` + dispatcher path as aircraft). T24b exposes a live snapshot for the monitoring board (T25) and for agents.

## Dependencies (names to verify against merged code; record differences under Deviations)
- T20 (landing now, `src/seclayer/live_runner.py`): shared `SiteRegistry` (`runner.registry`), `app.state.live_runner = runner` set in `start()`, `runner.airfield_poll_status() -> dict[icao, {radius_nm, last_poll_at, last_success_at, provider, rows_new, ok, consecutive_failures}]`. **T24a edits `live_runner.py` after T20 is committed**; do not start T24a before that, and rebase on T20's final shape (the T20 `_sync_points`, `_status`, `LiveRunner.__init__(…, registry=)` stay as they are).
- T21 `seclayer.ingest.ais`: `AisPoller(settings, data_dir, *, client, clock, stop)`, `.tick()`, `.status() -> AisStatus`, `.close()`, `AisSettings()`, `make_client(settings)`, `read_status(data_dir)` (file `data/status/ais_ingest.json`), `scan_vessel_states(data_dir, start, end)`, `read_static(data_dir)`.
- T22 `seclayer.watchlist.vessels`: `load_vessel_watchlist(data_dir)`, `load_vessel_watchlist_meta(data_dir)`, `synthetic_vessel_watchlist(now)`, `VESSEL_WATCHLIST_SCHEMA`.
- T23 (spec in revision, code not yet written; design against these names): `seclayer.detectors.watchlist_vessel`: `run_detection(states, static, watchlist, ports, store, *, run_id, evidence=None, detected_at=None, watchlist_meta=None, bypass_guard=False) -> RunReport(candidates, suppressed_by_guard, inserted, events)`, `synthetic_vessel_replay_states(now, port, n=12)`, `synthetic_vessel_static(now)`, `SYNTHETIC_RUN_PREFIX`, `haversine_nm_expr(lat0, lon0)`; `seclayer.detectors.port_status.port_status(states_recent, static, watchlist, ports, now, *, window=NOW_WINDOW) -> list[PortStatus]` with `.as_dict()` keys `locode, name, vessels_now, underway, at_anchor, moored, watchlisted_now, last_position_at`. `ports` are any objects with `locode, name, lat, lon, radius_nm` (`PortSite`, `CatalogPort` both qualify).
- T19 `seclayer.sites`: `SiteRegistry.list_airfields/list_ports/get_port/revision`, `load_port_catalog()`; T18 schema v1.

---
# T24a Live runner: AIS thread, vessel detection loop, `--demo-replay-vessel`

## Files (T24a)
- create: `src/seclayer/live_maritime.py` (class `MaritimeLoop`, all new logic; keeps `live_runner.py` changes small)
- modify: `src/seclayer/live_runner.py` (config fields, wiring, CLI flags, demo vessel replay hook) — **after T20**
- create: `tests/test_live_maritime.py`
- modify: `docs/demo/RUNBOOK.md` (append a short "Maritime live loop and vessel demo" section: flags, the one-writer rule, expected log lines)
- do NOT touch: `src/seclayer/api/*`, `a2a_agent/*` (T24b), `ingest/ais/*`, `detectors/*`, `watchlist/*`, `sites.py`, existing tests (`tests/test_live_runner*.py` must pass unchanged).

## Interfaces (T24a)

### `LiveRunnerConfig` (add fields; existing ones unchanged)
```python
ais: bool = False                       # run the AIS thread + vessel detection. Default False so existing tests/constructors never open a network client; main() sets it to `not args.no_ais`
vessel_lookback: timedelta = timedelta(hours=6)   # must be > 0
demo_replay_vessel: str | None = None   # port LOCODE for the synthetic vessel event; None = off. Independent of `ais`
# demo_replay_delay_s / demo_replay_every_s are SHARED with the aircraft demo (one pair of flags; each demo keeps its own due time)
```
### `LiveRunner.__init__` (add keyword-only args)
```python
ais_settings: AisSettings | None = None          # None -> AisSettings()
ais_client: httpx.Client | None = None           # tests inject httpx.Client(transport=MockTransport(...)); None -> AisPoller makes its own
```
Validation in `__init__` (after the existing checks): `vessel_lookback <= 0` -> `ValueError("vessel_lookback must be positive")`. If `demo_replay_vessel` is not None: upper-case it, require `^[A-Z]{2}[A-Z0-9]{3}$` and that `registry.get_port(l) is not None or l in load_port_catalog()`, else `ValueError(f"unknown port: {l}")`; delay/every validated with the same rule as the aircraft demo; log WARNING `"DEMO REPLAY ENABLED: synthetic watchlist_vessel event for %s (SYNTHETIC, not a real detection) after %.0f s, ..."`. The aircraft demo code path (`_maybe_demo_replay`, `_demo_due`, its validation) is not modified. The ONLY change in the aircraft `_run` is the wait computation: the existing `if self._demo_due is not None: wait = min(...)` becomes a loop over `(self._demo_due, self._demo_vessel_due)` taking the minimum of the non-None dues, plus one added call `self._maybe_demo_vessel_replay()` after `_maybe_demo_replay()`; this is needed so the single runner thread wakes for either demo. With no vessel demo the behaviour is identical; the existing aircraft demo tests are the guard.

### `MaritimeLoop` (live_maritime.py)
```python
class MaritimeLoop:
    def __init__(self, *, app, registry: SiteRegistry, data_dir: Path, ais_settings: AisSettings,
                 stop: threading.Event, clock: Clock, run_id: str,
                 lookback: timedelta = timedelta(hours=6), ais_client: httpx.Client | None = None,
                 tick_sleep_s: float = 1.0) -> None
    def start(self) -> None            # thread "seclayer-ais", daemon=False
    def join(self, timeout: float) -> bool   # True when the thread is gone
    def step(self) -> bool             # one iteration, synchronous (tests call it): returns True when a detection ran
    @property
    def watchlist_loaded(self) -> bool
```
`app` supplies `app.state.event_store`, `.evidence_store`, `.dispatcher` (read at use time, not cached at construction). The loop owns one `AisPoller(ais_settings, data_dir, client=ais_client, clock=clock, stop=stop)`; it never calls `poller.run()` (that sleeps on private due times).

## Behaviour (T24a)

### Thread and shutdown
1. `LiveRunner.start(app)` (after T20's existing order, after the aircraft thread is started): if `config.ais`, build `MaritimeLoop(... stop=self._stop, clock=self.clock ...)` and `start()` it. A failure to construct/start it is logged with `log.exception` and must not stop the aircraft runner (`self._maritime = None`).
2. `LiveRunner.close()`: `self._stop.set()`, then join the aircraft thread as today, then `self._maritime.join(timeout=max(30.0, ais_settings.request_timeout_s + 5))`. Total shutdown stays fast because every sleep goes through `clock.sleep` bound to the stop event and detection is skipped once stop is set (below). If the AIS thread is still alive after the timeout log ERROR `"AIS thread shutdown timed out"` (same as the aircraft thread) and continue.
3. Thread body `_run`:
   ```
   try:
       while not stop.is_set():
           try: self.step()
           except Exception: log.exception("maritime loop step failed"); clock.sleep(5.0)   # never kill the thread
           else: clock.sleep(tick_sleep_s)                                                   # 1 s: AisPoller.tick is a no-op until an endpoint is due
   finally:
       poller.close()
   ```
   `clock.sleep(x)` returns early when `stop` is set (it is `SystemClock(self._stop)` in production).

### `step()` (the testable unit)
```
before = poller.status().locations.ok
poller.tick()                                   # static poll if due, then positions poll if due (own interval/backoff)
if stop.is_set(): return False
after = poller.status().locations.ok
if after == before: return False               # nothing new (not due, or the poll failed -> no detection on stale data)
self._detect(); return True
```
AIS ingest runs even when the watchlist is missing or there are no ports (`_detect` just returns).

### `_detect()`
1. `now = clock.now()`. `ports = registry.list_ports()` fresh every call (registry changes apply at the next positions cycle; no revision tracking needed). Empty -> `log.info("no monitored ports; vessel detection idle")` once per change of emptiness, return.
2. Watchlist (reloaded on change): each call `stat` `vessel_watchlist_path(data_dir)` (T22). If the file is missing: `self._watchlist = None`, log ERROR once per failure episode (not per cycle), return (ingest keeps running; detection off until the file appears). If `st_mtime_ns` differs from `self._watchlist_mtime` (or nothing loaded yet), reload `load_vessel_watchlist` + `load_vessel_watchlist_meta` (on exception: keep the previous list if any, log ERROR once per mtime value, remember that mtime so a broken file is not re-read every minute) and log INFO `"vessel watchlist reloaded: %d rows"`. There is no retry timer; the stat is one syscall per positions cycle. Empty frame is valid (loaded, nothing to match).
3. Bounded scan (do NOT use `scan_vessel_states` here: it dedupes and sorts the whole-coverage frame before any predicate can apply, about 5 M rows for 6 h). `static = read_static(data_dir)`. Candidate MMSIs = `watchlist["mmsi"]` (non-null) UNION `static.filter(imo in watchlist["imo"] non-null)["mmsi"]`; empty set -> return. Port boxes: for each port `dlat = 1.05 * radius_nm / 60.04 + 0.01`, `dlon = dlat / max(cos(radians(lat)), 0.05)`; box = `(lat0-dlat, lat0+dlat, lon0-dlon, lon0+dlon)`. Private helper `_scan_candidates(data_dir, start, end, mmsis, boxes) -> pl.LazyFrame` in live_maritime.py: list the same hourly files as `scan_vessel_states` (`data/vessels/dt=YYYY-MM-DD/hour=HH/*.parquet`, skipping dot-files; import `_hour_dir` from `seclayer.ingest.ais.writer`), `pl.scan_parquet(files, schema=POSITION_SCHEMA)`, then `.filter(t in [start,end) & mmsi.is_in(mmsis) & any_horizontal(box predicates))` and ONLY THEN `.unique(["mmsi","t"], keep="first", maintain_order=True).sort("mmsi","t")`. No files -> `empty_positions().lazy()`. The result is a subset of `scan_vessel_states` restricted to candidates inside any port box (equivalence is tested); `run_detection` still does the exact haversine zone check. `start = now - lookback`, `end = now + 1 s`.
4. `adapter = _DispatchStore(app.state.event_store)` — a **new adapter per call** (this thread is separate from the aircraft thread; never share `.new` lists). `run_detection(states, static, watchlist, ports, adapter, run_id=self.run_id, evidence=app.state.evidence_store, detected_at=now, watchlist_meta=meta)` (guard on; T23's 24 h continuation guard prevents re-alerting a vessel that stays in port).
5. `app.state.dispatcher.dispatch(adapter.new)` (webhooks + A2A watch listener, same call as the aircraft path), only for events newly committed. Log INFO `"vessel detection: ports=%d candidates=%d inserted=%d suppressed=%d in %.1f s"`; WARNING when duration > 20 s (lookback scan too heavy).
6. Whole body in `try/except Exception: log.exception("vessel detector failed")` so a detector bug never stops AIS ingest. The positions/static ingest status file (`data/status/ais_ingest.json`) is written by the poller itself (T24b reads it).

### `--demo-replay-vessel [LOCODE]`
CLI: `parser.add_argument("--demo-replay-vessel", nargs="?", const="FIHEL", metavar="LOCODE")` (flag alone = FIHEL). Reuses `--demo-replay-delay-s` (default 60) and `--demo-replay-every-s`.
Runner thread (not the AIS thread, so it works with `--no-ais` and without a watchlist file): add `_demo_vessel_due` next to `_demo_due`; `_run` sets both dues at start; the wait computation becomes `min` over the interval and every non-None due; after `_cycle()` call `self._maybe_demo_replay()` (unchanged) and new `self._maybe_demo_vessel_replay()`:
```
port = registry.get_port(l) or load_port_catalog()[l]      # load_port_catalog() is a dict keyed by LOCODE (verified in sites.py); the entry satisfies PortLike
adapter = _DispatchStore(app.state.event_store); now = clock.now()
run_detection(synthetic_vessel_replay_states(now, port), synthetic_vessel_static(now), synthetic_vessel_watchlist(now), [port],
              adapter, run_id=f"{SYNTHETIC_RUN_PREFIX}{now:%Y%m%dT%H%M%S}", evidence=app.state.evidence_store,
              detected_at=now, bypass_guard=True)
app.state.dispatcher.dispatch(adapter.new)
log.warning("demo replay: SYNTHETIC vessel event(s) emitted=%d dispatched=%d port=%s", ...)
```
Exceptions: `log.exception("demo vessel replay failed")`, never propagate. `bypass_guard=True` as the aircraft demo, so repeats with `--demo-replay-every-s` are not swallowed. The event carries T23's `SYNTHETIC: ` summary prefix and `synthetic-` run id; do not alter it.

### CLI (main)
Add `--no-ais` (store_true) and `--vessel-lookback-h` (float, default 6, `> 0` else argparse error). Build `LiveRunnerConfig(..., ais=not args.no_ais, vessel_lookback=timedelta(hours=args.vessel_lookback_h), demo_replay_vessel=args.demo_replay_vessel, ...)`. Extension order in `main` unchanged (A2A before runner). `LiveRunner` must not run two writers on one data dir: a separately started `python -m seclayer.ingest.ais` on the same `data/` conflicts (static.parquet single writer); document in RUNBOOK ("use `--no-ais` when the standalone AIS ingest runs").

## Data example (T24a)
`python -m seclayer.live_runner --demo-replay-vessel --demo-replay-delay-s 20 --demo-replay-every-s 45` with the default registry (ports FIHEL, FIHMN, …): after 20 s the log shows `demo replay: SYNTHETIC vessel event(s) emitted=1 dispatched=1 port=FIHEL`; a webhook subscription with `filter {"mmsi": ["999000001"]}` receives `{"event": {"type": "watchlist_vessel", "domain": "maritime", "subject": {"kind": "vessel", "mmsi": "999000001", "port": "FIHEL", ...}, "summary": "SYNTHETIC: ..."}}`. With the real feed on: each positions cycle (60 s) is followed by `vessel detection: ports=6 candidates=0 inserted=0 suppressed=0 in 0.4 s`.

## Errors and edge cases (T24a)
- Digitraffic down: `tick()` records the failure and backs off itself; `locations.ok` does not change, so no detection runs; the loop keeps ticking every second without busy work.
- No `data/vessel_watchlist.parquet`: one ERROR line per failure episode (not per cycle), AIS ingest and static refresh continue, `watchlist_loaded` False; the file appearing or changing is picked up on the next positions cycle.
- A positions poll that returns zero features still counts as success (`locations.ok` increments), so detection keeps running on an empty feed (tested).
- `--no-ais` with `--demo-replay-vessel`: demo still fires (needs only registry/catalog + stores).
- Port removed at runtime between cycles: simply absent from the next `list_ports()`.
- Unknown demo LOCODE: `ValueError` at construction (CLI exits non-zero with the message).
- Detector and demo exceptions are logged and swallowed; `step()` may raise only for poller internals, caught by `_run`.
- Clock: all times from the injected `Clock`; tests use a fake clock.

## Tests (T24a) — `tests/test_live_maritime.py`, offline
Helpers: a `FakeClock` (monotonic/now/sleep that advances time), `httpx.MockTransport` serving `/locations` (GeoJSON with one listed vessel inside a test port zone, plus others) and `/vessels` (use the T21 test fixtures/shape in `tests/ingest/ais/`), a hand-built watchlist parquet from `VESSEL_WATCHLIST_SCHEMA` in `tmp_path`, `SiteRegistry` on `tmp_path` with a single port, `create_app(Settings(data_dir=tmp_path, api_key=...), site_registry=registry)`.
- `test_step_runs_detection_only_after_new_positions`: first `step()` -> True (one `watchlist_vessel` event stored, dispatched once); immediate second `step()` (positions not due) -> False and no detector call; after the fake clock passes the interval and the same feed repeats -> either False or True but `inserted` stays 0 (guard).
- `test_failed_positions_poll_skips_detection`: transport returns 503 -> `step()` False, no events, no exception.
- `test_missing_watchlist_keeps_ingest_running`: no watchlist file -> `step()` ingests (position Parquet written, `ais_ingest.json` has `locations.ok == 1`), no event, `watchlist_loaded` False, one error log record; creating the file -> the next successful cycle detects (no waiting period).
- `test_watchlist_reloaded_on_mtime_change`: first cycle with list A (X listed); rewrite the parquet with Y listed (force a different `st_mtime_ns` via `os.utime`) -> next cycle detects Y without restart; a corrupt rewrite keeps list A and logs one error (not one per cycle).
- `test_zero_feature_positions_poll_counts_as_ok`: `/locations` returns an empty FeatureCollection -> `locations.ok` increments and `step()` returns True (detector ran, nothing found).
- `test_scan_candidates_equals_filtered_scan_vessel_states`: random frame with listed and unlisted vessels inside and outside a port box: `_scan_candidates(...).collect()` equals `scan_vessel_states(...)` filtered to candidate MMSIs inside a box (same rows, same order).
- `test_scan_candidates_is_fast`: about 500 000 synthetic position rows (5 000 MMSIs x 100 rows over 3 hourly files, 3 listed, 2 ports): `_scan_candidates(...).collect()` plus the `run_detection` call complete in < 2 s (generous bound; time only these, not the poller).
- `test_no_ports_idle`: registry without ports -> ingest runs, no detector call.
- `test_event_reaches_webhook_and_watch`: `app.state.dispatcher.add_listener(captured.append)` (pattern of `tests/a2a/test_dispatcher_listener.py`); after `step()` the listener got the same event id that is in the store; a real subscription (`filter {"port": ["FIHEL"]}`) receives a signed delivery (follow `tests/api/test_api_webhooks.py` helpers); with `mount_a2a` a registered watch `EventFilter(mmsi=[...])` receives the event on its queue (use the loop-binding pattern of `tests/a2a/test_a2a_watch.py`; if too heavy, assert through the listener only and say so under Deviations).
- `test_detector_exception_does_not_stop_loop`: monkeypatch `run_detection` to raise -> `step()` returns True, error logged, ingest data intact.
- `test_thread_starts_and_stops_fast`: `LiveRunner` with `ais=True`, injected `ais_client` (MockTransport), fake aircraft provider, `SystemClock`; `runner.start(app)`; wait until `ais_ingest.json` exists; `runner.close()` returns in < 3 s and `threading.enumerate()` has no `seclayer-ais`.
- `test_ais_disabled_by_default`: `LiveRunnerConfig().ais is False`; `start()` creates no AIS thread; with `--no-ais` equivalent (`ais=False`) the aircraft loop is unaffected (existing tests stay green).
- `test_demo_replay_vessel_emits_labelled_event`: `LiveRunner(..., config demo_replay_vessel="FIHEL", delay 0, every None)` on a fake clock; run `_maybe_demo_vessel_replay()` once -> exactly one event, `type == watchlist_vessel`, summary starts `"SYNTHETIC: "`, `run_id` starts `synthetic-`, dispatched to the listener and to a webhook subscription; again with `every` set -> a second event (guard bypassed) and `_demo_vessel_due` rescheduled by `every`.
- `test_demo_vessel_works_without_ais_and_watchlist_file` and `test_demo_vessel_unknown_port_raises` (`ValueError`), `test_demo_vessel_default_locode_cli` (`parse_args` of `--demo-replay-vessel` alone gives `"FIHEL"`; with value `FIHMN` gives that; `--vessel-lookback-h 0` is an argparse error). To make `main()` testable, factor the parser into `build_parser()` in `live_runner.py` (no behaviour change).
- `test_aircraft_demo_unchanged`: the existing aircraft demo tests pass unmodified; with both demos on, both events fire and wake-up waits use the nearest due time.

## Out of scope (T24a)
Port baselines, `port_disruption`, AIS history, backtest, SSRF screening, running AIS as a separate process, per-port radius edits (registry), restart-safe state.

---
# T24b `/v1/status`, MCP `get_status`, A2A `status` and text additions

## Files (T24b)
- create: `src/seclayer/api/status.py` (Pydantic models, `build_status`, `StatusCache`, `status_text`)
- modify: `src/seclayer/store.py` (add `EventStore.count_by` only), `tests/test_store.py` (its test)
- create: `src/seclayer/api/routes_status.py` (the route; same pattern as `routes_sites.py`: imports `protected` from `routes`)
- modify: `src/seclayer/api/app.py` (one import line `import seclayer.api.routes_status  # noqa: F401` next to the `routes_sites` one, BEFORE `include_router`)
- modify: `src/seclayer/api/mcp_server.py` (tool `get_status`)
- modify: `src/seclayer/a2a_agent/parser.py`, `executor.py`, `card.py`
- create: `tests/api/test_api_status.py`, `tests/a2a/test_a2a_status.py`
- modify: `tests/api/test_api_mcp.py` (expected tool set gains `get_status`), `tests/a2a/test_a2a_parser.py` (new cases; the existing `for ex in EXAMPLES` loop must still pass)
- do NOT touch: `live_runner.py`, `live_maritime.py`, `routes.py`, `schemas.py`, detectors, ingest, the rest of `store.py`.

## Interfaces (T24b)

### REST `GET /v1/status` (X-API-Key, no query parameters: `strict_query(frozenset())`)
Response model `StatusOut` (all fields always present, nulls kept; `json_response`):
```python
class FeedOut(BaseModel):    name: str; domain: Literal["air","maritime"]; last_ok_at: UtcDatetime | None; last_error: str | None
class AirfieldStatusOut(BaseModel):
    icao: str; name: str; last_poll_at: UtcDatetime | None
    aircraft_now: int | None; movements_last_hour: float | None; expected_movements: float | None; ratio: float | None
    baseline_status: Literal["ok","no_baseline"]; events_24h: int
class WatchedVesselOut(BaseModel): mmsi: str; name: str | None; risk: str | None
class PortStatusOut(BaseModel):
    locode: str; name: str; last_poll_at: UtcDatetime | None
    vessels_now: int; underway: int; at_anchor: int; moored: int
    watchlisted_now: list[WatchedVesselOut]; events_24h: int
class StatusOut(BaseModel): generated_at: UtcDatetime; feeds: list[FeedOut]; airfields: list[AirfieldStatusOut]; ports: list[PortStatusOut]
```
### status.py
```python
STATUS_TTL_S = 10.0
def build_status(state, now: datetime | None = None) -> StatusOut      # `state` = app.state; pure of caching, may do file IO
class StatusCache:
    def __init__(self, ttl_s: float = STATUS_TTL_S, clock: Callable[[], float] = time.monotonic) -> None
    def get(self, state) -> StatusOut          # single-flight, thread-safe
def get_status_cached(state) -> StatusOut      # lazily creates state.status_cache (module lock) and calls get
def status_text(status: StatusOut) -> str      # human summary for A2A
```
### Threading (blocking IO off the event loop)
`build_status` does Polars scans, baseline reads and file reads while `StatusCache.get` may hold a lock, so it must never run on the event loop. The route is a plain `def` (like `routes_sites.py`; FastAPI runs it in the threadpool) and calls `get_status_cached` directly; it is NEVER `async def`. MCP `get_status` (async) and the A2A executor wrap the call with `await asyncio.to_thread(get_status_cached, state)`. Waiters blocked on the cache lock after a failed compute retry serially (acceptable).
### MCP
`get_status()` — no arguments, read-only. Returns `CallToolResult(content=[TextContent(text=json.dumps(dump, separators=(",", ":")))], structuredContent=dump)` where `dump = status.model_dump(mode="json")`; annotated `Annotated[CallToolResult, dict]` like `query_events`. Runs `get_status_cached` via `asyncio.to_thread`. Same content as REST (same cache).
### A2A
- Parser: `Skill = Literal["query_events","explain_event","watch","status"]`; `SkillRequest(skill="status")` (filter/event_id None).
- Card: a fourth skill `status` always listed (not gated by `watch_enabled`), name "Live status", description "Live snapshot of monitored airfields and ports: feed health, current counts, baseline ratio, watchlisted vessels, events in the last 24 h.", examples `["status", '{"skill":"status"}']`. Add optional `tags` argument to `_skill` (default unchanged `["events","air"]`; status uses `["status","air","maritime"]`).
- Executor: `status` branch -> `status = await asyncio.to_thread(get_status_cached, self._app.state)`; `updater.add_artifact([new_text_part(status_text(status)), new_data_part(status.model_dump(mode="json"))], name="status")`; then `updater.complete`. Same try/except wrapper as the other skills.

## Behaviour (T24b)

### `build_status(state, now)`
`now = now or utcnow()`; `data_dir = state.settings.data_dir`; `registry = state.site_registry`; `runner = getattr(state, "live_runner", None)`.
1. **feeds** (always these two, in this order):
   - `{"name": "adsb", "domain": "air"}`: from `seclayer.ingest.status.read_status(data_dir)`: `last_ok_at = last_ingest_at`; `last_error = "all providers in cooldown"` if `providers` is non-empty and every `state == "cooldown"`, else None. File missing/unreadable: `last_ok_at None`, `last_error "no status yet"`.
   - `{"name": "digitraffic", "domain": "maritime"}`: if `runner is not None and not runner.config.ais` (live runner running with `--no-ais`): `last_ok_at` from the AIS status file if present (a standalone ingest may be writing it), and `last_error = "ais ingest not running"` when the file is missing or its `locations.last_ok_at` is older than 5 minutes (a fresh file from a standalone ingest still shows ok); no new keys. Otherwise: from `seclayer.ingest.ais.status.read_status(data_dir)`: `last_ok_at = status.locations.last_ok_at`, `last_error = status.last_error` (the model's property). Missing file: `None`, `"no status yet"`.
2. **airfields**, one entry per `registry.list_airfields()` in registry order:
   - `last_poll_at`: `runner.airfield_poll_status().get(icao, {}).get("last_poll_at")` when `runner` has that method; else `None` (plain API without the live runner, or airfield not polled yet). Never raise if the attribute is missing (`getattr`).
   - `aircraft_now`: ONE scan for all airfields: `scan_states(data_dir, now - 120 s, now + 1 s)` (`seclayer.ingest.writer`), `.select(icao24, lat, lon)`, then per airfield `haversine_nm_expr(lat0, lon0) <= radius_nm`, `n_unique(icao24)` (null lat/lon dropped). A read error -> all `None` + `log.warning`. Zero rows is a real 0 (staleness is visible through `feeds`/`last_poll_at`, not hidden by nulls).
   - Baseline: `source = state.baselines or default_baseline_source(data_dir)` (as `routes._baseline_series`; do NOT call the `lookup_airfield`-gated `_baseline_series`, runtime-added custom airfields must work). `df = source.read(icao, "movements_per_hour", now - 6 h, now)`. Last row by `t` with `t <= now` -> `movements_last_hour = round(observed, 1)`, `expected_movements = round(expected, 1)`, `ratio = None if expected == 0 or NaN else round(ratio, 2)`, `baseline_status = "ok"`. Empty frame, `source is None` or any exception (log at DEBUG/WARNING) -> all four `None`/`"no_baseline"`. A fresh runtime-added airfield therefore shows `no_baseline` (CLAUDE.md §4.5 limit).
   - `events_24h`: see step 4.
3. **ports**, one per `registry.list_ports()`:
   - `last_poll_at`: AIS positions feed `locations.last_ok_at` from the AIS status file (the same for all ports: Digitraffic is one whole-coverage poll); `None` if the file is missing.
   - Counts/watchlist: `ps = port_status(states, static, watchlist, ports, now)` with `states = scan_vessel_states(data_dir, now - NOW_WINDOW - 1 min, now + 1 s).collect()`, `static = read_static(data_dir)`, `watchlist = load_vessel_watchlist(data_dir)` (any exception -> an empty frame built from `VESSEL_WATCHLIST_SCHEMA`, so counts still work and `watchlisted_now` is `[]`). Take `p.as_dict()`, drop `last_position_at`, map `watchlisted_now` to `WatchedVesselOut`. A read error in the vessel scan -> zero counts for all ports, `log.warning`.
4. **events_24h**: `flt = EventFilter(since=now - 24 h)`; `air = store.count_by("subject_airfield", flt)`, `sea = store.count_by("subject_port", flt)` (two Polars group-bys, no event parsing; events without that field, e.g. `watchlist_flight`, are in no site's count). `EventStore.count_by(column, flt=None) -> dict[str, int]`: `column` must be `subject_airfield` or `subject_port` (else `ValueError`); `_scan(files).filter(_filter_expr(flt)).filter(col.is_not_null()).group_by(col).agg(pl.len())`; no files -> `{}`. `since` matches events whose `[time.start, time.end]` overlaps the last 24 h (contract semantics), so an event that started earlier and is still open counts. Missing keys -> 0.
5. Never raises for missing files, missing runner or empty registry (all lists may be empty). Returns `StatusOut(generated_at=now, ...)`.

### Caching
`StatusCache.get`: under one `threading.Lock` (single-flight: concurrent callers wait for the in-progress compute and reuse its result): if a cached value exists, its age `< ttl_s` (by injected `clock`) and `state.site_registry.revision` equals the revision recorded at compute time -> return it; else `build_status(state)`, store with `clock()` and the revision read BEFORE computing. So a site add/remove shows immediately and everything else is at most 10 s old; `generated_at` is the compute time, which is how a client sees the age. A `build_status` exception propagates and does not poison the cache (previous value kept for the next call to retry). The cache object lives on `state.status_cache`; REST and MCP and A2A all go through `get_status_cached`.

### `status_text` (A2A text part; deterministic, no timestamps beyond `generated_at`)
```
Status at 2026-11-28T14:05:10Z.
Feeds: adsb ok (last 2026-11-28T14:05:02Z); digitraffic ok (last 2026-11-28T14:05:01Z).
Airfields:
- EKCH Copenhagen: 31 aircraft now, 22 movements last hour vs 25.4 expected (x0.87), 0 events in 24 h.
- EFHK Helsinki-Vantaa: 12 aircraft now, no baseline yet, 0 events in 24 h.
Ports:
- FIHEL Helsinki: 14 vessels now (6 underway, 2 at anchor, 5 moored), watchlisted now: none, 0 events in 24 h.
- FIHMN Hamina: 9 vessels now (...), watchlisted now: GEFEST (MMSI 273272850, shadow_fleet), 1 events in 24 h.
```
Feed rendering: `last_error` set -> `{name} error: {last_error} (last ok {last_ok_at or 'never'})`; else `last_ok_at` set -> `{name} ok (last {last_ok_at})`; else `{name} no data`. Unnamed airfield/port renders its code. Empty airfield/port lists render `- none monitored`.

### A2A parser additions (`_parse_text`, `_parse_data`)
- `Skill` includes `"status"`. Data part `{"skill":"status"}`: allowed keys only `skill`; any other key -> `NeedInput("status takes no other fields.")` + examples. `_SKILLS` gains `"status"`; the "Unknown skill" message lists all four.
- Text verb `status` (case-insensitive) with no further tokens -> `SkillRequest(skill="status")`; extra tokens -> `NeedInput("status takes no arguments.")`.
- New tokens in the query/watch argument loop (case-insensitive keywords, values case-insensitive, normalised):
  - `mmsi <9 digits>[,<9 digits>…]` -> `filter.mmsi`; each must match `^\d{9}$` else `NeedInput("'x' is not a 9-digit MMSI.")`.
  - `imo <7 digits>[,…]` -> `filter.imo` (`^\d{7}$`; optional leading `IMO` stripped). Not in the contract list but cheap and symmetric; keep.
  - `port <LOCODE>[,…]` and `at port <LOCODE>` -> `filter.port`, upper-cased, each must match `^[A-Z]{2}[A-Z0-9]{3}$` else `NeedInput("'x' is not a 5-character UN/LOCODE like FIHEL.")`. In the `at`/`airfield`/`airport` branch: if the next token lowercases to `port`, consume `at port <LOCODE>` (3 tokens) as a port (this wins over the 4-letter ICAO reading of the word "port").
  - `_TYPE_ALIASES` adds `watchlist_vessel` and `vessel` -> `watchlist_vessel`; the unknown-type message lists `airport_disruption, watchlist_flight or watchlist_vessel`. Existing alias `watchlist` stays `watchlist_flight`.
  - The `registration/callsign` hint stays.
- `EXAMPLES` gets three entries APPENDED at the end (indices 0-4 stay: `card.py` uses `EXAMPLES[:2]` and `[2]`): `"events at port FIHEL last 24h"`, `"watch mmsi 273123456"`, `"status"`.
- `explain_event` parse, `watch` rejection of `last`/`limit`, and every existing message are unchanged.

## Data example (T24b)
Request: `GET /v1/status` with the key, 20 s after start of `live_runner --demo-replay-vessel`, EFHK added 2 min ago:
```json
{"generated_at":"2026-11-28T14:05:10Z",
 "feeds":[{"name":"adsb","domain":"air","last_ok_at":"2026-11-28T14:05:02Z","last_error":null},
          {"name":"digitraffic","domain":"maritime","last_ok_at":"2026-11-28T14:05:01Z","last_error":null}],
 "airfields":[{"icao":"EKCH","name":"Copenhagen","last_poll_at":"2026-11-28T14:05:03Z","aircraft_now":31,"movements_last_hour":22.0,"expected_movements":25.4,"ratio":0.87,"baseline_status":"ok","events_24h":0},
              {"icao":"EFHK","name":"Helsinki-Vantaa","last_poll_at":"2026-11-28T14:05:04Z","aircraft_now":12,"movements_last_hour":null,"expected_movements":null,"ratio":null,"baseline_status":"no_baseline","events_24h":0}],
 "ports":[{"locode":"FIHEL","name":"Helsinki","last_poll_at":"2026-11-28T14:05:01Z","vessels_now":14,"underway":6,"at_anchor":2,"moored":5,"watchlisted_now":[],"events_24h":1}]}
```
Plain API without the runner (`python -m seclayer.api`): same shape, every `airfields[].last_poll_at` null, counts from whatever files exist.
A2A: text `status` -> task `completed`, artifact `status` with the text above and the dict as a data part. Text `watch mmsi 273272850` -> `SkillRequest(skill="watch", filter=EventFilter(mmsi=["273272850"]))`. Text `events at port fihel last 24h` -> `query_events`, `filter.port == ["FIHEL"]`, `since` = now - 24 h.

## Errors and edge cases (T24b)
- No API key header -> 401, key not configured -> 503 (existing `require_api_key` via `protected`). Unknown query parameter -> 422 `unknown_parameter` (strict_query).
- Empty data dir, no registry file (seeded), no runner: 200 with feeds `{"last_ok_at": null, "last_error": "no status yet"}`, zero counts, `no_baseline`.
- Corrupt AIS/ADS-B status file or Parquet: that section degrades as described; the endpoint never returns 500 for data problems (only an unexpected exception in the registry itself would).
- Baseline reader returns NaN ratio -> `ratio null`.
- MMSI/IMO/LOCODE format errors in A2A text -> `input-required` with examples (existing `NeedInput` path), never `failed`.
- Data-part numbers in the A2A artifact come back as floats (protobuf limit, same as other skills); `aircraft_now` etc. are therefore `31.0` in the data part. State this in the executor docstring.
- Caching staleness: counts up to 10 s old; document in the OpenAPI description of the route.

## Tests (T24b)
`tests/api/test_api_status.py` (TestClient pattern of `tests/api/conftest.py`; `tmp_path` data dir; `StubReader`-style baseline source; hand-written status files via `seclayer.ingest.status.write_status` and `seclayer.ingest.ais.status.write_status`; vessel/ADS-B states written with `write_positions_atomic` and the aircraft writer or monkeypatched scan functions):
- `test_status_requires_api_key` (401 without, 503 when unconfigured, 422 on `?x=1`).
- `test_status_shape_without_runner`: no `app.state.live_runner` -> 200; keys exactly `generated_at, feeds, airfields, ports`; seven seeded airfields + the seed ports present; every `last_poll_at` of airfields null; feeds with "no status yet"; all fields typed per `StatusOut` (`StatusOut.model_validate(r.json())` passes).
- `test_status_with_runner_poll_status`: set `app.state.live_runner = FakeRunner` whose `airfield_poll_status()` returns `{"EKCH": {"last_poll_at": dt, ...}}` -> EKCH `last_poll_at == dt`, an airfield missing from the dict -> null.
- `test_feeds_from_status_files`: both files written -> `last_ok_at` mapped, AIS `last_error` surfaced, all-cooldown ADS-B providers -> `"all providers in cooldown"`.
- `test_airfield_baseline_ok_and_no_baseline`: stub source returns rows (t, observed 22, expected 25.43, ratio 0.865) -> `movements_last_hour 22.0`, `expected_movements 25.4`, `ratio 0.87`, `baseline_status "ok"`; empty series -> nulls + `"no_baseline"`; `expected 0` -> `ratio null`; reader raising -> `no_baseline`, still 200; custom airfield (not in the catalog) added to the registry works.
- `test_aircraft_now_counts_distinct_icao24_in_radius_last_2_min`: same icao24 twice counts once; a state 3 min old and one outside the radius are excluded; null-position row ignored.
- `test_port_counts_and_watchlisted`: vessel states in a port zone (nav 0/1/5) and one listed vessel -> counts and `watchlisted_now == [{"mmsi":…,"name":…,"risk":…}]`; missing watchlist file -> counts present, `watchlisted_now == []`.
- `test_events_24h_grouped`: store holds an `airport_disruption` at EKCH (inside 24 h), one older than 24 h, a `watchlist_vessel` at FIHEL, a `watchlist_flight` (no airfield) -> EKCH 1, FIHEL 1, other sites 0; 600 events at one airfield are all counted (no paging cap).
- `test_cache_ttl_and_revision`: injected clock: two calls within 10 s -> one `build_status` call (spy); after 10 s -> second; a registry add between calls (revision bump) recomputes immediately; 8 concurrent threads on a cold cache -> exactly one compute; exception in compute is not cached.
- `test_slow_build_does_not_block_health`: monkeypatch `build_status` to `time.sleep(1.0)`; start `GET /v1/status` concurrently, then `GET /v1/health` must answer in < 0.5 s (httpx `AsyncClient` over ASGITransport with `asyncio.gather`). Same for MCP `get_status`.
- `test_digitraffic_feed_when_ais_not_running`: `app.state.live_runner = FakeRunner` with `config.ais=False`: no AIS status file -> `last_error == "ais ingest not running"`, `last_ok_at null`; fresh AIS file (< 5 min) -> `last_error null`; stale file -> `"ais ingest not running"`; runner with `ais=True` and no file -> `"no status yet"`; no runner (plain API) -> `"no status yet"`. Feed keys stay `name, domain, last_ok_at, last_error`.
- `test_openapi_has_status` (`/openapi.json` lists `/v1/status`).
`tests/api/test_api_mcp.py`: tool set equals `{"query_events","get_event","explain_event","compare_to_baseline","get_evidence","get_status"}`; new `test_get_status_tool`: call returns text content that `json.loads` to a dict equal (ignoring `generated_at`) to the REST body, and `structuredContent` the same dict; no auth -> rejected like the other tools. Existing golden MCP tests unchanged.
`tests/test_store.py` addition `test_count_by`: events at EKCH x2, EBBR x1, a `watchlist_flight` with null airfield, port events FIHEL x3; `count_by("subject_airfield", None) == {"EKCH":2,"EBBR":1}`, `count_by("subject_port", EventFilter(since=…))` respects the filter, empty store -> `{}`, `count_by("type", None)` raises `ValueError`.
`tests/a2a/test_a2a_parser.py` additions: `status`, `STATUS`, `status now` (NeedInput), `{"skill":"status"}`, `{"skill":"status","limit":5}` (NeedInput); `watch mmsi 273272850` (filter.mmsi, skill watch), `events mmsi 273272850,273272851 last 2h`, `mmsi 12345` and `mmsi abcdefghi` (NeedInput with examples), `events at port FIHEL last 24h` (filter.port == ["FIHEL"], since), `events at port fihel`, `at port FIH` (NeedInput), `port FIHEL,FIHMN`, `events at port` (needs a value), `events at EKCH` still airfield, `events type watchlist_vessel`, `events vessel`, `imo 9302139`, `imo IMO9302139`, `imo 123` (NeedInput); `EXAMPLES[:3]` unchanged and the three new examples all parse.
`tests/a2a/test_a2a_status.py` (SDK client over ASGITransport as in `tests/a2a/test_a2a_oneshot.py`): text `status` -> `TASK_STATE_COMPLETED`, artifact `status` with a text part starting `Status at ` and a data part with keys `generated_at, feeds, airfields, ports`; data-part request same; Agent Card lists skill id `status` and still `query_events, explain_event, watch`; `status extra` -> input-required.

## Out of scope (T24b)
Writing or editing sites via MCP/A2A, history of status, per-vessel lists beyond `watchlisted_now`, push of status changes, alerts UI (T25), port baselines, a `/v1/status` filter parameter, `status` over webhooks.

---
## Review
CHANGES

Thread model checked and sound: `EventStore.append` takes a thread lock plus flock; `Dispatcher.dispatch` and `WatchRegistry.publish` (`call_soon_threadsafe`) are documented thread-safe; evidence writes are tmp+`os.replace`; registry has a lock; shutdown order (runner, then A2A, then dispatcher) is unchanged. Card test only asserts `<=` on skill ids and the `EXAMPLES` loop still passes with appended entries.

Blocking / likely-bug:
1. T24b route sync/async is unspecified. `build_status` does Polars scans, baseline reads and up to 20 store pages while `StatusCache.get` holds a lock. Fix: state that the route is a plain `def` (like `routes_sites.py`, so it runs in the threadpool), never `async def` calling `get_status_cached` directly; add a test (e.g. a slow stubbed `build_status` must not block `/v1/health`).
2. Vessel scan cost is not bounded. `scan_vessel_states` does `.unique(mmsi,t).sort(mmsi,t)` over the whole 6 h whole-coverage lazy frame BEFORE `find_visits` applies the candidate-MMSI filter, and the spec only assumes the filter is pushed down. Polars does not reliably push a predicate below `unique`/`sort`, so about 5 M rows would be deduped and sorted every 60 s. Fix: in `_detect` apply a cheap pre-filter on the lazy frame yourself (union of port bounding boxes padded by radius, plus `mmsi in candidates`; candidates need the watchlist MMSIs plus the static IMO matches) and add a timing test with about 500k synthetic rows. Alternatively scan only the span since the previous detection plus `visit_gap`, not the whole 6 h. Keep the 20 s WARNING.
3. Watchlist is loaded once and never reloaded. T22 refresh or rebuild while the layer runs is ignored until restart, and an old list lives on. Fix: re-read when the parquet mtime changes (stat per cycle), or on `watchlist_retry_s`. Add a test.
4. `--no-ais` leaves the `digitraffic` feed showing "no status yet" or a stale `last_ok_at`, and ports show zero counts with `watchlisted_now: []`, which looks like "no vessels". Staleness is accepted by the orchestrator, but status must tell the two apart. Fix: for the maritime feed use `last_error="ais ingest not running"` when `runner` exists and `runner.config.ais` is False (or add a `running: bool` to `FeedOut`). Add a test.

Nits:
- `_run` wait computation changes in the aircraft thread while the spec says "aircraft demo code path is not modified"; reword, and keep the existing demo tests as the guard.
- A waiter blocked on `StatusCache` after a failed compute retries serially; acceptable, but note it.
- `events_24h` up to 20 pages of Pydantic-parsed events every 10 s; fine for now, note an event-count-only store method as a follow-up. Confirm `load_port_catalog()` returns a mapping keyed by LOCODE (`[l]` in the demo hook).
- `locations.ok` unchanged detection: assert in a test that a positions poll returning zero features still increments `ok` (otherwise detection stalls on empty feeds).

### Round 2
APPROVE

All four round-1 issues and the nits are resolved. Checked against the committed code: `runner.config.ais`, `airfield_poll_status`, `registry` and `app.state.live_runner` exist as assumed; `port_status(states_recent, static, watchlist, ports, now, *, window)` matches; `vessel_watchlist_path`, `ais.writer._hour_dir`, `POSITION_SCHEMA` and store columns `subject_airfield`/`subject_port` exist; `_scan`/`_filter_expr` are in `store.py` for `count_by`.
Nits only:
- The aircraft demo wait code at `live_runner.py:229-232` uses `poller.clock`; the vessel demo hook should use the same clock (the spec's `clock` must be this one, not a second instance).
- The mtime reload test must force a different `st_mtime_ns` (spec already says `os.utime`); equal mtimes on fast rewrites are a known limit, optionally compare size too.
- `port_status` in `build_status` can use the plain `scan_vessel_states` over about 16 min (small), which is fine; no bounded scan needed there.

## Deviations
- T24a: tests inject the AIS client built with `make_client(AisSettings(), transport=MockTransport(...))` (a bare `httpx.Client` has no base_url, so `/locations` cannot resolve).
- T24a: `test_event_reaches_webhook_and_watch` asserts the dispatcher listener plus a signed webhook (respx); the A2A watch queue is not exercised (too heavy; covered by existing A2A watch tests through the same listener).
- T24a: `LiveRunner.close()` keeps `self._maritime` set when the AIS thread times out, and clears `_thread` only when the aircraft thread is gone (previous behaviour kept; the timeout path no longer returns before joining the AIS thread).
- T24a: `_scan_candidates` dedupes after the box filter, so two rows with identical (mmsi, t) but different positions can differ from `scan_vessel_states` (first-wins applies to the filtered rows). Equivalence test uses unique (mmsi, t) plus exact duplicates.
- T24a: `LiveRunner` imports `run_detection` of the vessel detector under the alias `run_vessel_detection` (name clash with the aircraft detector); `MaritimeLoop` imports `_DispatchStore` lazily (circular import).
- T24a: `_positive_float` argparse type for `--vessel-lookback-h` and `build_parser()` added; `main()` otherwise unchanged.
- T24a: full suite shows 2 failures in T24b/alerts files edited concurrently (`tests/a2a/test_a2a_parser.py::test_maritime_tokens`, `tests/alerts/test_alerts_layersync.py`), not in T24a files.
- T24b: `StatusCache.get` calls `build_status` while holding its lock (single-flight as specified); `status_text` renders watchlisted vessels as `NAME (MMSI x, risk)`.
- T24b: the parser tests use a leading verb (`events imo 9302139`, `events port FIHEL,FIHMN`); a bare `imo ...`/`port ...`/`mmsi ...` is an unknown word, as before for any non-verb start.
- T24b: `test_digitraffic_feed...` and the status tests use a `SimpleNamespace` fake runner; no MCP no-auth test added for `get_status` (auth is ASGI-level, already covered by `test_mcp_auth_and_exact_route`).
- T24b: unrelated failures seen in the full run: `tests/alerts/test_alerts_layersync.py` (alertsapp files are being edited by another agent).
