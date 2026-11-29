# T35 Hazards data (fetchers, normaliser, store, CLI, live-runner thread)
Status: approved (orchestrator round 2, 29 Nov: all 10 review items applied; split into T35a store side and T35b fetch side)
Brief: Fetch fire and flood hazard zones (EFFIS WFS, GDACS, optionally CEMS Rapid Mapping), normalise them to the Hazard record (CLAUDE.md §4.8, binding), write `data/hazards.parquet` + `data/hazards_meta.json`, and give the layer a read-only `HazardStore`, a `fetch` CLI, a 15-min live-runner thread and a `hazards` row in `/v1/status`.

Contract: §4.8 Hazard record. T36 (REST/MCP/A2A) and T37 (UI) code against "Interfaces"; keep names and shapes. REST/MCP/A2A are NOT in this task.

## Goal
1. `python -m seclayer.hazards fetch` calls the sources (each fails soft), normalises, merges per source, prunes, writes Parquet + meta atomically.
2. `HazardStore` answers get / query / nearest / coverage; thread-safe; reloads on file change; a missing file is an empty store. Distance to a hazard is the distance to its geometry (0 if inside).
3. The live runner runs the same fetch every 15 min in a daemon thread (`--no-hazards` disables); `/v1/status` gains a `hazards` feed.

The layer never calls the sources on a request path. No new dependency: shapely is NOT installed (`uv pip list`: only httpx 0.29, polars 2.2, h3 4.5.1, respx present), so geometry is pure Python (`geometry.py`).

## Files
Two implementation tasks with disjoint files. **T35a** (store side) is all T36 needs, so T36 can start when it lands. **T35b** (fetch side) depends on T35a (`build_record` uses `model` + `geometry`). One agent may do both in sequence.

T35a (model, geometry, store, testing):
- create: `src/seclayer/hazards/__init__.py` (re-export `Hazard`, `HazardHit`, `HazardQuery`, `HazardRecord`, `HazardStore`, `Kind`, `Status`)
- create: `src/seclayer/hazards/model.py`, `geometry.py`, `store.py` (includes the atomic Parquet writer `write_records(path, records)` and `read_records(path) -> list[HazardRecord]`), `testing.py`
- create: `tests/hazards/__init__.py`, `tests/hazards/conftest.py` (network blocker, copy `tests/facilities/conftest.py`), `tests/hazards/test_geometry.py`, `tests/hazards/test_store.py`

T35b (fetchers, normaliser, CLI, runner, status):
- create: `src/seclayer/hazards/http.py`, `normalise.py`, `effis.py`, `gdacs.py`, `cems.py`, `fetch.py` (orchestration + `main`), `runner.py` (thread + extension), `__main__.py` (as `facilities/__main__.py`)
- create: `tests/hazards/test_http.py`, `test_normalise.py`, `test_effis.py`, `test_gdacs.py`, `test_cems.py`, `test_fetch.py`, `test_runner.py`; `tests/fixtures/hazards/*` (recorded, see Tests); `tests/api/test_status_hazards.py`
- modify: `src/seclayer/live_runner.py` (arg `--no-hazards`; in `main()` after the ring-fetch extension append `hazards_extension(settings)` unless set; nothing else)
- modify: `src/seclayer/api/status.py` (`FeedOut.domain` Literal gains `"hazard"`; `_hazards_feed(...)`; one `feeds.append`). `FeedOut` lives here (not in `schemas.py`); `EventFilter.domain` (`filters.py`, `models.py`) is a different enum and stays untouched.
- Before editing `status.py` the implementer greps `tests/` (status, devconsole, alerts proxy) for exact `domain` values or feed-list equality; after adding `--no-hazards` it runs `tests/test_live_maritime.py` (parser defaults) and the whole suite.
- Consumers: the board (`board-helpers.js`) picks feeds by `domain === "air"|"maritime"`, so a `hazard` feed is ignored there already; T37b must keep ignoring it when picking those feeds.
- No `pyproject.toml`, `config.py` or `api/app.py` edit. Only `status.py` touches an API shape (additive enum value, approved in §4.8).

## Interfaces

### model.py
```python
Kind = Literal["wildfire", "burnt_area", "flood", "other"]
Status = Literal["active", "recent", "past"]
Severity = Literal["low", "medium", "high"]

class HazardSource(BaseModel):
    name: Literal["EFFIS", "GDACS", "CEMS-RM"]; license: str; url: str | None; retrieved_at: UtcDatetime
class Hazard(BaseModel):                       # exactly §4.8
    id: str; kind: Kind; status: Status; name: str
    geometry: dict | None                      # GeoJSON Polygon|MultiPolygon|Point, WGS84, lon/lat
    point: tuple[float, float]; h3: str        # centroid (lon, lat) 6 dp; res 7
    bbox: tuple[float, float, float, float]    # minLon, minLat, maxLon, maxLat
    country: str | None; severity: Severity | None; area_ha: float | None
    observed_at: UtcDatetime; updated_at: UtcDatetime; source: HazardSource
@dataclass(frozen=True)
class HazardRecord:                            # fetcher output; store-internal extras
    hazard: Hazard; ref_at: datetime           # latest activity time (see status rules)
    is_current: bool                           # source says "still ongoing"
class HazardHit(BaseModel): hazard: Hazard; distance_km: float | None = None   # 3 dp
class HazardQuery(BaseModel):
    kinds: list[Kind] | None = None; statuses: list[Status] | None = None
    country: str | None = None
    bbox: tuple[float, float, float, float] | None = None      # hazard bbox intersects this
    near: tuple[float, float] | None = None                    # lon, lat
    radius_km: float = Field(50, gt=0, le=500)
    since: datetime | None = None                              # ref_at >= since
    limit: int = Field(100, ge=1, le=500); cursor: str | None = None
```
`point` etc. serialise as in §4.8; times via the project's UTC helper (`to_iso_z` of `facilities/model.py`; import it, do not copy). `UtcDatetime` keeps microseconds, so `build_record` truncates `observed_at`, `updated_at` and `source.retrieved_at` to whole seconds (output `...:50Z`). `HazardQuery.since` must be tz-aware (T36 converts naive to UTC first; a naive value raises `ValueError` in the model validator).
Licence wording lives in ONE constant in `model.py`, marked `# unverified wording` (reviewer could not confirm it from the EFFIS/GDACS legal pages; do not claim CC BY):
```python
SOURCE_LICENSES = {"EFFIS": "Copernicus EMS, attribution: EFFIS (c) European Union",
                   "GDACS": "GDACS (EC JRC, UN OCHA), attribution required",
                   "CEMS-RM": "Copernicus EMS Rapid Mapping, attribution required"}
```

