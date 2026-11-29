# T39 Weather at sites and events: data (T39), exposure (T40), alerts UI (T41)
Status: done
Brief: fetch METAR (airfields) and Open-Meteo (ports, airfields without METAR) into `data/weather.parquet`, plus ERA5 history for past events; expose it through REST, context, status, MCP and A2A; show it on the alerts board and in the event detail. Contract §4.9. Three parts: T39 and T41 run in parallel (disjoint files, T41 against a fake layer); T40 runs after T39.

## Goal
- Let an analyst rule weather in or out as the cause of an `airport_disruption` ("wasn't that just fog?"): every event gets the weather nearest its start, with a fixed assessment (benign, marginal, severe) and a one-line verdict.
- Additive: event schema and detectors are unchanged; weather context is computed on read. The layer never calls a source on a request path.
- User asked for minimal testing (deadline 15:00 today): at most 6 focused tests per part; no extra edge-case suites.
- Contract §4.9 mapping:

| §4.9 bullet | Part |
|---|---|
| Sources (METAR, Open-Meteo current, ERA5 archive) | T39 |
| Weather record, assessment rule | T39 |
| Storage and ingest (parquet, meta, `fetch`, `backfill`, 10-min thread, `--no-weather`) | T39 |
| `weather` status feed in `/v1/status` | T40 (reads `weather_meta.json` written by T39; `status.py` is T40's file) |
| REST `/v1/weather`, context `weather`, status site `weather` | T40 |
| MCP `get_weather`, `explain_event` section | T40 |
| A2A skill and text phrases | T40 |
| Alerts board chip, event detail line | T41 |
| Limits | shown in explain text (T40) and UI attribution (T41) |

## Files
- **T39**
  - create: `src/seclayer/weather/__init__.py`, `model.py`, `metar.py`, `openmeteo.py`, `fetch.py`, `store.py`, `runner.py`, `testing.py`, `__main__.py`; `tests/weather/__init__.py`, `tests/weather/test_weather_data.py`
  - modify: `src/seclayer/live_runner.py` (`--no-weather`, install `weather_extension`)
  - not touched: `pyproject.toml` (the package is already covered like `hazards`; verify the wheel/package list and add the line only if it lists packages explicitly), `src/seclayer/api/*`, `src/alertsapp/*`.
- **T40** (after T39)
  - create: `src/seclayer/api/routes_weather.py`, `tests/api/test_weather_api.py`, `tests/a2a/test_a2a_weather.py`
  - modify: `src/seclayer/api/app.py`, `shared_views.py`, `status.py`, `schemas.py`, `params.py` (only if a weather query builder is needed), `routes_facilities.py` (context), `mcp_server.py`; `src/seclayer/a2a_agent/card.py`, `parser.py`, `executor.py`
  - not touched: `src/seclayer/weather/*`, `src/alertsapp/*`.
- **T41**
  - modify: `src/alertsapp/static/board-helpers.js` (pure helpers, exported on `window.BoardHelpers` and CommonJS as today), `board.js`, `app.js`, `styles.css`
  - create: `tests/alerts_js/weather-helpers.test.cjs`, `tests/alerts/test_alerts_weather.py`
  - not touched: `src/seclayer`, `src/alertsapp/app.py`, `layer_client.py`, `sites.py`, `index.html`. No new Python code is needed: `merge_overview` copies each status row whole into `site.status`, and `/api/alerts/{id}/context` returns the layer body verbatim, so `weather` already passes through (T41 test proves it).
- Test commands: T39 `pytest tests/weather`; T40 `pytest tests/api tests/a2a`; T41 `pytest tests/alerts && node --test tests/alerts_js/*.cjs`.

# Part T39: weather data

## Interfaces
```python
# model.py
Assessment = Literal["benign", "marginal", "severe"]
class WeatherSource(BaseModel): name: str; license: str; url: str; retrieved_at: datetime
class WeatherRecord(BaseModel):          # fields exactly as Contract §4.9
    id: str; site: str; site_kind: Literal["airfield", "port", "point"]
    point: tuple[float, float]           # lon, lat (site point from the registry)
    observed_at: datetime                # UTC-aware; serialised "…Z" (reuse hazards.model.to_iso_z)
    kind: Literal["observation", "reanalysis"]
    temp_c: float | None; wind_dir_deg: int | None; wind_kt: float | None; gust_kt: float | None
    visibility_m: float | None; ceiling_ft: float | None; cloud_cover_pct: float | None
    precip_mm: float | None; weather_code: int | None; wx: str | None
    flight_category: Literal["VFR", "MVFR", "IFR", "LIFR"] | None; raw: str | None
    assessment: Assessment; assessment_reasons: list[str]; source: WeatherSource
def assess(*, visibility_m, ceiling_ft, wind_kt, gust_kt, weather_code, wx) -> tuple[Assessment, list[str]]: ...
def to_iso_z(dt) -> str

# metar.py
def parse_metar(obj: dict, site: str, point: tuple[float, float], retrieved_at: datetime) -> WeatherRecord | None
def fetch_metars(http: HttpClient, icaos: Sequence[str], retrieved_at: datetime) -> dict[str, WeatherRecord]
# openmeteo.py
def parse_current(obj: dict, site: str, site_kind: str, point, retrieved_at) -> WeatherRecord | None
def fetch_current(http, sites: Sequence[tuple[str, str, tuple[float, float]]], retrieved_at) -> dict[str, WeatherRecord]
def parse_archive(obj: dict, site: str, site_kind: str, point, retrieved_at) -> list[WeatherRecord]   # hourly ERA5
def fetch_archive(http, site, site_kind, point, start: date, end: date, retrieved_at) -> list[WeatherRecord]

# fetch.py
SitesFn = Callable[[], tuple[list, list]]   # (airfield sites, port sites) from the registry; each has .icao/.locode, .point
def run_fetch(data_dir: Path, sites: SitesFn, *, http: HttpClient | None = None, now=utcnow) -> FetchResult
def run_backfill(data_dir: Path, sites: SitesFn, *, http=None, now=utcnow, events: EventStore | None = None) -> FetchResult
def main(argv=None, *, http=None) -> int      # python -m seclayer.weather fetch | backfill | stats
# store.py
class WeatherStore:
    def __init__(self, path: Path, *, now=utcnow); @classmethod def from_settings(cls, settings)
    def reload_if_changed(self) -> None                       # stat only, never raises; corrupt/missing file = empty
    def latest(self, site: str | None = None) -> list[WeatherRecord]   # kind=observation, newest per site; sorted by site
    def at(self, site: str, when: datetime, window_h: float = 3) -> WeatherRecord | None
    def nearest_site(self, point: tuple[float, float], radius_km: float = 25) -> tuple[str, float] | None  # (site, distance_km)
    def meta(self) -> dict;  def __len__(self) -> int
def write_records(path: Path, records: Sequence[WeatherRecord]) -> None   # merge + dedupe on id + prune, atomic
# runner.py
class WeatherRunner  # same shape as HazardsRunner: start/run_once/close, daemon thread "seclayer-weather", first_delay_s 3
def weather_extension(settings, environ=None)   # installs app.state.weather_runner; env SECLAYER_WEATHER_INTERVAL_S (default 600)
# testing.py
def make_weather(**overrides) -> WeatherRecord;  def write_weather_parquet(path, records) -> None;  FIXED_NOW
```

## Behaviour
1. **Assessment (`assess`)**, unknown (`None`) inputs are skipped. Collect triggers per tier, return the highest tier reached and only that tier's reasons (benign: `[]`).
   - severe: `visibility_m < 1500` ("visibility {n} m"), `ceiling_ft < 500` ("ceiling {n} ft"), `wind_kt >= 30` ("wind {n} kt"), `gust_kt >= 40` ("gust {n} kt"), thunderstorm ("thunderstorm": WMO 95-99 or METAR `wx` token containing `TS`), freezing precipitation ("freezing precipitation": WMO 56, 57, 66, 67 or token containing `FZ`).
   - marginal: `visibility_m < 5000`, `ceiling_ft < 1500`, `wind_kt >= 20`, `gust_kt >= 30`, snow ("snow": WMO 71-77, 85, 86 or token containing `SN`), fog ("fog": WMO 45, 48 or token containing `FG`).
   - `wx` tokens: split on spaces, strip leading `+`/`-`, substring match (so `TSRA`, `FZRA`, `-SN` match; `BR` mist is not fog).
   - Numbers in reasons are rounded to int.
2. **METAR (`parse_metar`)**, one object of the AWC JSON list:
   - `observed_at` = `obsTime` (epoch s, UTC); fall back to `reportTime`. Skip the object (return None) if neither parses.
   - id `metar-{ICAO}-{observed_at:%Y%m%dT%H%MZ}`; `kind=observation`; `site_kind=airfield`; `point` = registry point.
   - `temp_c` = `temp`; `wind_kt` = `wspd`; `gust_kt` = `wgst`; `wind_dir_deg` = `wdir` if int, `None` if `"VRB"`.
   - `visibility_m`: `visib` is statute miles; number x 1609.34 (rounded), the string `"6+"` (or any `N+`) = 10000.
   - `ceiling_ft` = lowest `base` among `clouds` layers with cover `BKN`, `OVC` or `OVX` (None if none). `cloud_cover_pct`: worst layer cover mapped FEW 25, SCT 50, BKN 75, OVC/OVX 100, CLR/SKC/CAVOK 0; None if `clouds` missing.
   - `wx` = `wxString`; `flight_category` = `fltCat` if one of the four values; `raw` = `rawOb`; `weather_code`, `precip_mm` = None.
   - Source: `NOAA AWC METAR`, license "US public domain", url `https://aviationweather.gov/api/data/metar`.
   - `fetch_metars`: one request `GET …/metar?ids=A,B,C&format=json` for all airfields (comma-joined), keyed by `icaoId`; stations absent from the answer are simply missing.
3. **Open-Meteo current**: one request with comma-separated `latitude`/`longitude` lists for all requested sites and `current=temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,visibility,cloud_cover,precipitation,weather_code&wind_speed_unit=kn`; the answer is one object for one site, a list for several (handle both; a list shorter than the request means those sites are missing).
   - `current.time` is UTC without `Z`; id `om-{SITE}-{time:%Y%m%dT%H%MZ}`; `kind=observation`; `source.name` "Open-Meteo", license "CC BY 4.0", url `https://api.open-meteo.com/v1/forecast`.
   - `ceiling_ft`, `wx`, `raw`, `flight_category` None; `cloud_cover_pct`, `precip_mm`, `weather_code`, `visibility_m` as given.
4. **Open-Meteo archive (ERA5)** (`fetch_archive`): `GET https://archive-api.open-meteo.com/v1/archive?latitude&longitude&start_date&end_date&hourly=temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,cloud_cover,precipitation,weather_code&wind_speed_unit=kn`. One record per hour: id `era5-{SITE}-{time:%Y%m%dT%H%MZ}`, `kind=reanalysis`, `visibility_m` and `ceiling_ft` None (ERA5 has none), source `Open-Meteo ERA5` / "CC BY 4.0" / the archive url. Hours whose values are all null are dropped (ERA5 lags about 5 days).
5. **`run_fetch`**: read sites via `sites()`.
   - Airfields: METAR for all. An airfield without a METAR record falls back to Open-Meteo current. Ports: Open-Meteo current. All Open-Meteo sites go in one request.
   - Fail soft per source: an `HttpError` or parse failure marks that source `failed` in the meta and never blocks the other; fallbacks only run for the airfields the METAR source did not return (all of them if it failed).
   - Append the new records with `write_records`, then write `data/weather_meta.json`:
     `{"fetched_at": "…Z", "records_total": n, "sources": {"metar": {"status": "ok|failed|skipped", "last_ok_at": "…Z"|null, "records": n, "error": str|null}, "openmeteo": {…}, "era5": {…}}}`. A source's `last_ok_at` is carried over from the previous meta when it fails.
   - `FetchResult(total, sources: dict[str, SourceResult])`; `run_fetch` never raises for network errors.
6. **`write_records`** (the only writer; same atomic tmp + `os.replace` pattern as `hazards.store`, reuse `seclayer.facilities.store.write_frame`): read existing rows, concat, dedupe on `id` (new wins), drop rows with `kind=observation` and `observed_at` older than 14 days (relative to `now`), keep all `reanalysis` rows. Columns are the record fields flat; `assessment_reasons` as a JSON string; `source_*` flat columns; timestamps `Datetime("us","UTC")`.
7. **`WeatherStore`**: immutable snapshot swapped by `reload_if_changed()` on file mtime/size change; missing or corrupt file = empty store, never raises (copy `HazardStore`).
   - `latest(site)`: kind `observation` only; newest `observed_at` per site (tie: source rank metar, openmeteo); `site` is matched upper-case.
   - `at(site, when, window_h)`: all kinds; the record with the smallest `|observed_at - when|` within `window_h`; ties by source rank metar < openmeteo < era5; None if nothing in range.
   - `nearest_site(point, radius_km)`: over the sites that have at least one record (point from the newest record), haversine; nearest within the radius, else None.
8. **`run_backfill`**: events from `EventStore.from_settings`-style access (`events` param for tests); read all stored events of any type whose subject has `airfield` or `port`.
   - Per site, the window is `[min(time.start) - 3 h, max(time.end) + 3 h]`; request ERA5 for the covering date range in one call per site (split into chunks of 31 days), keep only hours inside some event's window, skip sites not in the registry (point unknown) and dates newer than `now - 5 days`.
   - Idempotent (dedupe on id). `meta.sources.era5` updated. Events of one site spanning more than 31 days are chunked, not refused.
9. **CLI** `python -m seclayer.weather`: `fetch` (one `run_fetch`), `backfill` (`run_backfill`), `stats` (prints counts per site and kind, newest and oldest `observed_at`, and per-source meta; exit 0, also for an empty store). The CLI builds its sites from `SiteRegistry.from_settings(settings)`; implementer must confirm that this read does not rewrite an existing `data/sites.json` (if it would, read the file without seeding). `fetch` and `backfill` exit 0 unless every source failed (exit 1).
10. **Runner**: copy `hazards.runner` with `interval_s=600`, env `SECLAYER_WEATHER_INTERVAL_S` (invalid value ignored with a warning, min 1 s), thread `seclayer-weather`, first fetch after 3 s, close joins 3 s. Inside the layer process the extension passes `sites = lambda: (app.state.site_registry.list_airfields(), app.state.site_registry.list_ports())` so runtime-added sites are picked up on the next cycle. `live_runner.py`: `--no-weather` ("do not run the 10-min weather fetch thread (METAR/Open-Meteo)"); otherwise `extensions.append(weather_extension(settings))` next to the hazards line.
11. **HTTP**: reuse `seclayer.hazards.http.HttpClient` (same retries, injectable transport). User-Agent stays the generic one; no personal data in requests.

## Data examples
METAR object (verified 29 Nov) with site EKCH, point `[12.656, 55.618]` becomes:
```json
{"id":"metar-EKCH-20261129T1050Z","site":"EKCH","site_kind":"airfield","point":[12.656,55.618],
 "observed_at":"2026-11-29T10:50:00Z","kind":"observation","temp_c":1,"wind_dir_deg":150,"wind_kt":19,"gust_kt":null,
 "visibility_m":10000,"ceiling_ft":1400,"cloud_cover_pct":75,"precip_mm":null,"weather_code":null,"wx":null,
 "flight_category":"MVFR","raw":"METAR EKCH 291050Z 15019KT 9999 BKN014 01/M03 Q1028 BECMG SCT013",
 "assessment":"marginal","assessment_reasons":["ceiling 1400 ft"],
 "source":{"name":"NOAA AWC METAR","license":"US public domain","url":"https://aviationweather.gov/api/data/metar","retrieved_at":"2026-11-29T11:02:10Z"}}
```
Note: Contract §4.9's sample shows `benign` with reason "wind 19 kt"; by the fixed rule a 1400 ft ceiling is marginal and 19 kt triggers nothing, so the rule wins and the sample is illustrative only.

Open-Meteo current `{"current":{"time":"2026-11-29T11:15","temperature_2m":1.1,"wind_speed_10m":12.4,"wind_gusts_10m":21.0,"wind_direction_10m":140,"visibility":42020.0,"cloud_cover":100,"precipitation":0.0,"weather_code":3}}` for port FIHEL becomes id `om-FIHEL-20261129T1115Z`, `site_kind` `port`, `wind_kt` 12.4, `visibility_m` 42020, `assessment` `benign`, `assessment_reasons` `[]`.

## Errors and edge cases
- `visib` null or absent: `visibility_m` None. `wdir` `"VRB"`: None. METAR with no `clouds` array: ceiling and cover None.
- Open-Meteo answer with `{"error": true, "reason": …}` or a missing `current`: that site is skipped; the source is `failed` only when no site could be parsed.
- Empty site registry: `run_fetch` writes meta with all sources `skipped`, returns total 0.
- A site added at runtime has no records until the next cycle; `latest(site)` returns `[]`.
- Backfill with no events: prints "0 events" and exits 0.

## Tests (`tests/weather/test_weather_data.py`, all offline, injected transport)
1. `assess`: parametrised table (vis 1400, ceiling 400, wind 30, gust 40, wx `TSRA`, wx `-FZRA`, WMO 95 are severe; vis 4000, ceiling 1400, wind 20, gust 30, wx `SN`, WMO 45 are marginal; all clear is benign; unknown values skipped; reasons only of the final tier).
2. `parse_metar` on the verified EKCH object: record equals the example above; `visib: "6+"` gives 10000; `wdir: "VRB"` gives None; two layers `FEW010 OVC030` give ceiling 3000.
3. `parse_current` single object and list answer; `parse_archive` 3 hourly rows with one all-null hour dropped, `kind=reanalysis`, no visibility.
4. `WeatherStore`: `latest` returns the newest observation per site and ignores reanalysis; `at` picks the nearest within 3 h and is None outside; `nearest_site` 25 km boundary; `reload_if_changed` picks up a rewrite; corrupt file is empty.
5. `run_fetch` with a fake transport: METAR missing for one airfield falls back to Open-Meteo; METAR source failing (500s) still writes ports and marks `metar: failed` in meta; second run dedupes; 14-day pruning keeps a `reanalysis` row.
6. `run_backfill` with two fake events at EKCH: one ERA5 request, only hours inside event windows ± 3 h kept, rerun adds nothing.

## Out of scope
Forecasts, TAF, SIGMET, radar; weather for arbitrary points (only monitored sites); a detector that suppresses or down-weights events by weather; METAR for ports; a configurable assessment rule.

## Review
APPROVE (orchestrator, 29 Nov 12:37; no separate reviewer, deadline). Writer's choices 1–7 accepted; Contract sample record corrected to `marginal`.
<filled in by the reviewer: verdict + numbered issues>

## Deviations
- `fetch_metars` gains a keyword `points: Mapping[str, (lon, lat)]` (registry points; fallback: lat/lon in the METAR object), because `parse_metar` needs the registry point and the specified signature had none.
- Registry sites carry `.lat`/`.lon` (no `.point`); `run_fetch`/`run_backfill` read `.point` if present, else `(lon, lat)`.
- `write_records` takes an extra keyword `now` (default `utcnow`) for the 14-day pruning; `testing.write_weather_parquet` uses `FIXED_NOW`.
- `WeatherStore.sites()` added (sorted site codes with records) for tests/T40; `WeatherRecord.point` is stored as `lon`/`lat` columns.
- `weather_meta.json` also carries `schema: 1`; `run_fetch` keeps the previous `era5` meta entry, `run_backfill` keeps `metar`/`openmeteo`.
- CLI is read-only on the registry: an existing `data/sites.json` is only read (verified: mtime and size unchanged after `fetch`/`backfill`); if it is missing, the seed set is built in a temp dir so the CLI never creates it. `stats` takes `--data-dir` like the other commands.
- Real run 29 Nov: `backfill` found 5 stored events, all newer than now - 5 days, so ERA5 was skipped (0 rows, status `skipped`); the ERA5 path is covered only by the offline test.
- Tests: 6 spec items as 21 test cases (parametrised `assess` table counts as one item).

# Part T40: weather exposure (REST, context, status, MCP, A2A)

## Interfaces
```python
# shared_views.py (additions)
WEATHER_CONTEXT_RADIUS_KM = 25.0; WEATHER_WINDOW_H = 3
def get_weather_store(state) -> WeatherStore                  # state.weather_store after reload_if_changed()
def weather_row(rec: WeatherRecord, distance_km: float | None = None) -> dict   # record json + distance_km
def event_weather(store: WeatherStore, event: Event) -> dict | None
def weather_lines(w: dict, event: Event) -> list[str]
def explain_event_text(event, context=None, hazards=None, weather: dict | None = None) -> str   # new last param, default None
def event_context(store, event, radius_km=..., hazard_store=None, weather_store=None) -> dict    # adds "weather" when weather_store is not None
# schemas.py: WeatherItem (WeatherRecord fields + distance_km: float | None), WeatherPage{items},
#   SiteWeatherOut{assessment, flight_category, wind_kt, visibility_m, observed_at}, EventContext.weather: WeatherItem | None = None,
#   AirfieldStatusOut.weather / PortStatusOut.weather: SiteWeatherOut | None = None; FeedOut.domain gains "weather"
# app.py: create_app(..., weather_store: WeatherStore | None = None) -> app.state.weather_store (WeatherStore.from_settings by default)
```

## Behaviour
1. **`GET /v1/weather?airfield=&port=&near=lon,lat&radius_km=25&at=&limit=`** (`routes_weather.py`, registered in `app.py` with the other routes; `strict_query`, `X-API-Key`). `airfield` and `port` are repeatable (comma-separated also accepted); codes are upper-cased.
   - Sites: the union of the `airfield` and `port` values; `near` instead selects every site with a record whose `nearest_site` distance is within `radius_km` (default 25, `0 < r <= 100`). Giving a site filter and `near` together: 422 `invalid_parameter` ("use a site filter or near, not both"). No filter at all: all sites that have a record.
   - Without `at`: `store.latest(site)` per selected site. With `at` (ISO 8601, `Z` or offset; naive = 422 `invalid_parameter`): `store.at(site, at)` per site, sites with no record in range are omitted.
   - Unknown site code: empty `items`, not 404. Order: by distance with `near`, else by site. `limit` 1..200 (default 50). Response `{items: WeatherItem[]}`; `distance_km` is set only with `near`, else null.
2. **`event_weather(store, event)`**: site = `event.subject.airfield` or `event.subject.port`; `rec = store.at(site, event.time.start)`. If there is no site or no record, use `store.nearest_site(event_point(event), 25)` and `store.at(thatsite, event.time.start)`. Returns `weather_row(rec)` or None.
3. **Context**: `event_context` adds `weather` (dict or None) when `weather_store` is given; `routes_facilities.get_event_context` passes `get_weather_store(request.app.state)`. The key is therefore always present on REST (null when nothing found); MCP `get_event_context` passes the store as well.
4. **Status**: `build_status` fills `weather` on each airfield and port row from `store.latest(site)` as `{assessment, flight_category, wind_kt, visibility_m, observed_at}`, else null; never raises (wrap in try/except, debug log). Add `_weather_feed(data_dir, state, now)` next to `_hazards_feed`: feed `weather`, domain `weather`, `last_ok_at` = newest source `last_ok_at` in `weather_meta.json`, `last_error` = "; ".join of `"{name}: {error}"` for failed sources, "weather fetch not running" if `fetched_at` older than 30 min and no live `app.state.weather_runner`; None when there is no meta and no runner; no status yet row when the runner exists but no meta.
5. **Explain** (`weather_lines`, appended after the hazards lines, before the AIS and the closing caveat lines; `explain_event_text(..., weather=None)` adds nothing, so golden explain tests without weather data stay unchanged). `MCP explain_event` and the A2A explain path pass `event_weather(get_weather_store(...), event)` when it is not None. Two lines, plus one caveat line for reanalysis:
   ```
   Weather at event time ({source label} {site}, observed {HH:MMZ} {N} min before|after event start): wind {dir}° {kt} kt[ gusting {g}], visibility {v}, ceiling {c} ft, temp {t} °C, flight category {cat}.
   Weather assessment: {assessment}[ ({reasons joined by ", "})]. {verdict}
   ERA5 reanalysis has ~31 km resolution and no visibility or ceiling: fog cannot be ruled out.   (only when kind == reanalysis)
   ```
   - Unknown fields are omitted from line 1. Source label: `METAR`, `Open-Meteo`, `ERA5`. `{v}` is `10 km or more` for 9999+, else metres below 1000, else km with one decimal.
   - Verdict: benign "benign: weather unlikely to explain the disruption"; severe "severe: weather may explain it"; marginal "marginal: weather may have contributed, not conclusive" (the Contract defines only the first two; see Open questions in the report).
   - For `watchlist_flight` and `watchlist_vessel` events the section is still added when a record exists (weather there is context only); the verdict wording is the same.
6. **MCP `get_weather(airfield=None, port=None, event_id=None, near=None, at=None, radius_km=25)`** (read-only, same `@mcp.tool()` style, `_tool_error` codes as `find_hazards`): exactly one of `airfield`, `port`, `event_id`, `near` else `invalid_parameter`. `event_id` returns the `event_weather` record as a one-item list (or text "no weather record for this event"); others mirror REST. Output: list of weather rows (`CallToolResult` with JSON text blocks and `structuredContent`, as `find_hazards`); empty gives text "no weather records match". `at` ISO string, invalid gives `invalid_parameter`.
7. **A2A**: card skill `get_weather` ("Weather at a site or event", METAR/Open-Meteo/ERA5, examples `weather at EKCH`, `weather at port FIHEL`, `weather for evt_…`, a data-part example; tags weather, air, maritime). `parser.py`: skill name `get_weather` added to `_SKILLS`, new request fields reuse `airfield`, `port`, `id` plus `at: str | None`; text phrases `weather at <ICAO>`, `weather at port <LOCODE>`, `weather for evt_<ULID>` (case-insensitive keyword, same tokenizer rules as the hazards phrases); the three phrases are appended to `EXAMPLES` (update any existing test that pins the exact `EXAMPLES` text). `executor.py` `_get_weather`: same lookup as the MCP tool; artifact `weather` with a text part (one line per record: site, observed, assessment, wind, visibility) and a data part `{"count": n, "weather": rows}`; for an event id the data part holds the one row or the text "no weather record for this event". Unknown event id gives the existing `input-required` style error used by `explain_event`.

## Data examples
`GET /v1/events/evt_…/context` for the EKCH event of 22 Sep 2025 (ERA5 backfilled) gains:
```json
"weather": {"id":"era5-EKCH-20250922T1900Z","site":"EKCH","site_kind":"airfield","kind":"reanalysis","observed_at":"2025-09-22T19:00:00Z",
  "wind_kt":9.5,"gust_kt":16.0,"visibility_m":null,"ceiling_ft":null,"cloud_cover_pct":20,"weather_code":1,
  "assessment":"benign","assessment_reasons":[],"distance_km":null, "…":"other record fields"}
```
Explain text then reads: "Weather at event time (ERA5 EKCH, observed 19:00Z 0 min after event start): wind 240° 9.5 kt gusting 16.0 ... Weather assessment: benign. benign: weather unlikely to explain the disruption" followed by the ERA5 caveat line.

## Errors and edge cases
- Empty or missing weather file: `/v1/weather` returns `{items: []}`, context `weather: null`, status `weather: null`, explain unchanged, MCP/A2A "no weather" text. No endpoint raises 5xx for missing data.
- `at` older than the 14-day observation retention and without reanalysis: no record (omitted/null).
- `near` with a bad value reuses the existing `invalid_near` handling (422 `invalid_parameter`).

## Tests (`tests/api/test_weather_api.py`, `tests/a2a/test_a2a_weather.py`; use `weather.testing` and the existing app fixtures)
1. REST: `GET /v1/weather` returns the latest per site; `?airfield=EKCH&at=…` returns the nearest record within 3 h and omits sites outside; `?near=` carries `distance_km` sorted; both a site filter and `near` gives 422; no key gives 401.
2. Context: `/v1/events/{id}/context` has `weather` for an event at EKCH (record nearest `time.start`) and `null` when the store is empty; a vessel event at port FIHEL finds the port record; an event with no site uses the 25 km nearest site.
3. Status: `/v1/status` airfield and port rows carry `weather` (`assessment`, `wind_kt`, `observed_at`); `weather` feed present with domain `weather` after a meta file exists; both null/absent without data.
4. Explain: with a weather record the text contains "Weather at event time" and the matching verdict (benign and severe cases); with an empty store the text equals the old golden explain output (A2A `GOLDEN_EXPLAIN` still passes unchanged).
5. MCP `get_weather`: by `airfield`, by `event_id`; two selectors give `invalid_parameter`.
6. A2A: parser turns `weather at EKCH`, `weather at port FIHEL`, `weather for evt_…` into the right request; one executor round trip (`weather at EKCH`) returns the `weather` artifact; the Agent Card lists `get_weather`.

## Out of scope
Weather webhooks, `EventFilter` weather fields, weather in alert rules, changing event scoring.

## Review
<filled in by the reviewer: verdict + numbered issues>

## Deviations
<filled in by the implementer>

# Part T41: alerts app weather chip and event detail line

## Interfaces
Pure helpers in `board-helpers.js` (exported on `window.BoardHelpers` and CommonJS, as the hazards helpers):
```js
WEATHER_STALE_MS = 3 * 3600 * 1000
weatherChipModel(w, nowMs) -> null | {text, tone: 'benign'|'marginal'|'severe'|'stale', title}
  // w = site.status.weather: {assessment, flight_category, wind_kt, visibility_m, observed_at} or null
weatherEventModel(w, eventStartMs) -> null | {headline, detail, assessment, reasons: string[], verdict, caveat: string|null, attribution}
  // w = context.weather record (full record as in Contract §4.9)
formatVisibility(m) -> '10 km+' | '800 m' | '4.5 km' | null
```
Layer fields used (Contract §4.9): status site rows `weather` (via `/api/sites/overview` -> `site.status.weather`) and event context `weather` (via `/api/alerts/{id}/context`).

## Behaviour
1. **Board chip.** In `renderList()` in `board.js`, after the site's line 2 (the counts line), append `<div class="site-wx"><span class="wx-chip wx-{tone}" title="…">{text}</span></div>` when `weatherChipModel` is non-null; nothing when `s.weather` is absent (older layer) or null. Applies to airfields and ports. No new request and no new proxy: the data comes with the existing overview poll.
   - `text` = parts joined by ` · `, skipping unknown ones: `flight_category`, `{wind_kt} kt` (rounded), `formatVisibility(visibility_m)`; if all are unknown, the assessment word. Example `MVFR · 19 kt · 10 km+`.
   - `tone` = `assessment`, except `stale` when `observed_at` is older than 3 h (then `text` is suffixed ` (old)`) or unparsable.
   - `title`: "{Assessment} weather, observed {HH:MMZ}. METAR/Open-Meteo; not an aviation briefing." Colours reuse the existing palette tokens: benign green, marginal amber, severe red, stale grey, as in the hazard and live-position styles; also distinguish by text (the assessment appears in `title` and as a leading glyph character: `●` benign, `▲` marginal, `■` severe), not by colour alone.
2. **Event detail.** In `app.js`, add a section "Weather at event time" below "Nearby hazards", fed by the same context request the hazards section already makes (reuse `contextFor`; no second request).
   - `ctx.weather` undefined (older layer) removes the section; `null` shows the subtle text "No weather record near this event".
   - Otherwise render: headline `{METAR|Open-Meteo|ERA5 reanalysis} {site}, {HH:MMZ}, {N} min before|after event start`; detail `wind {dir}° {kt} kt[ gusting g] · visibility {v} · ceiling {c} ft · {cat}` (unknown parts skipped); a pill with the assessment and the reasons in text; the verdict sentence; for `kind == "reanalysis"` the caveat "ERA5 is ~31 km reanalysis without visibility or ceiling, so fog cannot be ruled out"; an attribution line ("NOAA AWC METAR, public domain" / "Weather data by Open-Meteo.com, CC BY 4.0" / "ERA5 via Open-Meteo, Copernicus C3S, CC BY 4.0") from `source.name`.
   - The verdict strings are the same three as the layer's explain text (benign "weather unlikely to explain the disruption", marginal "weather may have contributed, not conclusive", severe "weather may explain it"); keep them in one constant.
   - All text via `textContent`/DOM nodes; unknown or malformed fields never throw (a non-object `weather` is treated as absent).
3. **Styles** in `styles.css`: `.site-wx`, `.wx-chip` plus the four tones, `.weather` detail section reusing the `.hazards` section look. Dark/light consistent with existing tokens; the chip must wrap on a 400 px wide sidebar without horizontal scroll.

## Data examples
`site.status.weather = {"assessment":"marginal","flight_category":"MVFR","wind_kt":19,"visibility_m":10000,"observed_at":"2026-11-29T10:50:00Z"}` at 11:20Z gives chip text `▲ MVFR · 19 kt · 10 km+`, tone `marginal`. The same at 15:00Z gives tone `stale`, text `▲ MVFR · 19 kt · 10 km+ (old)`.
`context.weather` ERA5 benign record gives headline "ERA5 reanalysis EKCH, 19:00Z, 0 min after event start", verdict "benign: weather unlikely to explain the disruption", the ERA5 caveat and attribution.

## Errors and edge cases
- `weather` missing, null or not an object: no chip. `observed_at` invalid: chip tone `stale`. `wind_kt`/`visibility_m` null: parts skipped.
- Context request fails: the weather section follows the hazards section's existing error behaviour (removed or shows the same retry text); no console error.

## Tests (against a fake layer, no dependency on T40 code)
1. `tests/alerts_js/weather-helpers.test.cjs`: `weatherChipModel` (fresh marginal, stale after 3 h, null, all-unknown fields falls back to the assessment word, severe glyph); `weatherEventModel` (benign METAR with verdict; severe with reasons; reanalysis adds caveat; malformed input returns null); `formatVisibility` (10000, 800, 4500).
2. `tests/alerts/test_alerts_weather.py`: with the fake layer used in `test_alerts_hazards.py`, `GET /api/sites/overview` keeps `weather` inside `site.status`, and `GET /api/alerts/{id}/context` returns `weather` untouched (and a layer without the key still gives 200). Optionally one static check that `app.js`/`board.js` reference `weatherChipModel`/`weatherEventModel` and that the "Weather at event time" heading exists.

## Out of scope
A board weather map layer, a `/api/weather` proxy (no UI consumer in this part; add only if a later task needs it), alert rules on weather, weather in Slack messages, headless browser checks beyond the orchestrator's own e2e.

## Review
<filled in by the reviewer: verdict + numbered issues>

## Deviations

T40 (implementer report, recorded by orchestrator):
1. `SiteWeatherOut` and the status-row `weather` fields live in `status.py` next to the other status models; only `WeatherItem`, `WeatherPage`, `EventContext.weather` are in `schemas.py`.
2. The three A2A example phrases are inserted after "floods near EKCH" (keeps the `EXAMPLES[-3:]` pin in `test_a2a_parser.py`).
3. `select_weather` in `routes_weather.py` is shared by REST, MCP and A2A; it imports `_haversine_km` from the weather store.
4. A2A tests write fixtures to `settings.data_dir/weather.parquet` (a2a conftest not editable).
5. The text parser also accepts `weather near <place>` and `weather at lon,lat`; the data part accepts `near`, `airfield`, `port`, `event_id`, `at`, `radius_km`.
6. Tool-list tests updated for `get_weather`: `tests/api/test_api_mcp.py`, `test_api_facilities_mcp.py`, `test_api_hazards_mcp.py`. No golden file edited.
- T41: the chip is appended inside the site row button (after the counts line), not outside it, so the whole row stays one click target. A `weather` object with an unknown `assessment` is treated as absent (no chip, section removed). The event pill reads `{glyph} {assessment}: {reasons}`; `WEATHER_GLYPHS`, `WEATHER_VERDICTS` are also exported. The event-detail verdict is shown capitalised. No headless browser check was run (minimal testing requested).
