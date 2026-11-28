# T31 Live positions REST: `/v1/live/aircraft`, `/v1/live/vessels`
Status: approved
Brief: Implement Contract CLAUDE.md §4.7 on the layer: latest position per aircraft / vessel, read cheaply from the Parquet the live pollers already write, with watchlist flags and site assignment.

## Goal
The alerts board draws the real aircraft (about 19 around LPPT) and ships (Gulf of Finland), refreshed about every 15 s. Two read-only REST routes return the latest known position per object. No new writers, no change to the poller or the event schema, no blocking of the event loop.

## Data source decision
There is **no in-memory position snapshot** in the layer: `live_runner` writes each ADS-B poll to `data/states/` via `write_states_atomic`, and the AIS thread writes `data/vessels/` (`write_positions_atomic`, static table `data/vessels/static.parquet`). `status.py` already reads exactly these files with `scan_states` / `scan_vessel_states` / `read_static` (10 s cache). So: **read the newest Parquet files through those same scan functions, with a short response cache**.

Why not an in-memory hook: it would touch `live_runner.py` / `live_maritime.py` (two threads, locking), would not exist in a plain API process, and gains nothing (a 2-minute aircraft window is about 8 small files; a 10-minute vessel window about 10 files of ~500-1000 rows). Reading Parquet also works when the poller runs as a separate process, and keeps the routes working with `--no-ais` (just empty). Cost is bounded by the cache and by the `max_age_s` window (default 120 / 600; max 3600).

## Files
- create: `src/seclayer/api/live_positions.py` (pure-ish compute: scans, latest-per-object, enrichment, filtering, cache)
- create: `src/seclayer/api/routes_live.py` (routes on the `protected` router)
- modify: `src/seclayer/api/app.py` (one line: `import seclayer.api.routes_live  # noqa: F401` next to the other route imports, BEFORE `include_router`)
- modify: `src/seclayer/api/schemas.py` (add `LiveAircraftOut`, `LiveAircraftPage`, `LiveVesselOut`, `LiveVesselPage`) — or define them in `live_positions.py` like `status.py` does; implementer's choice, keep one place.
- create: `tests/api/test_api_live.py`
- Must not touch: `src/seclayer/facilities`, `src/alertsapp`, `src/devconsole`, `live_runner.py`, `live_maritime.py`, `ingest/*`.

## Interfaces
```python
# live_positions.py
LIVE_CACHE_TTL_S = 5.0
LIVE_MAX_ITEMS = 2000
AIRCRAFT_MAX_AGE_DEFAULT, VESSEL_MAX_AGE_DEFAULT, MAX_AGE_CAP = 120, 600, 3600

class LiveAircraftOut(BaseModel):
    icao24: str; callsign: str | None; registration: str | None; type_code: str | None
    point: tuple[float, float]            # [lon, lat]
    alt_ft: int | None; gs_kt: float | None; track_deg: float | None; vrate_fpm: int | None
    on_ground: bool; squawk: str | None; seen_at: UtcDatetime
    airfield: str | None; watchlisted: bool; source: str
class LiveVesselOut(BaseModel):
    mmsi: str; imo: str | None; name: str | None
    point: tuple[float, float]
    sog_kn: float | None; cog_deg: float | None; heading: float | None
    nav_status: str | None; ship_type: str | None; destination: str | None
    seen_at: UtcDatetime; port: str | None; watchlisted: bool
    risk: Literal["sanction", "shadow_fleet"] | None; source: str
class LiveAircraftPage(BaseModel): generated_at: UtcDatetime; items: list[LiveAircraftOut]
class LiveVesselPage(BaseModel):  generated_at: UtcDatetime; items: list[LiveVesselOut]

def live_aircraft(state, *, airfield: str | None, bbox: BBox | None, max_age_s: int, now: datetime | None = None) -> LiveAircraftPage
def live_vessels(state, *, port: str | None, bbox: BBox | None, max_age_s: int, now: datetime | None = None) -> LiveVesselPage
def live_aircraft_cached(state, ...) / live_vessels_cached(state, ...)   # 5 s TTL, same args
```
Routes (plain `def`, so they run in the threadpool, same as `/v1/status`):
- `GET /v1/live/aircraft?airfield=&bbox=&max_age_s=` -> `LiveAircraftPage`
- `GET /v1/live/vessels?port=&bbox=&max_age_s=` -> `LiveVesselPage`
Both `dependencies=[Depends(strict_query({...allowed names...}))]`; response through `json_response` (nulls kept). Auth is the existing `protected` router (`X-API-Key`).