### geometry.py (pure, no I/O)
```python
def geom_bbox(g: dict) -> tuple[float, float, float, float]
def geom_centroid(g: dict) -> tuple[float, float]          # Point: itself; polygons: area-weighted centroid of the largest outer ring (shoelace, lon/lat); degenerate: bbox centre
def point_in_geometry(lon: float, lat: float, g: dict) -> bool   # ray casting; holes excluded; Point -> False
def distance_km_to_geometry(lon: float, lat: float, g: dict) -> float   # 0.0 inside; Point: haversine; else min point-to-segment over all ring edges
def simplify_geometry(g: dict, *, max_vertices: int = 400, precision: int = 5, max_parts: int = 25) -> dict
def parse_wkt(text: str) -> dict | None                    # POINT, POLYGON, MULTIPOLYGON only; else None
def bbox_intersects(a, b) -> bool
```
- Distance: local equirectangular projection around the query point (x = Δlon·cos(lat0)·111.195, y = Δlat·111.195 km), planar point-to-segment distance. Error under ~2 % within 100 km; documented, good enough for 500 km radius ranking. Reuse `haversine_km` from `seclayer.facilities.store` for Point.
- `simplify_geometry`: round to `precision`, drop consecutive duplicates, iterative Douglas-Peucker per ring with tolerance 0.0005° doubled until the ring has ≤ `max_vertices` (never below 4 points, ring stays closed); holes with < 4 points dropped; MultiPolygon keeps the `max_parts` largest parts (by bbox area); empty/invalid result -> returns the input's centroid as a Point. Pure, deterministic.

### http.py
```python
class HttpError(Exception): ...
class HttpClient:
    def __init__(self, *, transport: Callable[[str, dict, float], tuple[int, bytes]] | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_attempts: int = 3,
                 backoff: Sequence[float] = (2.0, 6.0), timeout_s: float = 60.0) -> None
    def get_json(self, url: str, params: dict[str, str] | None = None, *, timeout_s: float | None = None) -> Any
```
`transport(url, params, timeout_s) -> (status, body)`; default uses `httpx.Client` GET (params encoded by httpx, so `;` becomes `%3B`, verified working), header `User-Agent: seclayer-hazards/0.1 (open data fetch)` (generic), `follow_redirects=True`, connect timeout 15 s. Retry (sleep `backoff[i]`, none after the last): transport exception, 429, 5xx, a 200 whose body is not JSON (EFFIS answers 500 HTML and OGC `ExceptionReport` XML with 200). Other 4xx raise `HttpError` at once. After the attempts: `HttpError("<url>: <status or exception>")`.

### normalise.py
```python
EUROPE_BBOX = (-25.0, 34.0, 45.0, 72.0)                  # minLon, minLat, maxLon, maxLat
ACTIVE_H, RECENT_D, MAX_AGE_D = 72, 30, 90
def compute_status(ref_at: datetime, is_current: bool, now: datetime) -> Status      # defined in model.py, re-exported
def severity_from_gdacs(level: str | None) -> Severity | None
def severity_from_area_ha(area_ha: float | None) -> Severity | None
def country_from_name(name: str | None) -> str | None     # CEMS-RM names -> ISO alpha-2 (table below)
def effis_country(code: str | None) -> str | None
def build_record(*, id, kind, name, geometry, point, country, severity, area_ha, observed_at, updated_at,
                 ref_at, is_current, source: HazardSource, now: datetime) -> HazardRecord
def parse_dt(text: str | None) -> datetime | None          # "2026-11-12T01:00:00" or "2026-10-30 00:00:00" or with fractions; naive = UTC
```
`build_record` simplifies the geometry, truncates times to whole seconds, sets bbox/point/h3 (`h3.latlng_to_cell(lat, lon, 7)`), computes status. If `geometry` is None the geometry is `{"type":"Point","coordinates":point}`.

### effis.py · gdacs.py · cems.py
```python
def fetch_effis(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime, layer: str = "modis.ba.poly.month") -> list[HazardRecord]
def parse_effis(payload: dict, *, now: datetime) -> list[HazardRecord]
def fetch_gdacs(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime, geom_cache: GeomCache, days: int = 30,
                max_pages: int = 12, max_geometries: int = 20) -> list[HazardRecord]
def parse_gdacs_list(payload: dict, *, now: datetime) -> list[tuple[dict, HazardRecord]]
def fetch_cems(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime, geom_cache: GeomCache,
               max_age_days: int = MAX_AGE_D, max_details: int = 25) -> list[HazardRecord]
class GeomCache:                       # data/hazards_raw/<key>.json, atomic write, corrupt file = miss
    def __init__(self, directory: Path | None); def get(self, key: str) -> dict | None; def put(self, key: str, geometry: dict) -> None
```
`GeomCache(None)` is a no-op (tests).

### store.py
```python
class HazardStore:
    def __init__(self, path: Path, *, now: Callable[[], datetime] = utcnow) -> None
    @classmethod
    def from_settings(cls, settings: Settings) -> "HazardStore"          # settings.data_dir / "hazards.parquet"
    def reload_if_changed(self) -> None                                  # mtime_ns + size, never raises
    def get(self, id: str) -> Hazard | None                              # with geometry, status recomputed
    def query(self, q: HazardQuery, *, include_geometry: bool = False) -> tuple[list[HazardHit], str | None]
    def nearest(self, point: tuple[float, float], radius_km: float = 50, limit: int = 10,
                kinds: Sequence[Kind] | None = None, statuses: Sequence[Status] | None = None) -> list[HazardHit]   # sorted by (distance_km, id); cheap helper, T36 may not use it
    def coverage(self) -> dict      # see "Store behaviour"
    def meta(self) -> dict
    def __len__(self) -> int; path (property)
```
`testing.py` (T36 fixtures use it):
```python
FIXED_NOW: datetime            # 2026-11-29T10:00:00Z; build stores with HazardStore(path, now=lambda: FIXED_NOW)
def make_hazard(**overrides) -> HazardRecord
def write_hazards_parquet(path: Path, records: Sequence[HazardRecord]) -> None   # = store.write_records, same writer fetch uses
```
`make_hazard` default: GDACS wildfire `gdacs-wf-1`, Polygon around Faro (37.02, -7.93), severity `medium`, `observed_at` = FIXED_NOW - 2 d, `ref_at` = FIXED_NOW - 1 h, `is_current=True` (so status is `active` at `FIXED_NOW`). `overrides` accept every `Hazard` field (incl. a nested `source` dict or `HazardSource`, and `geometry`; `point`, `bbox`, `h3` are derived from the geometry unless given) plus `ref_at` and `is_current`; the status in the returned `Hazard` is computed at `FIXED_NOW`. Because the store recomputes status from `ref_at` / `is_current`, tests get `active` (default), `recent` (`ref_at=FIXED_NOW - 5 d`) and `past` (`ref_at=FIXED_NOW - 60 d`) deterministically.

