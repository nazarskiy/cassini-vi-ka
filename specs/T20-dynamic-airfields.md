# T20 Live runner and detectors use the site registry (dynamic airfield set)
Status: done
Brief: The live runner polls and detects on the airfields in the shared `SiteRegistry` (T19), picks up adds/removes on the next cycle without restart, and the detector path resolves any catalog airfield, not only `MONITORED`. Adds a read-only per-airfield poll status for T24.

## Goal
CLAUDE.md §4.5: monitored airfields are edited at runtime through REST. After T19 the registry exists but nothing reads it. T20 makes (a) `live_runner` build ONE `SiteRegistry`, share it with `create_app`, and re-point the poller whenever `registry.revision` changes; (b) the airport_disruption live path work for an airfield that is not in `MONITORED` (e.g. EFHK added from the catalog); (c) expose `airfield_poll_status()` for T24 (`/v1/status`). Backtest/history code keeps its `MONITORED` defaults and behaviour.

## Files
- modify: `src/seclayer/live_runner.py`
- modify: `src/seclayer/ingest/poller.py` (add `LivePoller.set_points`, snapshot iteration in `poll_once`; nothing else)
- modify: `src/seclayer/detectors/airport_disruption.py` (resolver plumbing, see Behaviour 5)
- modify: `src/seclayer/evidence/copernicus.py` (`fetch_chips` airfield lookup only)
- modify: `tests/test_live_runner.py` (two existing tests change, see Tests), create: `tests/test_live_runner_dynamic.py`, `tests/detectors/test_run_window_dynamic.py`
- do NOT touch: `models.py`, `store.py`, `filters.py`, `api/*` (T18/T19/T24 own them), `ingest/ais/` (T21), `airfields.py`, `sites.py` (T19; read only), `ingest/history/*`, `backtest/*`, `ingest/live.py` (`build_points` keeps `MONITORED` semantics for the ingest CLI; the runner no longer calls it), `detectors/features.py` (its `airfields=None -> MONITORED` default is backtest-only; the live path always passes explicit airfields).
- `a2a_agent/mount.py`, `api/mcp_server.py`: no change (they take `create_app` extensions).

## Interfaces

### `LivePoller` (poller.py)
```python
def set_points(self, points: Sequence[Point]) -> None:
    """Replace the polled points. Keeps provider cooldowns, deduper and buffer. Call only from the thread that calls poll_once."""
```
Implementation: `self.points = list(points)` (a new list object, never mutate in place); re-emit the existing "points x min gap exceeds interval" warning with the new count. `poll_once` iterates `for point in list(self.points)`. No lock: only the runner thread touches the poller (the REST thread never does).

### `LiveRunnerConfig`
```python
airfields: tuple[str, ...] = ()      # was tuple(MONITORED). Seeds: ICAOs that must exist in the registry at startup
radius_nm: float = 40.0              # radius used ONLY for airfields this config adds to the registry
# other fields unchanged
```

### `LiveRunner`
```python
def __init__(self, settings, ingest_settings, config, *, providers=None, clock=None,
             registry: SiteRegistry | None = None) -> None
    # registry None -> SiteRegistry.from_settings(settings)   (tests; main() passes the shared one)
@property
def registry(self) -> SiteRegistry
def airfield_poll_status(self) -> dict[str, dict]      # thread-safe snapshot, see below
```
`start(app)` also sets `app.state.live_runner = self` (T24 reads `app.state.live_runner.airfield_poll_status()`; if the attribute is missing, T24 reports "live runner not running").

### `airfield_poll_status()` shape (T24 contract)
Keys = ICAOs currently in the registry (insertion order), removed airfields vanish at the next sync. Values are plain dicts (copies; JSON-serialisable after `isoformat` of datetimes):
```python
{"EKCH": {"radius_nm": 40.0,
          "last_poll_at": datetime | None,    # tz-aware UTC, clock.now() when the last attempt finished (success OR failure); None = never polled yet
          "last_success_at": datetime | None, # last attempt that returned data
          "provider": str | None,             # provider of the LAST SUCCESSFUL poll
          "rows_new": int | None,             # rows_new of the last successful poll
          "ok": bool | None,                  # None = not polled yet; True/False = outcome of the last attempt
          "consecutive_failures": int}}       # 0 after a success
```
Guarded by a `threading.Lock` (`self._status_lock`): `_cycle` replaces entries under it, `airfield_poll_status` returns `{k: dict(v)}` under it. Before `start`, the method returns `{}`.