## Behaviour
**Parameters** (all optional)
1. `airfield` (aircraft) / `port` (vessels): a single code, case-insensitive (upper-cased). Validated against the site registry (`get_airfield` / `get_port`); unknown -> `404 {"code": "airfield_not_found"|"port_not_found"}`. With it, only items assigned to that site are returned (assignment rule below), not merely inside its radius.
2. `bbox`: `minLon,minLat,maxLon,maxLat`, parsed via `EventFilter(bbox=raw).bbox` inside `try/except ValueError` (pydantic `ValidationError` is a `ValueError`) -> `err(422, "invalid_parameter", "bbox must be minLon,minLat,maxLon,maxLat")`, fixed message, never the exception text. Import `err`, `strict_query` from `seclayer.api.params`, `json_response`, `protected` from `seclayer.api.routes` (as `routes_status.py`). Antimeridian crossing not supported (as §4.3). Combined with `airfield`/`port` by AND.
3. `max_age_s`: int, `Query(default, ge=1, le=3600)`; defaults 120 (aircraft) / 600 (vessels). Out of range -> FastAPI's native 422 (the repo has no `RequestValidationError` handler); tests assert status 422 only.
4. Unknown query parameter -> 422 `unknown_parameter` (via `strict_query`).

**Aircraft**
1. `now = utcnow()`. `df = scan_states(data_dir, now - max_age_s, now + 1 s)` selecting `icao24,t,lat,lon,alt_baro_ft,alt_geom_ft,gs_kt,track_deg,baro_rate_fpm,callsign,registration,type_code,squawk,on_ground,source`; drop rows with null lat/lon. Pre-filter on bbox in the lazy plan.
2. Latest row per `icao24`: `scan_states` already returns a frame sorted by `(icao24, t)`; apply `df.unique(subset="icao24", keep="last", maintain_order=True)` to it (no re-sort; the same aircraft can come from overlapping airfield polls and two providers; newest wins).
3. Mapping: `point=[lon, lat]`; `alt_ft = alt_baro_ft` else `alt_geom_ft`, forced null when `on_ground`; `gs_kt = round(float(x), 1)` and `track_deg = round(float(x), 1)` (both are Float32 on disk; unrounded they leak as 168.30000305175781), `vrate_fpm=int(baro_rate_fpm)`, `alt_ft` int, `squawk`, `callsign` (strip, empty -> null), `registration`, `type_code` straight from the row (null where the provider did not send them); `seen_at = t`; `source` from the row's `source` column when present and non-null, else `"adsb.fi"`.
4. `airfield`: among registry airfields, those with great-circle distance to the point <= `radius_nm` (reuse `haversine_nm_expr` or an equivalent pure function); the **nearest** wins; none -> null. Computed in Polars (one pass per airfield, max 25) or in Python over the <= 2000 rows; the implementer picks, both are cheap.
5. `watchlisted`: `icao24` is in `frozenset(watchlist_hexes(load_watchlist(data_dir)))`. Wrap the load in `except Exception` (missing file, bad cast) -> empty frozenset, logged at debug, never 500. Cache by key `(path, st_mtime_ns)` in a module dict. No registration/type_code fallback from the watchlist. Synthetic demo aircraft (XX-SYN01) exist only in memory inside the live runner, are not in `data/`, and never appear here.
6. Sort `seen_at` desc, then `icao24` asc; truncate to 2000 (cap applied after sort and after all filters).