### fetch.py / runner.py
```python
@dataclass
class SourceResult: name: str; status: Literal["ok","failed","disabled"]; records: list[HazardRecord]; error: str | None; duration_s: float
@dataclass
class FetchResult: sources: dict[str, SourceResult]; total: int; counts: dict
def run_fetch(data_dir: Path, *, sources: Sequence[str] = ("effis", "gdacs", "cems"), bbox=EUROPE_BBOX,
              http: HttpClient | None = None, now: Callable[[], datetime] = utcnow, max_age_days: int = MAX_AGE_D) -> FetchResult
def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int
class HazardsRunner:
    def __init__(self, data_dir: Path, *, interval_s: float = 900.0, first_delay_s: float = 3.0,
                 fetch: Callable[[Path], FetchResult] = run_fetch, start_thread: bool = True) -> None
    def start(self) -> None; def close(self, timeout: float = 3.0) -> None; def run_once(self) -> None
def hazards_extension(settings, environ=None) -> Extension      # sets app.state.hazards_runner, lifespan hook closes it
```
CLI: `python -m seclayer.hazards fetch [--data-dir PATH] [--source effis|gdacs|cems]... [--no-cems] [--bbox minLon,minLat,maxLon,maxLat] [--log-level INFO]`; `python -m seclayer.hazards stats [--data-dir PATH]` prints meta + counts (exit 1 if no file). Exit codes of `fetch`: 0 all requested sources ok (CEMS failure alone also 0, it is optional), 2 any non-optional source failed.

## Behaviour

### 0. Store behaviour (T35a)
- Loads the Parquet into an immutable snapshot behind an `RLock` (as `FacilityStore`); `reload_if_changed()` compares `st_mtime_ns` + `st_size`. Missing/corrupt file -> empty store. Geometry is kept as a JSON string per row and parsed lazily (cached in the snapshot) only for `near` distance and `get`/`include_geometry=True`.
- Parquet columns: `id, kind, name, geometry_json, lon, lat, h3, min_lon, min_lat, max_lon, max_lat, country, severity, area_ha, observed_at, updated_at, ref_at, is_current, source_name, source_license, source_url, source_retrieved_at`; sorted by `id`, zstd.
- **Status** is recomputed on every read from `ref_at`/`is_current` with the store clock (`compute_status` logic below; implemented in `model.py`/`store.py` so T35a does not depend on `normalise.py`, and `normalise.py` imports it).
- **Filters** (AND): `kinds`, `statuses` (computed), `country` (upper-cased), `bbox` (hazard bbox intersects), `since` (`ref_at >= since`), `near` + `radius_km` (distance to the geometry <= radius; prefilter by the hazard bbox expanded by the radius in degrees, then exact distance; `distance_km` rounded to 3 dp; 0.0 inside).
- **Order.** Without `near`: status rank (active, recent, past), severity rank (high, medium, low, null), `observed_at` desc, `id`. With `near`: `(distance_km, id)`.
- **Cursor.** Keyset on that order: opaque urlsafe base64 JSON `{"k": <sort key of the last returned item>, "f": <8-hex filter fingerprint>}` (fingerprint over the canonical filter without `limit`/`cursor`; `since` and the clock are not part of it). The next page is the items strictly after the key. A malformed cursor or a fingerprint mismatch raises `ValueError("invalid_cursor")`. Because status is recomputed, an item that changes status between pages may be skipped or repeated; documented limit.
- `query(..., include_geometry=False)` returns `hazard.geometry = None`; `get(id)` always includes it.
- **`coverage()`**: empty store (no meta, or meta without rows and without any ok source) returns exactly `{"retrieved_at": None, "total": 0, "counts": {"by_kind": {}, "by_status": {}, "by_source": {}}, "sources": {}}`. Otherwise `retrieved_at` = max `last_ok_at` over the meta `sources` as an ISO `...Z` string, `None` if there is no meta or no source ever succeeded (so an all-failed first run, which writes meta only, is NOT "loaded"; T36 uses `retrieved_at is not None` as "loaded"). A fetched-but-empty snapshot (ok sources, zero rows) gives a non-null `retrieved_at`, `total: 0` and the meta `sources`. `counts` come from the Parquet rows (status counted at the store clock), `sources` is the meta `sources` dict as is.

### 1. EFFIS (verified, see facts)
1. GET `https://maps.effis.emergency.copernicus.eu/effis` with params `service=WFS, version=2.0.0, request=GetFeature, typeNames=ms:<layer>, outputFormat=application/json; subtype=geojson, bbox=<minLat>,<minLon>,<maxLat>,<maxLon>,urn:ogc:def:crs:EPSG::4326`. Axis order: with the urn CRS the bbox is lat,lon (swapping gives Turkey instead of Spain, verified); returned GeoJSON coordinates are lon,lat. Timeout 90 s. One request, no paging (month layer has ~325 features for Europe+N. Africa, 1.8 MB).
2. Layer `modis.ba.poly.month` (last 30 days, with attributes). `effis.nrt.ba.poly` is NOT used (no attributes, no dates, 254,950 features / 137 MB for Europe). There is no active-fire/hotspot layer in the WFS (32 feature types, all burnt-area); hotspots are WMS-only: out of scope.
3. Per feature: properties are strings. `id` -> `effis-ba-<id>`; kind `burnt_area`; name `"Burnt area, <COMMUNE>, <PROVINCE>"` omitting `N.A.`/empty parts, fallback `"Burnt area (<country>)"`; `FIREDATE` -> `observed_at` and `ref_at`; `LASTUPDATE` -> `updated_at` (fallback FIREDATE); `AREA_HA` -> `area_ha` float (unparsable -> None); `COUNTRY` via `effis_country` (`EL`->`GR`, `UK`->`GB`, else as is, upper); severity `severity_from_area_ha`; `is_current = True`; geometry = feature geometry (Polygon/MultiPolygon only, others skipped). Source `EFFIS`, url `https://effis.jrc.ec.europa.eu`.
4. Skip features without usable geometry or `FIREDATE`; skip duplicate ids.