## Behaviour

1. **Registry sharing (main()).** Build `registry = SiteRegistry.from_settings(settings)`, build `LiveRunner(settings, ingest, config, registry=registry)`, then `create_app(settings, extensions=..., site_registry=registry)` (the `site_registry` kw is added by T19). One instance, both threads.

2. **`--airfield` semantics.** CLI `--airfield ICAO` (repeatable) fills `config.airfields`; absent = `()`. The registry is authoritative: `--airfield` no longer restricts the set. Seeding happens once in `LiveRunner.__init__`, after validation, via `_seed_registry()`: for each ICAO (uppercased, deduped, order kept):
   - `registry.get_airfield(icao)` exists -> skip (registry radius wins; `--radius-nm` is ignored for it).
   - else `registry.add_airfield(icao, radius_nm=config.radius_nm)` (catalog/MONITORED lookup, source `"catalog"`). `SiteExists` (race) -> ignore. `SiteRegistryError` otherwise (`CapReached`, `SitesFileCorrupt`) -> `log.warning(...)` and continue (the runner must start on a degraded registry).
   Validation in `__init__` (replaces the MONITORED check): every ICAO in `config.airfields` must match `^[A-Z]{4}$` after upper-casing, be unique, and satisfy `lookup_airfield(icao) is not None` or already be in the registry; else `ValueError(f"unknown airfield: {icao}")`. An empty tuple is valid (no seeding). `--radius-nm` must satisfy `sites.AIRFIELD_RADIUS_RANGE` else `ValueError("radius_nm out of range")`.

3. **Sync points each cycle.** New method `_sync_points()`, called first thing in `_cycle()` and once in `start()` right after the poller is built (`self._seen_rev = None` initially so the first call always syncs):
   ```
   rev = self.registry.revision          # READ BEFORE listing (T19 Behaviour 4)
   if rev == self._seen_rev: return
   sites = self.registry.list_airfields()
   self._seen_rev = rev
   self._sites = {s.icao: s for s in sites}                      # runner-thread only
   points = [Point(s.icao, s.lat, s.lon, s.radius_nm) for s in sites]   # per-airfield radius
   self._poller.set_points(points)
   for k in list(self._chain): if k not in self._sites: del self._chain[k]   # removed -> chain dropped; added -> no entry = fresh chain
   rebuild status dict under the lock: keep the entry for ICAOs still present (update radius_nm), create a blank entry (ok=None, others None, failures 0) for new ones, drop removed ones
   log.info("monitored airfields changed (revision %d): +%s -%s", ...)
   ```
   Changed radius_nm on an existing airfield cannot happen via REST (remove + add), but if it does, the new radius is used and the chain is kept. If `sites` is empty: `set_points([])`, log WARNING once per change "no monitored airfields; airport_disruption idle".
   A registry change takes effect at the START of the next cycle (never mid-cycle). Worst-case latency = `interval_s` + cycle duration; document it, no wake-up mechanism.