**Vessels**
1. `scan_vessel_states(data_dir, now - max_age_s, now + 1 s)`; drop null lat/lon; bbox pre-filter; latest row per `mmsi`: `scan_vessel_states` returns a frame sorted by `(mmsi, t)`; apply `unique(subset="mmsi", keep="last", maintain_order=True)` (no re-sort).
2. Join static (`read_static(data_dir)`; cache the frame by `(path, st_mtime_ns)`) on `mmsi`, after deduping the static frame with `sort("updated_at")` then `unique(subset="mmsi", keep="last", maintain_order=True)` so a duplicate static row can never duplicate a vessel item: `imo` (normalise with `normalize_imo`; invalid -> null), `name`, `ship_type`, `destination`. Missing static row -> those fields null.
3. `sog_kn=sog`, `cog_deg=cog`, `heading` (nulls kept; never 511-style sentinels, normalize.py already nulls them), `source` from the row's `source` column (`"digitraffic"` | `"aisstream"`, written by T33 into the same `data/vessels/` files); if the column is missing or null in older files, default to `"digitraffic"` (read with `missing_columns="insert"`/`fill_null` as appropriate; never fail on a file lacking it).
4. `nav_status`: map the 0..14 code to a lowercase snake_case label: 0 `under_way_engine`, 1 `at_anchor`, 2 `not_under_command`, 3 `restricted_maneuverability`, 4 `constrained_by_draught`, 5 `moored`, 6 `aground`, 7 `fishing`, 8 `under_way_sailing`, 9, 10, 13 `reserved`, 11 `towing_astern`, 12 `pushing_or_towing_alongside`, 14 `ais_sart`; null stays null. `ship_type`: AIS type code -> coarse category string: 30 `fishing`, 31/32 `towing`, 33 `dredging`, 34 `diving`, 35 `military`, 36 `sailing`, 37 `pleasure`, 20-29 `wing_in_ground`, 40-49 `high_speed`, 50 `pilot`, 51 `search_rescue`, 52 `tug`, 53 `port_tender`, 55 `law_enforcement`, 58 `medical`, 59 `other`, 60-69 `passenger`, 70-79 `cargo`, 80-89 `tanker`, 90-99 `other`, anything else (1-19, 38, 39, 54, 56, 57)/null -> null. Pure lookup function with a unit test.
5. `port`: registry ports whose zone (`radius_nm`) contains the point; **nearest port centre wins**; none -> null. This is the same containment as `port_status` / the detector.
6. `watchlisted`/`risk`: `load_vessel_watchlist(data_dir)` wrapped in `except Exception` -> empty index (cache the `VesselIndex` from `build_vessel_index` by `(path, st_mtime_ns)`). `match_vessel(index, mmsi, imo)`; if any match -> `watchlisted=true`, `risk = "sanction"` if any match has `risk_class == "sanction"` else `"shadow_fleet"`. No match -> `false`, `null`. The synthetic demo vessel (999000001) lives only in memory in the live runner (not in `vessel_watchlist.parquet`, position not in `data/vessels/`), so it never appears here.
7. `port=` filter keeps only items with `item.port == LOCODE`. Sort `seen_at` desc then `mmsi`; cap 2000.

`seen_at` is the row's `t` serialised as `UtcDatetime` does (no extra truncation; the example is illustrative).

**Cache** (`*_cached`): module-level dict `{(kind, str(state.settings.data_dir), registry.revision, airfield|port, bbox, max_age_s): (monotonic_ts, page)}`, TTL 5 s, module-level `import time` and call `time.monotonic()` (injectable clock: tests monkeypatch `live_positions.time.monotonic`); `live_positions.py` imports `scan_states`, `scan_vessel_states`, `read_static` at module level so tests can monkeypatch them. May cache the serialised dict instead of the model (saves `model_dump` on hits). Guarded by a `threading.Lock` (compute outside the lock; a double compute on a race is fine), at most 64 entries (drop the oldest on insert). `generated_at` is the compute time (like `/v1/status`). Include `site_registry.revision` so adding/removing a site is visible at once. Tests clear it with an exported `clear_live_cache()`.