### 2. GDACS (verified)
1. List: GET `https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH` with `eventlist=WF;FL, alertlevel=Green;Orange;Red, fromdate=<now-30d, YYYY-MM-DD>, todate=<now date>, pagenumber=<n>`. Without `alertlevel` only Orange/Red come back; a page holds at most 100 events (`pagesize` is ignored); keep requesting `pagenumber` 1.. until a page has < 100 features or `max_pages`. Pages overlap slightly (dupes seen): dedupe by `(eventtype, eventid)` keeping the highest `episodeid`.
2. Keep events whose list point (`geometry.coordinates`, lon/lat centroid) is inside `bbox`. Per event: id `gdacs-wf-<eventid>` / `gdacs-fl-<eventid>` (lower-case type); kind `wildfire` (WF) / `flood` (FL); name `properties.eventname` or `properties.name`; `observed_at` = `fromdate`; `ref_at` = `todate` (fallback `fromdate`); `updated_at` = `datemodified`; `is_current = iscurrent == "true"`; severity `severity_from_gdacs(alertlevel)` (the event-level `alertlevel`, not `episodealertlevel`); country = first `affectedcountries[].iso2` (upper); `area_ha` = `severitydata.severity` when `severityunit == "ha"` (WF), else None (FL severity is 0.0, ignore). Source `GDACS`, url `properties.url.report`.
3. Geometry (optional, bounded): up to `max_geometries` events per run (order: Orange/Red first, then `is_current`, then newest `datemodified`) get a footprint from `properties.url.geometry` (`.../polygons/getgeometry?eventtype=&eventid=&episodeid=`, a FeatureCollection). Pick the first feature by `properties.Class` order `Poly_Affected`, `Poly_area`, `Poly_Global` (Polygon/MultiPolygon), else keep the Point. `simplify_geometry` is applied before caching. Cache key `gdacs_<type>_<eventid>_<episodeid>_<datemodified>` (a changed `datemodified` refetches). A failing geometry call is logged and the event keeps its Point; it never fails the source.

### 3. CEMS Rapid Mapping (best effort; verified list endpoint, so it stays in)
1. List: GET `https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations-info/` with `limit=100, offset=<n>, ordering=-eventTime` (no activation code needed; the sibling `public-activations/` without `code=` answers 200 `{"code":"Activation code parameter is mandatory"}`). Page (`offset` += 100, max 3 pages) until `eventTime` is older than `max_age_days`.
2. Keep activations whose `centroid` (WKT `POINT (lon lat)`) is inside `bbox` and `eventTime` within `max_age_days`. id `cems-<code>` (e.g. `cems-EMSR935`); kind `wildfire` (category `Wildfire`), `flood` (`Flood`), else `other` (Storm, Mass movement, Earthquake, Volcanic activity, Other); name `name`; `observed_at` = `eventTime`, `ref_at` = `eventTime`, `updated_at` = `lastUpdate`; `is_current = not closed`; country via `country_from_name(countries[0])`; severity None; area_ha None. Source `CEMS-RM`, url `https://rapidmapping.emergency.copernicus.eu/<code>` (portal URL form unverified).
3. Geometry: for up to `max_details` kept activations GET `.../public-activations/?code=<code>`; `results[0].extent` is a WKT POLYGON (bounding polygon of the AOIs, verified for EMSR935); `parse_wkt` it. It is the area of interest, NOT the damage footprint: the hazard `name` is unchanged but T37 must label it "mapped area". Cache key `cems_<code>_<lastUpdate>`. Failure -> Point only.

### 4. Normaliser rules
- **Severity.** GDACS: Green -> `low`, Orange -> `medium`, Red -> `high`, else None. EFFIS by `area_ha`: `< 100` low, `100..999` medium, `>= 1000` high, None -> None. CEMS: None.
- **Status** (`compute_status`; `age = max(0, now - ref_at)`): `active` if `is_current` and `age <= 72 h`; else `recent` if `age <= 30 d`; else `past`. `ref_at` is the source's latest activity time: GDACS `todate`, EFFIS `FIREDATE`, CEMS `eventTime`; a future `ref_at` counts as age 0. Status is recomputed by the store on every read with its clock (the stored value is only informative), so it stays right between fetches.
- `compute_status` lives in `model.py` (T35a); `normalise.py` re-exports it.
- **Retention.** A record with `ref_at` older than `max_age_days` (90) at merge time is dropped.
- **Country table** (`country_from_name`, accent/case-insensitive exact names): the 27 EU states, plus Norway, Iceland, Switzerland, United Kingdom, Albania, Bosnia and Herzegovina, Montenegro, North Macedonia, Serbia, Kosovo (`XK`), Ukraine, Moldova, Turkey, Belarus; other names -> None (a log line at DEBUG). EFFIS already uses codes; unknown ones are kept as given.

### 5. Orchestration (`run_fetch`)
1. Per requested source run its fetcher inside `try/except Exception`; record `SourceResult(status ok|failed, error=str(e)[:300], duration_s)`. Sources run sequentially (EFFIS, GDACS, CEMS). A failing source never blocks the others. `HttpClient` default is one shared instance.
2. Load existing records from the Parquet (`read_records(path)`, `[]` if missing/corrupt). For each **ok** source: remove all rows with that `source.name`, add the new ones (an ok but empty result replaces with nothing: the empty Europe case). For each **failed** or disabled source: keep its old rows untouched (stale data beats none; status stays honest through meta).
3. Drop records past retention, de-duplicate on `id` (newest `updated_at` wins), sort by `id`, write Parquet atomically (unique tmp name in the same dir with pid + uuid, zstd, fsync, `os.replace`, tmp removed on error; same helper pattern as `facilities/store.write_frame`, imported, not copied). The file is written even when empty (schema only), except when every source failed and no file exists yet (nothing to write; meta still written).
4. Write `hazards_meta.json` atomically after the Parquet:
```json
{"schema": 1, "fetched_at": "2026-11-29T09:50:00Z", "bbox": [-25, 34, 45, 72], "max_age_days": 90, "total": 341,
 "sources": {"effis": {"status": "ok", "fetched_at": "…Z", "last_ok_at": "…Z", "count": 325, "error": null, "duration_s": 2.4},
             "gdacs": {"status": "failed", "fetched_at": "…Z", "last_ok_at": "<kept from previous meta or null>", "count": 14, "error": "https://…: 503", "duration_s": 21.0},
             "cems":  {"status": "ok", "…": "…"}},
 "counts": {"by_kind": {"burnt_area": 325, "flood": 14, "other": 2}, "by_status": {"recent": 340, "active": 1}},
 "attribution": ["EFFIS © European Union (Copernicus EMS)", "GDACS (EC JRC / UN OCHA)", "Copernicus EMS Rapid Mapping"]}
```
`count` of a failed source = rows kept from before; `last_ok_at` carries over from the previous meta when the run failed.
5. `main`: set up logging, call `run_fetch`, print one line per source (`effis ok 325 2.4s`), exit code as above.