4. **Cycle changes.** In `_cycle`: `intervals = {icao: [] for icao in self._sites}`; the loop over `reports` is unchanged except it (a) updates `self._status` for `report.point` (under the lock) from the report: failure (`provider is None`) -> `ok=False, consecutive_failures += 1, last_poll_at = clock.now()`; success -> `ok=True, consecutive_failures=0, provider, rows_new, last_poll_at = last_success_at = report.response_at`; (b) skips a report whose point is not in `self._sites` (cannot happen after sync, but never `KeyError`). Timing: measure `cycle_s = clock.monotonic() - started` in `_run`; if `cycle_s > interval_s` log `WARNING "live cycle took %.1f s for %d airfields, longer than interval_s=%.1f s; cycles run back to back"` (rate-limited to once per 60 s of monotonic time via `self._last_slow_warn`). `interval_s` semantics are unchanged (`wait = max(0, interval - elapsed)`). **No new rate limiter:** `LivePoller._fetch_with_fallback` already waits `prov.min_gap_s` (1.0 to 1.1 s) between requests per provider ("wait, never skip"), so N airfields cost >= N s per cycle; the poller's existing warning covers the static case, `set_points` re-emits it.
   **Failure path (existing behaviour kept):** a report with `provider is None` (or missing timestamps) does `self._chain.pop(report.point, None)`, sets the status `ok=False`, and adds no interval. The chain therefore restarts at the next success.
   **Continuity tolerance (fix):** the old rule `gap <= 2*interval_s` breaks when cycles run longer than the interval (gap = previous `response_at` to next `request_started_at`, about one cycle duration D; default interval 15 s breaks at D > 30 s, reachable with 25 airfields). New rule: `tolerance_s = max(2 * interval_s, 2 * self._last_cycle_s + CHAIN_MARGIN_S)` with module constant `CHAIN_MARGIN_S = 5.0`. `self._last_cycle_s` is the wall duration (`poller.clock.monotonic()` delta) of the previous `poll_once()` only (not detection, not the sleep), stored at the end of `_cycle` after `poll_once` returns; initial value `0.0`, so the first cycle uses `2*interval_s`. The measured value (not including this cycle's own duration) is used so a single genuine stall is not absorbed. `_cycle` computes `tolerance_s` once before the report loop. Gaps above it (outage, cooldown, restart) still break the chain.

5. **Detector resolution (airport_disruption.py).** Introduce a module helper and thread an optional mapping:
   ```python
   def resolve_airfield(icao: str, known: Mapping[str, Airfield] | None = None) -> Airfield:
       """known first, then sites.lookup_airfield (MONITORED, then catalog). Raises KeyError(icao) if unknown."""
   def other_monitored(airfield: Airfield, known: Mapping[str, Airfield] | None = None) -> list[Airfield]:
       """known=None -> the old behaviour (MONITORED minus airfield). Else: the values of `known` minus airfield.icao."""
   ```
   Replace the live-path `MONITORED[...]` lookups:
   - `build_event(..., airfields: Mapping[str, Airfield] | None = None)` -> `af = resolve_airfield(cand.airfield, airfields)`.
   - `link_related(events, airfields=None)` -> `resolve_airfield(...)` for both.
   - `_report_for(..., airfields_by_icao: Mapping[str, Airfield] | None = None)` passes it to `build_event`, `link_related`, and to `fetch_chips(... , airfield=cand.airfield, site=resolve_airfield(cand.airfield, airfields_by_icao))`.
   - `run_window(..., airfield_objects: Mapping[str, Airfield] | None = None)`: `chosen = list(MONITORED) if airfields is None else list(airfields)` (an explicit EMPTY list now means "nothing", not "all MONITORED"); `selected_fields = [resolve_airfield(a, airfield_objects) for a in chosen]`; `other_airfields=other_monitored(af, {a.icao: a for a in selected_fields})` — the diversion destinations are the airfields monitored in THIS call (so a runtime-added airfield counts as a destination, a removed one does not). If `chosen` is empty return early `DisruptionRunReport(airfields=[], skipped={})` without touching stores.
   - `run_backtest_event`, `_feature_for_history`, `prep` CLI (`choices=sorted(MONITORED)`): UNCHANGED (backtest keeps MONITORED; `other_monitored(af)` with `known=None`).
   - `fetch_chips(store, *, when, airfield=None, point=None, client=None, site: Airfield | None = None)`: when `airfield` is given use `af = site or sites.lookup_airfield(airfield)`; `None` -> same `ValueError(f"unknown airfield: {airfield!r}")`. The CLI check at copernicus.py line ~667 (`ns.airfield not in MONITORED`) becomes `lookup_airfield(ns.airfield) is None`. Import `lookup_airfield` from `seclayer.sites` (no circular import: sites imports only airfields/config/models).
   - `features.py`: no change (it already takes explicit `Airfield` objects).
   - `no_baseline`: `run_window` already does `skipped[af.icao] = "no_baseline"` when `_read_hourly` has no complete hours for the airfield (also true when the parquet file does not exist) and still appends the (reason-tagged) series. Keep that exact behaviour; it is the contract for a freshly added airfield. Make sure the reason string is exactly `"no_baseline"`. Features for the new airfield are still computed and persisted (`HourlyFeatureStore.upsert(source="live")`), so the baseline accumulates from the add time; a usable baseline needs `DisruptionConfig.baseline` history (weeks of hour-of-week data), so a fresh airfield stays `no_baseline` for about a week; state this in the log line (INFO already printed by `_detect`).

6. **`_detect` changes.** `airfields=list(self._sites)` and `airfield_objects={icao: s.as_airfield() for icao, s in self._sites.items()}` passed to `run_window`. `data_intervals=intervals`. Empty `self._sites` -> skip the `run_window` call but still run the watchlist detector. `scan_states(data_dir, start, now)` is unchanged (it reads whatever was written).
   The `_sites` dict is only touched by the runner thread, so `_detect` (same thread) needs no lock.

7. **Thread-safety summary.** REST thread: `registry.add_*/remove_*` (T19 lock + revision bumped last). Runner thread: reads `registry.revision` then `list_airfields()` (T19 lock, fresh list copy), mutates poller/_chain/_sites only itself. Shared state between threads: the registry and `_status` (own lock). `app.state.live_runner` assignment happens before the thread starts.

8. **Shutdown/startup** unchanged (`_stop`, `close`). `start()` order: set `_app`, build poller with `points=[]`, `app.state.live_runner = self` (guard: `getattr(app, "state", None)` may be `None` in existing tests: `if getattr(app, "state", None) is not None`), `_sync_points()`, watchlist load, thread start. `LiveRunner.__init__` stores `self._sites: dict = {}`, `self._seen_rev = None`, `self._status = {}`, `self._status_lock = threading.Lock()`, `self._last_slow_warn = float("-inf")`.

## Data examples
Start: `python -m seclayer.live_runner --airfield EFHK`. Registry at `data/sites.json` has the 7 seeds; `__init__` adds EFHK (`source "catalog"`, radius 40) -> revision 1. `start()` syncs: 8 points. Operator `POST /v1/airfields {"icao":"EETN"}` -> revision 2. Next cycle start: `_sync_points` sees 2 != 1, 9 points, log `monitored airfields changed (revision 2): +EETN -`. `airfield_poll_status()` after that cycle:
```python
{"EKCH": {"radius_nm": 40.0, "last_poll_at": dt, "last_success_at": dt, "provider": "adsb.fi", "rows_new": 31, "ok": True, "consecutive_failures": 0},
 ...,
 "EETN": {"radius_nm": 40.0, "last_poll_at": dt, "last_success_at": dt, "provider": "adsb.fi", "rows_new": 4, "ok": True, "consecutive_failures": 0}}
```
Detector log for EFHK on a fresh data dir: `airport disruption skipped EFHK: no_baseline`; no event, no exception.

## Errors and edge cases
- Registry file corrupt: T19 serves the seed set read-only; the runner just polls it. Seeding add fails with a warning (above).
- `registry.revision` goes backwards (process restart only; per-process counter): irrelevant, compared with `!=`, not `>`.
- Airfield removed mid-cycle: the current cycle finishes with its snapshot; the next sync drops it. Its already-written parquet rows stay (no cleanup).
- `Point` raises `ValueError` if `radius_nm` outside 1..250 (T19 caps airfields at 5..100, so cannot trigger); if it somehow does, log an error, skip that airfield, keep the rest, mark it `ok=False`.
- Cap on N: not enforced here (T19 `max_airfields`, default 25 -> cycle >= 25 s with adsb.fi's 1.1 s gap; above the default `interval_s` a WARNING fires). Not an error.
- All providers cooling down: every report has `provider=None` -> all statuses `ok=False`; unchanged poller behaviour.
- Airfield known only in the registry (custom, not in catalog/MONITORED): detector gets it through `airfield_objects`; `build_event` works. `/v1/baselines` for it would 404 (`lookup_airfield` is static, T19 Behaviour 11): known limit, not T20's.
- `evidence/copernicus.fetch_chips` for a custom airfield: gets `site=` so it works; the live `_detect` passes `with_chips=False` today, so chips are not fetched live anyway (unchanged).
- Detection radius: `TrackConfig` uses its own fixed airfield radius; the per-airfield `radius_nm` only affects what is fetched. Document in the limits, do not change tracks.

## Tests
Offline: reuse `_FakeClock`, `_StubProvider`, `_stub_provider()` from `tests/test_live_runner.py` (import them or copy into the new file). Use `SiteRegistry(tmp_path / "sites.json")`. Do not start the thread; drive `runner._cycle()` / `runner._sync_points()` directly with `_detect` monkeypatched, as the existing tests do. A recording provider subclass stores `point.name` and `point.radius_nm` for each `fetch_point`.
Changed existing tests (`tests/test_live_runner.py`):
- `test_default_airfields_cover_each_monitored_point_once` -> `test_default_config_has_no_seed_airfields_and_registry_seeds_monitored`: `LiveRunnerConfig().airfields == ()`; a runner with a fresh registry polls exactly `list(MONITORED)` after `_sync_points()`.
- `test_invalid_airfields_fail_fast`: `match="unknown airfield"`; add `LiveRunnerConfig(("ZZZZ",))` still raises (not in MONITORED/catalog).
- `_demo_runner`, `test_live_runner_cycle_flushes_and_detects`: set `runner._poller = LivePoller([], ...)` then call `runner._sync_points()` instead of `build_points`; any test that asserted a single EKCH point must be adapted to the 7-airfield seed set (or construct the registry with `remove_airfield` for the other six).

New (`tests/test_live_runner_dynamic.py`):
1. `test_add_airfield_mid_run_polled_next_cycle`: registry seeded, poller started, `_cycle()` polls 7 names; `registry.add_airfield("EFHK")`; `_cycle()` polls 8 names including EFHK; `airfield_poll_status()["EFHK"]["ok"] is True` and has provider `"stub"`.
2. `test_remove_airfield_stops_polling_and_drops_chain_and_status`: after a cycle with a chain entry for EKCH, `remove_airfield("EKCH")`; next cycle: EKCH not fetched, `"EKCH" not in runner._chain`, not in status, other chains kept.
3. `test_per_airfield_radius_used`: `add_airfield("EFHK", radius_nm=25)`; recording provider saw `radius_nm == 25` for EFHK and 40 for EKCH.
4. `test_no_resync_when_revision_unchanged`: use a small fake registry object (not the real one) exposing `revision` (a property that appends `"revision"` to `self.calls` and returns `self._rev`), `list_airfields()` (appends `"list"`, returns the sites), `get_airfield`, `add_airfield`; pass it as `registry=`. `list` count is 1 across 3 cycles; after bumping `_rev` it is 2. Assert the recorded order is `["revision","list","revision","revision",...]`, i.e. every `"list"` is immediately preceded by a `"revision"` read and never the reverse. (Do not monkeypatch the real `SiteRegistry.revision` property.)
5. `test_poller_state_survives_set_points`: put a cooldown into `poller._state["stub"]` and a deduper key; add an airfield; same `poller` object, cooldown and deduper unchanged.
6. `test_seed_airfield_flag_adds_missing_and_keeps_existing`: `LiveRunnerConfig(("EFHK","EKCH"), radius_nm=30)` -> EFHK added with radius 30 and `source == "catalog"`; EKCH keeps its 40; registry still has 8 entries (not restricted); unknown `("ZZZZ",)` raises `ValueError`; seeding with a corrupt registry (`SitesFileCorrupt`) logs a warning and does not raise.
7. `test_status_shape_and_failure_counting`: provider that raises `Unavailable` for EBBR -> `ok False`, `consecutive_failures == 1`, then 2, and `"EBBR" not in runner._chain` after each failure (failure pops the chain); later success resets to 0; before `_sync_points` -> `{}`; the returned dict is a copy (mutating it does not change the runner).
8. `test_slow_cycle_warning`: `_FakeClock` whose provider sleeps 40 s per fetch (advance `_t`) with `interval_s=30` -> a WARNING "longer than interval_s" is logged once (a second slow cycle within 60 s of the clock logs nothing more).
8b. `test_chain_survives_slow_cycles`: fake clock where every fetch advances 2 s, registry with 25 airfields (add catalog ones), `interval_s=15`, `_detect` monkeypatched to record `intervals`; run 2 cycles (cycle D about 50 s > 2*interval): the second `_detect` call gets non-empty interval lists for all 25 airfields (tolerance = 2*50+5). Without the fix it would be empty.
8c. `test_real_outage_still_breaks_chain`: same setup, then advance `clock._t` and `clock.now` by far more than `2*last_cycle_s + 5` (e.g. 600 s) between cycles (or make one airfield fail one cycle): the next cycle yields an empty interval list for the affected airfield(s) and `_chain` restarts at the following success.
9. `test_empty_registry_skips_airport_detector_but_runs_watchlist`: remove all airfields; `_detect` does not call `run_window` (monkeypatch spy) and calls `run_detection` when a watchlist is set.
10. `test_main_shares_registry_with_app`: monkeypatch `uvicorn.run` and `create_app` spy; assert `create_app` got `site_registry` that `is` the runner's `registry`.

New (`tests/detectors/test_run_window_dynamic.py`), use the synthetic helpers in `tests/detectors/synth.py`/`disruption_synth.py` where they fit, else a minimal states frame with a few rows near EFHK:
11. `test_run_window_catalog_airfield_without_baseline_is_skipped`: `run_window(states, now, store=..., data_dir=tmp, airfields=["EFHK"], persist=True)` -> `report.skipped == {"EFHK": "no_baseline"}`, `report.events == []`, no exception; hourly features for EFHK written to `data_dir/features/hourly/airfield=EFHK.parquet`.
12. `test_run_window_custom_airfield_via_airfield_objects`: a made-up `Airfield("XXXX", ...)` passed through `airfield_objects` works, `airfields=["XXXX"]`; without the mapping it raises `KeyError`.
13. `test_run_window_empty_airfields_means_none`: `airfields=[]` returns an empty report (previously all MONITORED); `airfields=None` still means MONITORED.
14. `test_other_monitored_uses_given_set`: `other_monitored(ekch)` (no `known`) is the 6 other MONITORED; with `known={"EKCH":..., "EFHK":...}` it is `[EFHK]`.
15. `test_build_event_and_link_related_resolve_catalog_airfield`: a `Candidate` for EFHK builds an event with `location.h3 == lookup_airfield("EFHK").h3`; `link_related` on two overlapping events (EFHK + EETN, both catalog) does not raise.
16. `test_fetch_chips_resolves_catalog_airfield`: `fetch_chips(store, when=..., airfield="EFHK", client=<fake returning no scene>)` returns `[]` (no `ValueError`); `airfield="ZZZZ"` still raises `ValueError`.
17. Regression: `pytest -q` whole suite; backtest/history tests unchanged and green (`tests/backtest`, `tests/ingest/test_history_*`, `tests/detectors/test_disruption_*`).

## Doc follow-ups (T26; T20 edits no docs)
`--airfield` usages of `live_runner` found by grep (scripts/ has none; docs/pitch has none): `docs/demo/RUNBOOK.md` lines 19, 54 and 142 (`--airfield LKPR --port 8210 ...`). Old meaning: poll only LKPR. New meaning: ensure LKPR is in the registry and poll everything in it (7 seeds, cycle about 8 s instead of 1 s, more load on adsb.fi). The demo does not break: the LKPR/LKPR-based alert path and the `--demo-replay` synthetic event do not depend on the other airfields. T26 should reword those lines (e.g. "LKPR is always monitored; the other seeds are polled too") or tell the operator to `DELETE /v1/airfields/{icao}` for the rest. No script relies on the restrictive meaning.

## Out of scope
- `/v1/status` endpoint itself (T24); registry, catalogs, REST (T19); vessels/AIS (T21+); persisting poll status; a wake-up event to shorten registry-change latency; changing detector radius per airfield; baseline backfill for newly added airfields (history fetch); a new rate limiter; `ingest/live.py` CLI, `ingest/history/*`, backtest.

## Review
CHANGES

1. (blocking) Behaviour 4 keeps the chain rule `<= 2*interval_s` and calls the resulting loss of detection a "known limit". The gap is prev response_at -> next request_started_at, which is about one cycle duration D when cycles run back to back. Default interval_s is 15, so the chain breaks once D > 30 s. That is reachable inside the T19 cap: 25 airfields at 1.1 s gap plus request latency is about 35-45 s. Detection then silently stops for every airfield. Fix: compute tolerance as `max(2*interval_s, 2*last_cycle_s + margin)` (margin e.g. 5 s, `last_cycle_s` measured in `_run` or `_cycle` with `clock.monotonic()` and stored on self; first cycle uses 2*interval_s). Replace the "do not fix" sentence. Add a test with a slow fake clock (each fetch advances 2 s, 25 airfields, interval 15): the second cycle must pass non-empty `intervals` to `_detect`; a gap far above `2*last_cycle_s + margin` (e.g. a failure/cooldown) must still break the chain. Keep the warning log.
2. (likely bug) The status `ok=False` update on failure also pops `_chain` (existing code); say so explicitly in Behaviour 4 and test 7, otherwise the failure path and the chain drift apart.
3. (likely bug) Test 4 asserts "revision read before list_airfields" via a spy, but `revision` is a property and a spy on it is not specified. State how (monkeypatch `type(registry).revision` with a recording property) so the test is implementable.
4. (minor, decide) Changing `LiveRunnerConfig.airfields` default to `()` and making `--airfield` non-restrictive changes demo/runbook behaviour: `--airfield EKCH` used to poll only EKCH, now polls all 7 seeds. List the runbook/scripts that pass `--airfield` (grep docs/demo/RUNBOOK.md, scripts/) and either update them or note the change in Deviations.

Verified OK: `run_window(airfields=[])` has only two callers (live_runner, tests/detectors/test_disruption_event.py:178 passes ["EKCH"]); nothing relies on empty=all. Revision-before-list ordering, thread-safety, diversion set, copernicus lookup and no file overlap with T18/T19/T21 are fine. `_report_for`/`build_event`/`link_related` MONITORED sites (lines 183, 271, 278) and copernicus line 531 are all covered. Nit: `run_window` also builds `source_names=["adsb.fi"]` regardless of provider; leave.

**Round 2: APPROVE.** Issues 1-4 resolved: tolerance `max(2*interval_s, 2*_last_cycle_s + 5)` with tests 8b (25 airfields, 2 s fetch: gap about 48 s < 105 s) and 8c (outage still breaks chain); failure-path chain pop stated in Behaviour 4 and test 7; test 4 uses a fake registry recording call order; RUNBOOK `--airfield` lines listed under T26 follow-ups. Nit only: `_last_cycle_s` lags one cycle, so the first cycle after adding many airfields at once can still break chains for one cycle; acceptable.

## Deviations
- Code matched the spec names (`SiteRegistry.revision/list_airfields/get_airfield/add_airfield`, `create_app(site_registry=)`, `AIRFIELD_RADIUS_RANGE`, `AirfieldSite.as_airfield`). No renames.
- `LivePoller.__init__` now shares the slow-cycle warning with `set_points` through a private `_warn_if_slow()` (same message).
- Duplicate ICAOs in `LiveRunnerConfig.airfields` raise `ValueError("duplicate airfield")` (the spec asked only for uniqueness).
- Seed validation also accepts an ICAO that is already in the registry but not in the catalog.
- Test 8 drives `_run()` with `_maybe_demo_replay` patched to stop after two cycles (the warning lives in `_run`).
- Test 8c: when one airfield fails, the provider cooldown also fails the airfields polled after it, so only EKCH is asserted empty.
- Smoke (real adsb.fi, `--interval-s 20`, scratch data dir): EFHK added via REST was polled from the next cycle (rows 12), skipped with `no_baseline`; after DELETE it vanished the next cycle. SIGINT shutdown 0.43 s.