**Without the live runner / without AIS**
- No `app.state.live_runner` is required or consulted. A plain API process reads whatever files exist; with no files or only old files (older than `max_age_s`) the response is `{generated_at, items: []}` with 200. Missing `data/states/`, `data/vessels/`, `static.parquet`, watchlist files: all produce empty/null/false, never 500.
- `--no-ais` -> `/v1/live/vessels` is `items: []` unless an external AIS process wrote files.
- Any unexpected exception in a scan (corrupt Parquet) is logged with `log.warning(..., exc_info=True)` and treated as empty for that source, matching `status.py`.

## Data examples
`GET /v1/live/aircraft?airfield=LPPT&max_age_s=120`
```json
{"generated_at": "2026-11-28T16:20:05Z", "items": [
 {"icao24": "4951cd", "callsign": "TAP1234", "registration": "CS-TNP", "type_code": "A320",
  "point": [-9.1403, 38.7813], "alt_ft": 3200, "gs_kt": 168.5, "track_deg": 214.0, "vrate_fpm": -768,
  "on_ground": false, "squawk": "2217", "seen_at": "2026-11-28T16:19:58Z",
  "airfield": "LPPT", "watchlisted": false, "source": "adsb.fi"}]}
```
`GET /v1/live/vessels?port=FIHEL` -> item `{"mmsi": "230123000", "imo": "9399337", "name": "FINNLADY", "point": [24.96, 60.16], "sog_kn": 0.1, "cog_deg": 211.0, "heading": 215.0, "nav_status": "moored", "ship_type": "passenger", "destination": "FIHEL", "seen_at": "...", "port": "FIHEL", "watchlisted": false, "risk": null, "source": "digitraffic"}`.