### 6. Thread and status
- `HazardsRunner`: daemon thread `seclayer-hazards`; waits `first_delay_s` (so startup is not blocked), then loops `run_once()` every `interval_s` (env `SECLAYER_HAZARDS_INTERVAL_S` overrides, for demos) using `stop.wait(interval)`; exceptions are logged and never end the loop; `close()` sets the stop event and joins with the timeout (a running HTTP call is not interrupted; daemon thread). `hazards_extension` sets `app.state.hazards_runner` and appends a lifespan hook that closes it (pattern of `ring_fetch_extension`). With `--no-hazards` the extension is not installed and `app.state.hazards_runner` is absent.
- `_hazards_feed(data_dir, state, now) -> FeedOut | None`: reads `hazards_meta.json` (never raises). `name="hazards"`, `domain="hazard"`. `last_ok_at` = max `last_ok_at` over sources. `last_error` = `"; ".join(f"{n}: {err}" ...)` for sources whose latest status is `failed` (None if none). Runner installed and no meta yet -> `last_ok_at=None, last_error="no status yet"`. Meta older than 45 min (`fetched_at`) and no runner installed or the runner thread dead -> `last_error="hazards fetch not running"`. No meta and no runner -> `None` (no row). Appended after the aisstream row.

## Data examples
EFFIS feature (recorded 29 Nov, trimmed geometry) -> record:
```json
{"type":"Feature","properties":{"id":"871176","FIREDATE":"2026-11-03 01:21:00","LASTUPDATE":"2026-11-03 08:36:50.949183","COUNTRY":"PT","PROVINCE":"Beiras e Serra da Estrela","COMMUNE":"Maceira","AREA_HA":"1327","CLASS":"30DAYS"},"geometry":{"type":"Polygon","coordinates":[[[…]]]}}
```
-> `Hazard{id:"effis-ba-871176", kind:"burnt_area", status:"recent" (ref 26 d old), name:"Burnt area, Maceira, Beiras e Serra da Estrela", country:"PT", severity:"high", area_ha:1327.0, observed_at:"2026-11-03T01:21:00Z", updated_at:"2026-11-03T08:36:50Z", source:{name:"EFFIS", license:…, url:"https://effis.jrc.ec.europa.eu"}}`.

GDACS list item (recorded) -> record:
```json
{"geometry":{"type":"Point","coordinates":[13.9151,45.1934]},"properties":{"eventtype":"FL","eventid":1104285,"episodeid":4,"name":"Flood in Croatia","alertlevel":"Green","iscurrent":"true","fromdate":"2026-11-12T01:00:00","todate":"2026-11-27T01:00:00","datemodified":"…","iso3":"HRV","affectedcountries":[{"iso2":"HR","iso3":"HRV","countryname":"Croatia"}],"url":{"geometry":"https://www.gdacs.org/gdacsapi/api/polygons/getgeometry?eventtype=FL&eventid=1104285&episodeid=4","report":"https://www.gdacs.org/report.aspx?eventid=1104285&episodeid=4&eventtype=FL"}}}
```
-> `gdacs-fl-1104285`, kind `flood`, status `active` at 29 Nov 09:50 (age 56 h, current), severity `low`, country `HR`, geometry = simplified `Poly_Affected` (141 KB raw, 3 features in the geometry reply: `Point_Centroid`, `Poly_Affected`, `Poly_Global`).

## Verified facts (29 Nov 2026, real requests)
- **EFFIS WFS** `https://maps.effis.emergency.copernicus.eu/effis`: GetCapabilities 200; WFS 1.0.0/1.1.0/2.0.0; formats include `application/json; subtype=geojson`; 32 feature types, default CRS `urn:ogc:def:crs:EPSG::4326`: `modis.ba.poly|point[.today|.week|.month|.season|.<year 2016-2025>]`, `effis.nrt.ba.poly|point`. No hotspot / active-fire layer.
- `effis.nrt.ba.poly`: DescribeFeatureType has only `msGeometry`; GeoJSON `properties` is `{}`; Europe bbox returns 254,950 polygons, 137 MB, 29 s. Unusable.
- `modis.ba.poly.{today,week,month,season}` have attributes `id, FIREDATE, LASTUPDATE, COUNTRY, PROVINCE, COMMUNE, AREA_HA, BROADLEA, CONIFER, MIXED, SCLEROPH, TRANSIT, OTHERNATLC, AGRIAREAS, ARTIFSURF, OTHERLC, PERCNA2K, CLASS` (all strings). Europe bbox `34,-25,72,45,urn:ogc:def:crs:EPSG::4326`: `today` 0 features (`{"type":"FeatureCollection","numberMatched":0,"name":"modis.ba.poly.today","features":[]}`), `week` 16, `month` 325 (0.75 s, 1.86 MB; FIREDATE 2026-10-30..2026-11-27; countries DZ 112, PT 69, FR 46, ES 37, EL 24, IT 15, TN 7, UA 5, AL 2, UK 2, TR 1, ME 1; 324 Polygon + 1 MultiPolygon; AREA_HA min 0, median 4, max 1327; 9 features >= 100 ha; `CLASS` 30DAYS / 7DAYS / FireSeason, not used). `season` (current year) is capped by `count` and 8 MB per 2000 features: not used. GeoJSON root has `numberMatched` and no per-feature `id` (use `properties.id`). `startIndex` paging works but is not needed.
- Errors: unknown layer -> 200 XML `ows:ExceptionReport`; `resultType=hits` -> 500 HTML.
- **GDACS** `.../geteventlist/SEARCH?eventlist=WF;FL`: default (no alertlevel) returned 32 events, Orange/Red only, `iscurrent` all `false`. With `alertlevel=Green;Orange;Red&fromdate&todate` pages of exactly 100; `pagenumber` works, `pagesize` ignored; `country=<name>` works (`country=Portugal`), `country=PRT` returns non-JSON. Last 30 days: WF 373 unique events (4 pages, none in Europe 15-29 Nov), FL 50 (14 in the Europe bbox, mostly Green; Croatia, Slovenia, Italy, France `iscurrent=true`). Properties: `eventtype, eventid, episodeid, eventname, glide, name, description, htmldescription, url{geometry,report,details}, alertlevel, alertscore, episodealertlevel, istemporary, iscurrent ("true"/"false" strings), country, fromdate, todate, datemodified (naive UTC ISO), iso3, source (GWIS | GLOFAS), polygonlabel, Class, affectedcountries[{iso2,iso3,countryname}], severitydata{severity,severitytext,severityunit}`. List geometry is always a Point (`Point_Centroid`). WF severity is hectares (`severityunit "ha"`, e.g. 18310), FL severity 0.0. Dates are naive; treated as UTC.
- GDACS geometry `.../polygons/getgeometry?eventtype=FL&eventid=1104285&episodeid=4`: 200, 325 KB, FeatureCollection of `Point_Centroid`, `Poly_Affected` (Polygon, 141 KB), `Poly_Global` (MultiPolygon, 216 KB). WF (`eventid=1030410&episodeid=23`): 8.9 KB, `Point_Centroid` + `Poly_area` (Polygon). `geteventdata` returns the single event Feature (6 KB), no polygon. Large polygons justify `simplify_geometry`.
- **CEMS-RM** `.../backend/dashboard-api/public-activations-info/?limit=100&ordering=-eventTime`: 200 without any key; `{count: 270, next, results:[{code, countries[names], eventTime, name, centroid (WKT POINT lon lat), activationTime, category, lastUpdate, closed, gdacsId, n_aois, n_products}]}`; categories Wildfire 56, Flood 27, Storm 8, Earthquake 5, Other 2, Mass movement 1, Volcanic activity 1 (of the latest 100, back to 2025-08). Detail `.../public-activations/?code=EMSR935` -> `results[0]` has `extent` (WKT POLYGON), `aois[].extent`, `continent`, `category`, `closed`, `stats`.
- **Unverified:** licence wording (use the neutral `SOURCE_LICENSES` constants in `model.py`, marked `# unverified wording`; attribution strings also in meta; do not claim CC BY); CEMS portal URL `/<code>`; whether GDACS `todate` of a current event is updated daily (observed 1-2 days behind).

## Errors and edge cases
- **Failing source**: a transport error, repeated 5xx, HTML/XML 200 body (EFFIS `ExceptionReport`) -> source `failed` after the retry policy, previous rows kept, others unaffected, meta records the error, exit code 2 (CEMS alone: 0). GDACS page 1 ok but page 3 fails -> the whole GDACS fetch is `failed` (no partial replace).
- **Empty Europe result**: EFFIS `features: []`, GDACS pages with no in-bbox events: source `ok`, count 0, rows of that source are removed, the file is written with zero rows, `HazardStore` is empty, `coverage()` total 0. Expected in winter; T36/T37 must handle `items: []`.
- Missing/corrupt Parquet -> empty store (warning once per mtime); missing columns read as null. Corrupt meta -> `{}`.
- EFFIS feature with null/odd geometry or unparsable `FIREDATE` is skipped (counted in a DEBUG log). `AREA_HA` `"0"` -> `0.0`, severity `low`.
- GDACS list item without `affectedcountries` -> country None. Events outside `bbox` ignored. GDACS episode update changes `episodeid`/`datemodified`: the id stays `gdacs-<type>-<eventid>` and the newest record wins.
- Antimeridian and polar geometry are not handled (Europe bbox only). Polygon with a hole containing the query point -> distance to the hole edge, not 0.
- `near` + `bbox` both allowed (both applied). `radius_km` > 500 is a `ValueError` at model validation (T36 maps it to 422).
- A concurrent `run_fetch` from the CLI and the runner is not locked (same limit as T28b); atomic replace keeps both files valid.

## Tests
All offline (`tests/hazards/conftest.py` blocks sockets and `httpx.Client.send`). No fixtures are needed for T35a; stores are built with `testing.make_hazard` and `FIXED_NOW`.

### T35a
- `test_geometry.py`: `test_point_in_polygon_inside_outside_hole`, `test_distance_zero_inside`, `test_distance_to_segment_known_value` (square at lat 40, point 0.1 deg west of an edge = about 8.5 km within 2 %), `test_distance_point_haversine`, `test_centroid_polygon_and_point`, `test_parse_wkt_point_polygon_multipolygon_and_garbage`, `test_simplify_caps_vertices_keeps_closed_ring`, `test_simplify_multipolygon_keeps_largest_parts`, `test_simplify_degenerate_returns_point`.
- `test_store.py`: `test_missing_file_is_empty`, `test_corrupt_file_is_empty_and_never_raises`, `test_reload_if_changed_picks_up_new_file`, `test_get_includes_geometry_query_omits_by_default` (`hazard.geometry is None` unless `include_geometry=True`), `test_status_recomputed_with_injected_clock` (active / recent / past from `FIXED_NOW`), `test_filter_kind_status_country_bbox_since`, `test_since_requires_tz_aware`, `test_near_distance_zero_inside_polygon`, `test_near_sorted_by_distance_and_radius_cut` (Point + polygon, boundary), `test_default_order_status_severity_observed` (and `(distance_km, id)` with `near`), `test_cursor_keyset_paging_no_dupes`, `test_cursor_malformed_or_fingerprint_mismatch_is_value_error`, `test_nearest_limit_and_filters`, `test_coverage_counts`, `test_coverage_empty_store_exact_shape`, `test_coverage_all_failed_first_run_retrieved_at_none` (meta only, no Parquet), `test_coverage_ok_but_empty_snapshot_retrieved_at_set` (ok sources, zero rows: non-null `retrieved_at`, total 0), `test_make_hazard_defaults_and_overrides` (nested `source`, `ref_at`, `is_current`), `test_write_records_atomic_no_tmp_left`, `test_round_trip_records_microseconds_truncated_by_build_not_store`.
- Existing suites stay green (`uv run pytest -q`).