## Errors and edge cases
- Unknown `airfield`/`port` -> 404; known but nothing in the window -> 200 empty.
- Malformed `bbox` -> 422 `invalid_parameter`; `max_age_s=0` or `3601` -> 422; unknown parameter -> 422.
- Missing API key -> existing 401/503 behaviour of `protected`.
- Rows with future `t` are excluded by the scan end bound (> now + 1 s); aircraft with only `on_ground` rows still returned with `on_ground=true`, `alt_ft=null`.
- Duplicate objects across providers/airfields: one item per `icao24`/`mmsi`.
- More than 2000 objects: newest 2000 returned; no `next_cursor` (documented limit).
- Vessel with null `imo` and watchlist hit by MMSI only -> `watchlisted=true` (the contract's confidence caveat is not exposed here).

## Tests (`tests/api/test_api_live.py`, offline, tmp data dir, `TestClient` as in `test_api_status.py`)
Fixtures write rows with `write_states_atomic` / `write_positions_atomic` / `write_static_atomic` at `now - Ns`, a tiny `watchlist.parquet` (one aircraft icao24) and `vessel_watchlist.parquet` (one sanction by MMSI, one shadow_fleet by IMO), and a registry (LPPT 40 nm, EFHK-type port FIHEL, FITKU). Call `clear_live_cache()` in a fixture.
1. `test_aircraft_latest_per_icao24`: two rows for one icao24 -> one item, newest position.
1b. `test_aircraft_numbers_rounded`: Float32 168.3 serialises as 168.3, alt/vrate ints, `source` defaults to `adsb.fi` when null.
2. `test_aircraft_max_age_filters_old`: row 300 s old absent at default 120, present at `max_age_s=600`.
3. `test_aircraft_airfield_assignment_nearest`: point inside two overlapping zones (add a second nearby custom airfield via `SiteRegistry.add_airfield`, as `test_api_status.py` does) -> nearest airfield; outside all -> `airfield: null`.
4. `test_aircraft_airfield_filter_and_unknown_404`: `airfield=lppt` filters; `airfield=ZZZZ` -> 404 `airfield_not_found`.
5. `test_aircraft_bbox_filter` and `test_bbox_invalid_422`.
6. `test_aircraft_watchlisted_flag` (hex in watchlist true, others false) and `test_missing_watchlist_file_ok`.
7. `test_aircraft_on_ground_alt_null` and `test_alt_falls_back_to_geom`.
8. `test_aircraft_order_and_cap`: 2005 rows -> 2000 items, sorted `seen_at` desc then `icao24`.
9. `test_vessels_join_static_and_labels`: imo/name/destination joined, `nav_status` label, `ship_type` category; missing static -> nulls; duplicate static rows for one mmsi -> still one item; `source` column absent in an older file -> `digitraffic`, `aisstream` row -> `aisstream`.
10. `test_vessels_port_assignment_and_filter`: nearest port wins; `port=FIHEL` filters; unknown port 404.
11. `test_vessels_watchlist_risk`: MMSI match sanction; IMO-only match shadow_fleet; both -> sanction; clean -> `false/null`.
12. `test_vessels_max_age_default_600`.
13. `test_empty_data_dir_returns_empty_200` for both routes (no states, no vessels, no static, no watchlists); `test_no_live_runner_on_state_ok` (no `app.state.live_runner`).
14. `test_response_cache`: second call within 5 s does not rescan (monkeypatch `scan_states` counter); after TTL (monkeypatch `time.monotonic`) it does; adding a site (registry revision) busts the key.
15. `test_max_age_out_of_range_422` (0 and 3601, status only); `test_demo_synthetic_never_listed`; `test_requires_api_key` (401/503 as the other routes) and `test_unknown_param_422`.
16. `test_nav_status_ship_type_maps` pure table tests; `test_corrupt_parquet_is_empty_not_500` (garbage file in an hour dir).
17. OpenAPI: both paths present in `/openapi.json`.

## Limits
- Demo synthetic aircraft/vessels are in-memory only and never appear. One corrupt Parquet file in the window blanks that source for the request (as `status.py`). Portugal demo: LPPT/LPPR/LPFR aircraft from the ADS-B poll; ships off Lisbon/Leixões/Sines only once T33 (AISStream) writes rows into `data/vessels/`; this route needs no change for them.
- `app.py` import goes alphabetically between `routes_facilities` and `routes_sites`.

## Out of scope
Track history, pagination/cursors, MCP/A2A exposure, in-memory snapshot hook, the alerts-board proxy and layers (T32), tile/cluster aggregation, Contract changes.

## Open questions for the orchestrator
- Contract §4.7 does not say whether `nav_status`/`ship_type` are codes or labels; this spec returns **strings** (labels above). Say so if the board wants numeric codes (then add them as extra fields, additive).
- The Contract lists `airfield` as "nearest monitored airfield whose radius contains the point"; aircraft outside every zone (possible only for ADS-B rows from a since-removed airfield within `max_age_s`) get `airfield: null` and still appear unless `airfield=` is given.
- Contract says vessel `risk` is `sanction | shadow_fleet | null`; the existing `port_status` `watchlisted_now[].risk` uses the same strings, so no inconsistency; only the aircraft route has no risk field, as specified.

## Review
Verdict: **CHANGES** (no structural problem; 2 blocking precision gaps, rest small). Reviewed against CLAUDE.md §4.7/§4.3/§4.5 and the code; column names `icao24,t,lat,lon,alt_baro_ft,alt_geom_ft,gs_kt,track_deg,baro_rate_fpm,callsign,registration,type_code,squawk,on_ground,source` (states) and `mmsi,t,lat,lon,sog,cog,heading,nav_status,source` (vessel positions) / `mmsi,imo,name,ship_type,destination` (static) all exist with the assumed meaning in the newest live files. Contract fields, filters, cap 2000, 3600 s max all match §4.7.

Measured on the live demo layer (`scratchpad/pt/layer`, 28 Nov ~17:27Z): aircraft scan+select+collect 120 s window = 819 rows / 136 icao24 in 6 ms; 600 s = 2776 rows / 165 icao24 in 3 ms; vessels 600 s = 3466 rows / 707 mmsi + static (963 rows) in 4 ms; latest-per-id 1 ms. Distinct icao24 within 40 nm of LPPT in the last 120 s: 26 (instantaneous count will be lower, about 19). Nowhere near 300 ms; the spec's cost reasoning holds. Aircraft rows in 120 s: 231 of 819 have null alt_baro (ground or unreported), 55 null callsign.

Blocking
1. **Float32 leak.** `gs_kt` and `track_deg` are Float32 in `STATE_SCHEMA`; Python gives 168.3 -> 168.30000305175781 in JSON. Spec must say `round(float(x), 1)` (gs, track) and `round(..., 1)` for vessel sog/cog/heading is unnecessary (Float64). Also tests should assert 1-decimal values.
2. **Synthetic demo vessel claim is wrong.** Behaviour Vessels step 6 says synthetic matches count so "demo vessel 999000001" shows red. `synthetic_vessel_watchlist` is only used in-memory inside `live_runner` (line ~378); it is not in `vessel_watchlist.parquet`, and the demo vessel position is not written to `data/vessels/`. So `/v1/live/vessels` will never show it. Drop the claim (keep `synthetic` rows counting only if present in the file) and state in Limits that demo synthetic objects do not appear in live positions. Same for aircraft XX-SYN01 unless it is in `watchlist.parquet` (it is in-memory only too).
3. **Latest-per-object recipe is underspecified.** `scan_states` / `scan_vessel_states` already return frames sorted by (id, t) with `unique(...)`; say exactly: `df.unique(subset="icao24", keep="last", maintain_order=True)` on that already-sorted frame (no re-sort), else `keep="last"` without order is not guaranteed. Use `.group_by(...).last()`-style only if sorted first by `t`.

Should fix
4. **nav_status labels vs real data.** Real data contains codes 10 (6 rows), 11 (3), 12 (7), which the spec lumps into `reserved`. ITU: 10 reserved WIG, 11 power-driven vessel towing astern, 12 power-driven vessel pushing ahead/towing alongside, 13 reserved. Map 11 `towing_astern`, 12 `pushing_or_towing_alongside`, 9/10/13 `reserved`. Ship types: also map 20-29 `wing_in_ground`, 58 `medical`, 59 `other`; 38/39/54/56/57 and 1-19 stay null. Real static has 70/60/80/52/90/31/37/55/35/36 so the core table is right.
5. **bbox parsing wording.** "Reuse `EventFilter(bbox=...)`" is ambiguous: `EventFilter` validators raise pydantic `ValidationError`. Specify: `EventFilter(bbox=raw).bbox` inside try/except `ValueError` (ValidationError is a ValueError) -> `err(422, "invalid_parameter", "bbox must be minLon,minLat,maxLon,maxLat")` with a fixed message (never the exception text). Import `err`, `strict_query` from `seclayer.api.params`, `json_response`, `protected` from `seclayer.api.routes` (as `routes_status.py` does).
6. **max_age_s 422 shape.** There is no `RequestValidationError` handler in the repo, so FastAPI's default 422 body applies. Say so and have the test assert only status 422 for `0` and `3601`.
7. **Cache/test hooks must be explicit.** `live_positions.py` must `from seclayer.ingest.writer import scan_states` and `... import scan_vessel_states, read_static` at module level and call `time.monotonic()` via `import time`, otherwise test 14's monkeypatches (`live_positions.scan_states`, `live_positions.time.monotonic`) will not bite. State the key's `data_dir` is `str(state.settings.data_dir)`. Consider caching the serialised JSON dict per key (2000 items `model_dump` is the largest per-request cost after cache hit).
8. **Watchlist loaders raise.** `load_watchlist` and `load_vessel_watchlist` raise `FileNotFoundError` (and `.cast` can raise on a bad file). Say `except Exception` -> empty set/index, mtime key `(path, st_mtime_ns)`, and `watchlist_hexes(df)` returns a sorted list: wrap in `frozenset`.
9. **Static table safety.** `read_static` is already tolerant, but the join must be on a frame deduped by `mmsi` (`unique(subset="mmsi", keep="last")` after sorting by `updated_at`) so a duplicate static row cannot duplicate a vessel item; test 9 should include a duplicate-static case or at least assert one item per mmsi.

Nits
10. Aircraft step 5 optional watchlist fallback of registration/type_code: delete it, ambiguous and untested.
11. "Rows with future `t` (> now + 10 s) are excluded" contradicts the scan end bound `now + 1 s`; say "> now + 1 s".
12. Example `seen_at` has no milliseconds but state `t` is ms (and vessel `t` is us); say `UtcDatetime` serialises as-is, or truncate to seconds explicitly; pick one and test it.
13. Test 3 (overlapping zones) needs two registry airfields near each other (e.g. add a custom one); specify via `SiteRegistry` API, as `test_api_status.py` does. Test 8 data (2005 icao24 rows) is fine for speed.
14. `app.py` import: place `import seclayer.api.routes_live  # noqa: F401` alphabetically between `routes_facilities` and `routes_sites`.
15. A single corrupt Parquet file in the window blanks the whole source for that request (consistent with `status.py`); mention it in Limits rather than fixing.

Checked OK: plain `def` routes (threadpool); no touching of `src/alertsapp`, `src/devconsole`, `src/seclayer/facilities`, ingest or live_runner; tests offline with tmp data dir and named; empty/missing data paths return 200 empty (`scan_*` return empty frames with schema when no files).

### Round 2
Verdict: **CHANGES** (one blocking contradiction; all Round 1 issues 1-15 are resolved in the body, no other new contradictions found).
1. **Blocking: "source column absent in an older file -> digitraffic" cannot work with the reused helper.** Verified: `scan_vessel_states` does `pl.scan_parquet(files, schema=POSITION_SCHEMA)` without `missing_columns="insert"`; a file lacking any column (I tried one without `sog`/`source`) raises `ColumnNotFoundError`, which the spec's own rule turns into "empty vessels for the whole request". `scan_states` has the same shape. `source` is already in `POSITION_SCHEMA` and `_conform` always writes it, so no real file lacks it. Fix: drop the "missing column in older files" wording and test-9 clause (state: `source` is always present; only `fill_null("digitraffic")` for null values, and `aisstream` rows pass through); or, if tolerance is wanted, allow a 2-line change in `ingest/ais/writer.py` (`missing_columns="insert"`), which the spec currently forbids. Recommended: the first, no file change.
2. (nit) Revision 1 says aircraft `source` defaults to `adsb.fi` when null: fine, `source` is a REQUIRED column so it is never null in practice; keep as a harmless guard.

## Revision 1
Issue 1 (Float32): rounding to 1 decimal, ints, test 1b. 2 (synthetic): claim removed, Limits + test. 3 (latest-per-id): `unique(keep="last", maintain_order=True)` on the sorted scan. 4: labels 11/12, ship types 20-29/58/59. 5: bbox via `EventFilter(bbox=).bbox`, fixed message. 6: native 422. 7: module-level imports, `time.monotonic`, str data_dir key. 8: `except Exception` + mtime cache + frozenset. 9: static dedupe + test. 10: fallback deleted. 11: now + 1 s. 12: `seen_at` as-is. 13: test 3 setup. 14: import placement. 15: Limits. New: vessel/aircraft `source` column with defaults (T33).


### Orchestrator decision (after Round 2)
Approved. Binding fix for the Round 2 blocking item: `source` is already a required column in `POSITION_SCHEMA` (always written), so drop the "older files without the column" path and that part of test 9. Use `fill_null("digitraffic")` and pass `aisstream` through unchanged. Do not edit `ingest/ais/writer.py` (T33 owns it).

## Deviations
- Schemas defined in `live_positions.py` (not `schemas.py`).
- Aircraft `source` null guard (`or "adsb.fi"`) is untestable: the writer refuses null `source`; no test for it.
- 404 bodies use the repo's `detail: {code, message}` shape.
- The file-level caches (watchlists, static) are keyed by path + mtime in module dicts; file missing -> empty.