### T35b
Fetchers get a fake `transport`. Fixtures (record with curl on 29 Nov, trim to <= 30 KB each, geometry keeps <= 40 vertices): `effis_month.json` (~8 features: PT 1327 ha, FR MultiPolygon, EL, UK, AREA_HA "0", one without FIREDATE), `effis_empty.json`, `effis_exception.xml`, `gdacs_list_p1.json` (>= 100 features via a generator in the test for paging; real items: FL Croatia Green, FL Slovenia, WF Serbia Orange, WF Spain Red, WF Australia outside bbox, one duplicate across pages), `gdacs_geom_fl.json` (3 classes, polygons shrunk), `gdacs_geom_wf.json`, `cems_list.json` (EMSR937, EMSR936 Ecuador, EMSR935, EMSR932 Wildfire Spain, EMSR931), `cems_detail_EMSR935.json`.
- `test_http.py`: `test_retries_on_503_then_ok`, `test_non_json_200_is_retried_then_http_error`, `test_4xx_raises_immediately`, `test_no_sleep_after_last_attempt`.
- `test_normalise.py`: `test_status_active_recent_past_boundaries` (72 h, 30 d, future ref_at), `test_status_not_current_is_recent`, `test_severity_gdacs_mapping`, `test_severity_effis_thresholds` (99.9 low, 100 medium, 999 medium, 1000 high, None), `test_effis_country_el_uk`, `test_country_from_name_table`, `test_parse_dt_formats`, `test_build_record_h3_bbox_point_and_point_geometry_fallback`, `test_build_record_truncates_times_to_seconds` (`08:36:50.949183` -> `08:36:50Z`), `test_licence_constants_used`.
- `test_effis.py`: `test_parse_month_fixture_fields` (the Data example), `test_skips_missing_firedate_and_bad_geometry`, `test_request_params_bbox_lat_lon_order` (transport sees `bbox=34,-25,72,45,urn:…` and the geojson `outputFormat`), `test_empty_feature_collection`, `test_exception_report_body_is_failure`.
- `test_gdacs.py`: `test_parse_list_fields_and_ids`, `test_pages_until_short_page_and_dedupes`, `test_bbox_filter_drops_australia`, `test_alertlevel_param_includes_green`, `test_geometry_priority_affected_then_area_then_global`, `test_geometry_failure_keeps_point`, `test_geometry_cache_hit_skips_request_and_changed_datemodified_refetches`, `test_max_geometries_cap_orders_orange_red_first`.
- `test_cems.py`: `test_list_filters_bbox_and_age`, `test_kind_mapping_and_country_names`, `test_detail_extent_becomes_polygon`, `test_detail_failure_keeps_point`, `test_closed_flag_sets_is_current_false`, `test_list_endpoint_without_code_param`.
- `test_fetch.py`: `test_run_fetch_writes_parquet_and_meta` (fake http, all three sources), `test_failed_source_keeps_previous_rows_and_meta_error`, `test_ok_empty_source_replaces_rows_and_writes_empty_file`, `test_all_failed_no_file_writes_only_meta`, `test_retention_drops_old_records`, `test_dedupe_by_id_newest_updated_wins`, `test_cli_exit_codes` (2 when EFFIS fails, 0 when only CEMS fails), `test_last_ok_at_carried_over`, `test_atomic_write_leaves_no_tmp_files`.
- `test_runner.py`: `test_run_once_calls_fetch_and_swallows_exceptions`, `test_thread_runs_periodically_and_close_stops` (tiny interval, fake fetch), `test_extension_sets_state_and_closes_on_shutdown`, `test_no_hazards_flag_installs_nothing` (parser accepts `--no-hazards`; `build_parser` only, no uvicorn start).
- `tests/api/test_status_hazards.py`: `test_feed_row_ok_with_meta`, `test_feed_row_reports_failed_sources`, `test_feed_row_absent_without_meta_and_runner`, `test_feed_no_status_yet_with_runner`, `test_feed_stale_without_runner`, `test_existing_feeds_unchanged_and_order`.
- Existing suites stay green (`uv run pytest -q`), incl. `tests/test_live_maritime.py`; the `FeedOut` change must not alter other status tests.

## Limits
- EFFIS month layer includes North Africa (DZ 112 of 325, TN 7) because the bbox reaches 34 N; rows are kept with their `country`. All queries are geographic, so they appear only on a map zoomed there.
- Burnt areas show what has burned, not what is burning; GDACS footprints are approximate; CEMS `extent` is the mapped area, not damage; winter Europe may be near-empty.

## Out of scope
REST/MCP/A2A/context/explain (T36); board layer, event detail, LifeGuard chip (T37); EFFIS hotspots (WMS only), `effis.nrt.ba.*`, the `season` and per-year layers; merging GDACS and CEMS records of the same event (`gdacsId` link ignored); forecast flood models (GloFAS) beyond GDACS; storm, earthquake, volcano from GDACS (only `WF`, `FL`); notifications or `hazard` events in the event store; a cross-process lock; alerting on hazards.

## Resolved decisions (orchestrator)
1. `/v1/status` feed `domain` gains `"hazard"` (Contract §4.8 updated).
2. `since` is defined on the latest activity time (`ref_at`), so a still-active multi-week flood matches `since=24h`.
3. North African EFFIS rows are kept (see Limits).

## Review
Reviewer verdict (29 Nov): **CHANGES** (small spec edits; design is sound). Checked against §4.8 and the orchestrator notes: domain `hazard`, `since` on latest activity time and `modis.ba.poly.month` are all consistent. Spot-check by curl on 29 Nov: EFFIS WFS `ms:modis.ba.poly.month` GetFeature returns GeoJSON with the documented attributes (`id, FIREDATE, LASTUPDATE, COUNTRY, ...`); GDACS `geteventlist/SEARCH?eventlist=FL&alertlevel=Green;Orange;Red&fromdate&todate&pagenumber=1` returns features (20 in the last 9 days, `todate` populated). Both facts hold.
1. **Default order is undefined.** Only the test name `test_default_order_status_severity_observed` says it. T36 assumes something else. Fix: in Interfaces/Behaviour define it: without `near`, order by status rank (active, recent, past), severity rank (high, medium, low, null), `observed_at` desc, `id`; with `near`, by `(distance_km, id)`. State that the cursor is a keyset on that order plus a filter fingerprint (as the facilities store), and that a malformed or stale cursor raises `ValueError`.
2. **`coverage()["retrieved_at"]` is not defined**, and T36 uses it to decide "loaded" (explain section, "none within 50 km"). Fix: define it as the max `last_ok_at` over meta sources, ISO `...Z` string, `None` when there is no meta or no source ever succeeded (so an all-failed first run, which writes meta only, is NOT "loaded"). A fetched-but-empty snapshot (ok sources, zero rows) must give a non-null value. Empty store returns `{"retrieved_at": None, "total": 0, "counts": {"by_kind": {}, "by_status": {}, "by_source": {}}, "sources": {}}`. Add a test for the all-failed case and for the ok-but-empty case.
3. **`testing.py` is under-specified for T36.** `make_hazard` returns a `HazardRecord`; say that `overrides` accept `Hazard` fields (incl. nested `source`) plus `ref_at` and `is_current`, and export a `FIXED_NOW` constant so that `HazardStore(path, now=lambda: FIXED_NOW)` yields the intended statuses (the store recomputes status from `ref_at`/`is_current`). T36's fixtures need `active`, `recent` and `past` rows deterministically.
4. **Serialisation.** The example shows `updated_at` `...08:36:50Z` from `08:36:50.949183`, but `UtcDatetime` / `to_iso_z` keep microseconds. Fix: `build_record` truncates `observed_at`/`updated_at`/`retrieved_at` to whole seconds (T36 prints and asserts `...:00Z`). Also say `HazardQuery.since` must be tz-aware (T36 converts naive to UTC before building the query) and that `query(..., include_geometry=False)` returns `hazard.geometry = None`.
5. **`query_all` is unused** (T36 pages with `query`; a 500-item GeoJSON with 400-vertex polygons is already large). Drop `query_all` and its test. Keep `nearest` (cheap) or drop it too; T36 does not call it.
6. **Size: split.** 13 modules + 9 test files + two edits to shared files is more than 2 h. Proposed split with disjoint files:
   - **T35a (model, geometry, store, testing):** `hazards/__init__.py`, `model.py`, `geometry.py`, `store.py` (incl. the atomic parquet writer and `read_records`), `testing.py`, `tests/hazards/{__init__,conftest,test_geometry,test_store}.py`. This is all T36 needs, so T36 can start as soon as T35a lands.
   - **T35b (fetch side):** `http.py`, `normalise.py`, `effis.py`, `gdacs.py`, `cems.py`, `fetch.py`, `runner.py`, `__main__.py`, fixtures, `tests/hazards/test_{http,normalise,effis,gdacs,cems,fetch,runner}.py`, `tests/api/test_status_hazards.py`, plus the edits to `live_runner.py` and `api/status.py`. `normalise.build_record` needs `model` + `geometry` (T35a), so T35b depends on T35a. Both can be written by one agent in sequence if parallelism is not needed.
7. **File ownership OK.** `FeedOut` lives in `src/seclayer/api/status.py` (not `schemas.py`), owned only by T35(b); T36 lists `status.py` under do-not-touch and T37b touches `src/alertsapp/*` only. `EventFilter.domain` (`filters.py`, `models.py`) is a different enum and stays untouched. Add to T35: T37b/board must ignore a feed with domain `hazard` when picking the air/maritime feeds (already true by `board-helpers.js`, just say it).
8. **Existing tests.** The new feed row is `None` without meta/runner, so current status tests stay green. Add a line: implementer greps `tests/` for exact `domain` or feed-list equality (status, devconsole, alerts proxy) before editing, and runs `tests/test_live_maritime.py` (parser defaults) after adding `--no-hazards`.
9. **Licence strings are unverified.** I could not confirm wording from the EFFIS legal notice or GDACS disclaimer pages (no machine-readable licence text returned). Keep the three constants in one place in `model.py`/`normalise.py` with a `# unverified wording` comment, and keep the attribution strings in meta. Suggested neutral wording: EFFIS "Copernicus EMS, attribution: EFFIS (c) European Union", GDACS "GDACS (EC JRC, UN OCHA), attribution required", CEMS-RM "Copernicus EMS Rapid Mapping, attribution required". Do not claim CC BY.
10. **Open point 3 (North Africa in the EFFIS month layer, DZ 112 of 325):** keep them with their `country`; all queries are geographic, so they only appear on a map zoomed there. No change needed; mention it in Limits.

## Revision 1 (writer, 29 Nov)
Applied all 10 review items: (1) default order and keyset cursor defined in "Store behaviour"; (2) `coverage()` and `retrieved_at` defined, with all-failed and ok-but-empty tests; (3) `testing.py` gets `FIXED_NOW` and `make_hazard` override rules; (4) `build_record` truncates times to seconds, `since` must be tz-aware, `include_geometry=False` gives `geometry=None`; (5) `query_all` dropped (`nearest` kept); (6) split into T35a (store side) and T35b (fetch side) with own Files and Tests; (7) file ownership and board-ignores-`hazard` noted; (8) grep/parser-default check added; (9) licences in one `SOURCE_LICENSES` constant, `# unverified wording`; (10) North Africa in Limits. Orchestrator decisions folded in (domain `hazard`, `since`=`ref_at`). Interfaces unchanged except the removal of `query_all` and the additions listed.

## Review round 2 (orchestrator)
APPROVE. Revision 1 resolves items 1–10; interfaces fixed as listed under Store behaviour.

## Deviations
T35a (29 Nov, implementer):
- `read_records(path, now=None)` has an optional `now` (default real clock) because the Parquet has no status column; status in returned hazards is computed at `now`. Never raises (missing/corrupt -> `[]`).
- `compute_status`, `ACTIVE_H`, `RECENT_D`, `MAX_AGE_D`, `KINDS`, `STATUSES` live in `model.py`; `to_iso_z` is imported there from `facilities.model`.
- `HazardQuery` also rejects an inverted bbox (minLon > maxLon or minLat > maxLat) with `ValueError`.
- `nearest()` returns hits without geometry; it raises `ValueError` for `radius_km` outside (0, 500]. `query()` and `nearest()` do not call `reload_if_changed()` themselves (as `FacilityStore`); T36 calls it.
- `near` prefilter pads the radius by 2 % + 1 m so projection error cannot drop a boundary hit; the exact distance check uses the rounded (3 dp) distance.
- `simplify_geometry`: rings already within `max_vertices` are only rounded and de-duplicated (Douglas-Peucker runs only when a ring is over the cap); `max_vertices` is per ring and clamped to >= 4.
- `testing.py` adds `square_polygon(lon, lat, half_deg=0.05)` and `FARO`; `make_hazard(geometry=None)` derives `point` from `point` or Faro.
- Rows in the Parquet with null required columns, an unknown kind or an unknown source name are skipped on load.

T35b (29 Nov, implementer):
- `GeomCache` lives in `gdacs.py` (`cems.py` imports it); the shared helper `tests/hazards/fakes.py` (fake transport + fixture loaders) was added, not in the file list.
- `parse_gdacs_list` gained an optional `bbox=None` keyword (the fetcher filters by the list point). The geometry cap `max_geometries` counts network requests only; cache hits are free and always applied.
- `build_record(point=None)` means the centroid of the geometry (EFFIS); GDACS and CEMS pass the list point so it stays the source centroid when a footprint or extent is attached.
- `run_fetch` reports disabled (not requested) sources as `SourceResult(status="disabled")` and carries their previous meta entry over; they are not in the meta of a fresh data dir. When every requested source failed but a Parquet exists, it is rewritten (retention still applies). `main` passes a module-level `_now` (patchable) to `run_fetch`, so CLI tests pin the clock. `python -m seclayer.hazards stats` prints `{meta, coverage}` as JSON. The CLI silences the `httpx` INFO logger.
- `HazardsRunner.alive` (property) is what `_hazards_feed` uses for "thread dead"; the extension starts the thread in the lifespan hook (not at app creation) and reads `SECLAYER_HAZARDS_INTERVAL_S` (min 1 s).
- Fixtures: `gdacs_list_p1.json` has 5 real items (FL Croatia, Slovenia, Italy, Ireland; WF Australia). WF Serbia (Orange) and WF Spain (Red) are SYNTHETIC, derived from the real Australia item, because GDACS had no WF in Europe on 29 Nov. The EFFIS feature without FIREDATE is a real feature with FIREDATE nulled. Geometries are decimated to <= 36 vertices; each fixture < 10 KB.
- Real run 29 Nov (`python -m seclayer.hazards fetch`, 33 s, GDACS 31 s because of ~12 list pages): 346 records = EFFIS 325, GDACS 14 (all flood), CEMS-RM 7; status recent 329 / past 13 / active 4.
