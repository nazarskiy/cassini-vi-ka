# T36 Hazards exposure (REST, event context, MCP, explain_event, A2A)
Status: draft
Brief: Serve the hazards dataset (EFFIS / GDACS fire and flood zones from T35) through REST, the event context, one MCP tool, the explain_event text and an A2A skill, exactly as CLAUDE.md §4.8 says; the event schema does not change and nothing is fetched on a request path.

## Goal
T35 builds `data/hazards.parquet` and `HazardStore`. T36 only reads that store:
- REST `GET /v1/hazards`, `/v1/hazards/{id}`, `/v1/hazards/geojson`;
- `GET /v1/events/{id}/context` gains `hazards` (within 50 km of the event point);
- MCP read-only `find_hazards`; `get_event_context` returns the same dict as REST, so it gains `hazards` too;
- a "Nearby hazards" section in the `explain_event` text (shared by MCP and A2A);
- A2A skill `find_hazards` with new text phrases.

A missing or empty hazards file gives empty results and a normal 200, never a 500. T36 mirrors T29 (`specs/T29-facilities-api.md`, implemented) and reuses its helpers.

## Depends on T35 (assumed interface, to be reconciled with `specs/T35-hazards-data.md`)
```python
# src/seclayer/hazards/model.py
class Hazard(BaseModel):   # exactly the §4.8 record
    id: str; kind: str; status: str; name: str | None
    geometry: dict | None            # GeoJSON dict
    point: tuple[float, float]; h3: str; bbox: tuple[float, float, float, float]
    country: str | None; severity: str | None; area_ha: float | None
    observed_at: datetime; updated_at: datetime
    source: HazardSource             # name, license, url, retrieved_at
class HazardHit(BaseModel):  hazard: Hazard; distance_km: float | None = None   # rounded to 3 decimals
class HazardQuery(BaseModel):
    kinds: list[str] | None = None; statuses: list[str] | None = None; country: str | None = None
    bbox: tuple[float, float, float, float] | None = None      # minLon,minLat,maxLon,maxLat
    near: tuple[float, float] | None = None                    # lon, lat
    radius_km: float = Field(50, gt=0, le=500)
    since: datetime | None = None                              # observed_at >= since
    limit: int = Field(100, ge=1, le=500); cursor: str | None = None
# src/seclayer/hazards/store.py
class HazardStore:
    @classmethod from_settings(cls, settings) -> HazardStore      # settings.data_dir / "hazards.parquet"
    def reload_if_changed(self) -> None                            # stat only; missing/corrupt file = empty store, never raises
    def get(self, id: str) -> Hazard | None
    def query(self, q: HazardQuery) -> tuple[list[HazardHit], str | None]
        # with near: distance to the geometry (0.0 if inside), only hits <= radius_km, sorted by (distance, id);
        # without near: newest observed_at first; malformed or stale cursor raises ValueError; bbox min>=max raises ValueError
    def coverage(self) -> dict      # {"retrieved_at": str | None, "total": int, "counts": {kind: n}}; empty store: None, 0, {}
# src/seclayer/hazards/testing.py (mirrors facilities/testing.py)
def make_hazard(**overrides) -> Hazard;  def write_hazards_parquet(path, hazards) -> None
```
Kinds `wildfire | burnt_area | flood | other`; statuses `active | recent | past`. T36 hard-codes these two tuples in `shared_views.py` and does not import them from T35. If T35 differs (names, `since` field, coverage keys), the implementer adapts only the thin glue in `params.build_hazard_query` and `shared_views`.

## Files
- create: `src/seclayer/api/routes_hazards.py`
- modify: `src/seclayer/api/app.py`, `src/seclayer/api/shared_views.py`, `src/seclayer/api/mcp_server.py`, `src/seclayer/api/schemas.py`, `src/seclayer/api/params.py`, `src/seclayer/api/routes_facilities.py` (only the `/events/{id}/context` route: pass the hazard store)
- modify: `src/seclayer/a2a_agent/parser.py`, `src/seclayer/a2a_agent/executor.py`, `src/seclayer/a2a_agent/card.py`
- create (tests): `tests/api/hazards_fixture.py`, `tests/api/test_api_hazards.py`, `tests/api/test_api_hazards_mcp.py`, `tests/a2a/test_a2a_hazards.py`, `tests/a2a/test_a2a_parser_hazards.py`
- modify (tests, minimal): `tests/api/test_api_mcp.py` (tool-name set in `test_mcp_protocol_and_tools` gains `find_hazards`), `tests/api/test_api_facilities_mcp.py` (only if its tool-set assertion is an equality: add `find_hazards`), `tests/a2a/conftest.py` (`_build(settings, facility_store=None, hazard_store=None, **mount_kw)`, forwarded to `create_app`; default behaviour unchanged). `tests/api/conftest.py::build_app` forwards `**kw`, so it is not edited.
- do NOT touch: `src/seclayer/hazards/**` (T35), `src/seclayer/facilities/**`, `routes.py`, `routes_sites.py`, `status.py`, the alerts app, the dev console, `pyproject.toml`, `landing/`.

## Interfaces

### Wiring (app.py)
```python
def create_app(settings=None, *, baselines=None, extensions=(), site_registry=None,
               facility_store=None, hazard_store: HazardStore | None = None) -> FastAPI:
    app.state.hazard_store = hazard_store if hazard_store is not None else HazardStore.from_settings(settings)
```
`import seclayer.api.routes_hazards  # noqa: F401` goes in the existing import block, BEFORE `app.include_router(protected)`. Tests inject a store through `create_app(..., hazard_store=store)`. Every fixture uses `Settings(data_dir=tmp_path)`, so a real `data/hazards.parquet` is never read.

### shared_views.py additions
```python
HAZARD_KINDS = ("wildfire", "burnt_area", "flood", "other")
HAZARD_STATUSES = ("active", "recent", "past")
HAZARD_CONTEXT_RADIUS_KM = 50.0; HAZARD_CONTEXT_LIMIT = 10; HAZARD_EXPLAIN_LINES = 5
HAZARD_DEFAULT_RADIUS_KM = 50.0; HAZARD_MAX_RADIUS_KM = 500.0

def get_hazard_store(state) -> HazardStore         # state.hazard_store after reload_if_changed()
def hazard_row(hit: HazardHit, geometry: bool = False) -> dict
    # hazard.model_dump(mode="json") + "distance_km"; "geometry" is set to None unless geometry=True (key always present)
def compact_hazard_row(hit: HazardHit) -> dict
    # id, kind, status, name, severity, area_ha, country, distance_km, observed_at (ISO string), source (source.name string); nulls kept
def hazards_loaded(store: HazardStore) -> bool
    # cov = store.coverage(); cov["retrieved_at"] is not None or cov["total"] > 0. A fetched-but-empty snapshot counts as loaded.
def event_hazards(store: HazardStore, event: Event) -> list[dict]
    # hits, _ = store.query(HazardQuery(near=event_point(event), radius_km=50, limit=100))
    # rows = [hazard_row(h) for h in hits]  (no geometry)
    # stable sort by (status rank active<recent<past, distance_km), then rows[:HAZARD_CONTEXT_LIMIT]
def event_context(store, event, radius_km=DEFAULT_RADIUS_KM, hazard_store: HazardStore | None = None) -> dict
    # existing behaviour; when hazard_store is not None the dict gains "hazards": event_hazards(hazard_store, event)
def hazard_lines(hazards: list[dict], retrieved_at: str | None) -> list[str]     # the explain section
def explain_event_text(event, context=None, hazards: dict | None = None) -> str
    # new optional third arg: {"retrieved_at": str | None, "items": [hazard_row, ...]}
```
`resolve_locator` is reused unchanged (near | airfield | port | event_id).

### schemas.py additions (OpenAPI only; responses go through `json_response(model)`, never a dict)
```python
class HazardItem(Hazard):                 # Hazard fields, but geometry optional + distance
    geometry: dict | None = None
    distance_km: float | None = None
class HazardsPage(BaseModel):  items: list[HazardItem]; next_cursor: str | None
class GeoJSONFeatureCollection(BaseModel):  type: Literal["FeatureCollection"]; features: list[dict]; truncated: bool
# existing EventContext gains:  hazards: list[HazardItem] = []
```
`/v1/hazards/geojson` has a free-form body, so it returns `JSONResponse(dict)` directly (media type `application/geo+json` is not required; plain JSON). Other routes build models: `HazardsPage(items=[HazardItem.model_validate(hazard_row(h, geometry)) ...], next_cursor=nxt)`.

### params.py additions
```python
HAZARD_QUERY_PARAMS = frozenset({"kind","status","country","bbox","near","radius_km","since","geometry","limit","cursor"})
GEOJSON_QUERY_PARAMS = HAZARD_QUERY_PARAMS - {"geometry", "cursor"}
def _parse_bbox(bbox: str) -> tuple[float, float, float, float]   # extracted from build_facility_query, behaviour unchanged
def build_hazard_query(*, kind, status, country, bbox, near, radius_km, since, limit, cursor) -> HazardQuery
```
`kind` and `status` are repeatable and comma-separated, lower-cased, checked against `HAZARD_KINDS` / `HAZARD_STATUSES` (ValueError otherwise). `country` upper-cased. `near` through `parse_lonlat`. A naive `since` is taken as UTC.

## Behaviour

### REST (all under `protected`, so X-API-Key; routes are plain `def`)
Registration order in `routes_hazards.py` is the contract (`/{hazard_id}` would capture `geojson`):
1. `GET /hazards/geojson` 2. `GET /hazards` 3. `GET /hazards/{hazard_id}`

**`GET /v1/hazards`**, `strict_query(HAZARD_QUERY_PARAMS)`:
- `kind[]`, `status[]` (any-match), `country`, `bbox` (`minLon,minLat,maxLon,maxLat`), `near=lon,lat`, `radius_km` (float, native `gt=0, le=500`, default 50, used only with `near`, else ignored), `since` (ISO 8601 `datetime | None`, native parsing, keeps hazards with `observed_at >= since`), `geometry` (bool, default false), `limit` (native 1..500, default 100), `cursor`.
- `build_hazard_query(...)` runs OUTSIDE the store try block: its ValueError/ValidationError gives 422 `invalid_parameter` (one-line message, no input echo). Only `store.query()` ValueError gives 400 `invalid_cursor` (a cursor can go stale after a filter change or file reload; this is a normal outcome).
- Response `{items, next_cursor}`. Each item is `hazard_row(hit, geometry=geometry)`: the geometry key is always present and is `null` unless `geometry=true` (decision: "omit" in §4.8 is implemented as null so the shape is stable). With `near`, items are in distance order and `distance_km` is a number (0.0 if the point is inside the zone); without it `distance_km` is null.

**`GET /v1/hazards/{hazard_id}`**: `strict_query(frozenset())`; `store.get(id)` or 404 `hazard_not_found`; returns the hazard WITH geometry and `distance_km: null`.

**`GET /v1/hazards/geojson`**, `strict_query(GEOJSON_QUERY_PARAMS)`: same filters, no `cursor` and no `geometry` (geometry is always included). `limit` default 500, max 500. Body:
```json
{"type": "FeatureCollection", "truncated": false,
 "features": [{"type": "Feature", "id": "<hazard id>", "geometry": {…GeoJSON…} | null,
               "properties": {…every Hazard field except geometry…, "distance_km": 3.2 | null}}]}
```
`truncated` is `next_cursor is not None`. Features follow the same order as the list route.

**`GET /v1/events/{event_id}/context?radius_km=`**: unchanged for `responders` and `radius_km` (the responders radius). New: the route calls `event_context(fstore, event, radius_km, hazard_store=hstore)`, so the body gains `hazards`: up to 10 hazards within a fixed 50 km of the event point (`radius_km` does not affect it), each with `distance_km` and `geometry: null`, ordered active, then recent, then past, then by distance. `hazards` is always present (`[]` when the store is empty or nothing is near). `CONTEXT_QUERY_PARAMS` is unchanged.

### MCP (mcp_server.py, same style as `find_facilities`; read-only)
`find_hazards(kind=None, near=None, airfield=None, port=None, event_id=None, radius_km=50, status=None, limit=10)`
- `kind`, `status`: `list[str] | str | None` through `_as_list`; `near`: `str | list[float] | None`.
- Errors via `_tool_error(code, msg)`: `invalid_limit` (limit not in 1..50), `invalid_radius` (not `0 < r <= 500`, NaN rejected), `invalid_kind` (message lists the four kinds), `invalid_status` (lists the three), and the `resolve_locator` codes (`invalid_location`, `invalid_near`, `airfield_not_found`, `port_not_found`, `event_not_found`).
- Work in `asyncio.to_thread`: `resolve_locator`, `get_hazard_store`, `store.query(HazardQuery(kinds, statuses, near=centre, radius_km, limit))`. Rows are `compact_hazard_row`, nearest first, `distance_km` non-null.
- Return like `find_facilities`: one `TextContent` per row (`json.dumps(row, separators=(",", ":"))`) plus `structuredContent={"result": rows}`; empty gives one text block `"no hazards match"` with `{"result": []}`.
- Docstring: "Find fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near a point, airfield, port or event. Not an official warning; burnt areas show what has already burned."
- `get_event_context(id)` calls `event_context(fstore, event, 25, hazard_store=hstore)` (same dict as REST, default radius).
- `explain_event` work function also loads the hazards (see below). No other tool changes.

### explain_event "Nearby hazards" section
`explain_event_text(event, context=None, hazards=None)` stays pure. The callers (MCP `explain_event`, A2A `explain_event`), inside their existing `asyncio.to_thread` work function, compute `hz = event_hazards(hstore, event) if hazards_loaded(hstore) else None` and `retrieved_at = hstore.coverage()["retrieved_at"]`; they pass `hazards={"retrieved_at": retrieved_at, "items": hz_rows}` (so the third argument is `dict | None`; `hazard_lines(items, retrieved_at)` renders it). With no snapshot the argument is `None` and the text is byte-identical to today, so the golden MCP and A2A literals stay unchanged.

Placement: after the "Nearby responders" lines (or after the Evidence lines when no responders section), BEFORE the maritime AIS caveat and the final attribution line, so `lines[-1]` / `lines[-2]` assertions still hold.
```
Nearby hazards (EFFIS/GDACS, Copernicus-derived, snapshot 2026-11-29T09:30Z, within 50 km of the event point; not an official warning):
- Wildfire (active, high): Monchique, 12.3 km, observed 2026-11-28T09:10Z, EFFIS
- Flood (recent): Guadiana basin, inside the zone, observed 2026-11-27T00:00Z, GDACS
```
- At most `HAZARD_EXPLAIN_LINES` (5) lines, in `items` order. Kind labels: Wildfire, Burnt area, Flood, Hazard (kind `other`). Parenthesis: `status`, then `, <severity>` if present. Name null prints `unnamed`. Distance: `<d:.1f> km`, or `inside the zone` when `distance_km == 0`. `observed_at` is cut to minutes (`s[:16] + "Z"`). Source is `source.name`. If more than 5 exist, append `- … and N more within 50 km`.
- `snapshot <retrieved_at minutes>Z` is omitted from the header when `retrieved_at` is null.
- Dataset loaded but nothing within 50 km: the header is followed by `- none within 50 km` (this is information: it says the layer looked).

### A2A

**Card:** add `_skill("find_hazards", "Find nearby hazards", "Fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near an airfield, port, point or event. Not an official warning.", ["hazards near LPFR", "fires near FIHEL", "floods near EKCH", '{"skill":"find_hazards","airfield":"LPFR","kind":"wildfire","limit":5}'], tags=["hazards","fire","flood","air","maritime"])`, placed after `find_facilities`, before `status`; always listed.

**Parser (parser.py):**
- `Skill` and `_SKILLS` gain `"find_hazards"`. `SkillRequest` gains `statuses: tuple[str, ...] | None = None`; the existing `kinds`, `near`, `airfield`, `port`, `event_id`, `radius_km`, `limit` are reused (for this skill `kinds` holds hazard kinds; `radius_km` is `(0, 500]` and the parser always sets 50 when absent; `limit` is 1..50 and the parser always sets 10 when absent). Exactly one of `near`, `airfield`, `port`, `event_id`.
- EXAMPLES: insert `"hazards near LPFR"`, `"fires near FIHEL"`, `"floods near EKCH"` before `"events at port FIHEL last 24h"` (same rule as T29, keeps `EXAMPLES[:3]` and `EXAMPLES[-3:]` valid).
- **Text grammar** (case-insensitive; optional leading `find`/`show`/`list` skipped; checked in the same early block as facilities, BEFORE the verb dispatch):
  ```
  hazard_request := ["active"] HAZ_WORD ("near"|"at"|"around") SITE [("within"|"radius") N ["km"]] ["limit" N]
                  | ["active"] HAZ_WORD "for" EVENT_ID [("within"|"radius") N ["km"]] ["limit" N]
  HAZ_WORD := hazard | hazards                      -> kinds None (all kinds)
            | fires | wildfire | wildfires          -> ("wildfire", "burnt_area")
            | flood | floods                        -> ("flood",)
  ```
  `SITE` is exactly the facilities SITE (ICAO, LOCODE, `port X`, `airport X`, `lon,lat`), parsed by the existing `_fac_site`. `active` before the word sets `statuses=("active",)`; the text cannot express `recent`/`past` (data form only). The singular `fire` keeps meaning fire stations (T29, unchanged); only `fires` is a hazard word. Radius: `radius_km` default 50, `0 < r <= 500`, else NeedInput `"the radius must be greater than 0 and at most 500 km."`. `limit N` 1..50.
  Refactor: extract the `within/radius/limit` tail loop of `_parse_facility_text` into `_parse_tail(tokens, i, default_radius, max_radius) -> (radius, limit, i)` used by both; facility messages and results stay byte-identical (every T29 parser test must pass unchanged). Same for the locator block of `_parse_facility_data` (`_parse_locator(data) -> dict`).
- **Data form:** `{"skill": "find_hazards", "near"|"airfield"|"port"|"event_id": …, "kind": "wildfire" | ["flood","burnt_area"], "status": "active" | [...], "radius_km": 100, "limit": 5}`. Allowed keys exactly `skill, near, airfield, port, event_id, kind, status, radius_km, limit`; anything else (incl. `filter`, `id`) is NeedInput with that key list. `find_hazards` is dispatched BEFORE the generic `allowed` check, like `find_facilities`. `kind`/`status`: string (comma-separated allowed) or list of strings, each in the valid tuple (lower-cased), else NeedInput. Locator rules, `radius_km` (number, not bool, `(0, 500]`), `limit` (whole number 1..50, not bool) as in T29. The NeedInput skill lists gain `find_hazards`.

**Executor (executor.py):** new branch `elif req.skill == "find_hazards": await self._find_hazards(updater, req)`:
- In `asyncio.to_thread`: `resolve_locator(...)` (a ValueError becomes `updater.failed` with text `"<code>: <message>"`), `get_hazard_store`, `store.query(HazardQuery(kinds=list(req.kinds) if req.kinds else None, statuses=list(req.statuses) if req.statuses else None, near=centre, radius_km=req.radius_km, limit=req.limit))`.
- Artifact name `hazards`, parts `[text, data]`, then `complete()`. Data: `{"center": [lon,lat], "radius_km", "event_id": str|None, "count", "truncated": nxt is not None, "hazards": [compact_hazard_row...]}` (numbers return as floats, as for `find_facilities`).
- Text: `"<n> hazards within <r> km of <label>, nearest first:\n- <Kind label> (<status>[, <severity>]) <name|unnamed>, <d> km (inside the zone when 0), observed <minute Z>"`, or `"no hazards within <r> km"`. `<label>` is airfield, port, event id, or `lon,lat`.
- The existing `explain_event` branch adds the hazards computation to its `explain_work` (same thread call). Other branches unchanged. An empty store completes with the "no hazards" text.

## Data examples
`GET /v1/hazards?kind=wildfire&near=-7.97,37.01&radius_km=100&limit=2`
```json
{"items": [{"id": "effis-ba-123456", "kind": "wildfire", "status": "active", "name": "Monchique",
   "geometry": null, "point": [-8.55, 37.32], "h3": "87…ffffff", "bbox": [-8.62, 37.27, -8.48, 37.37],
   "country": "PT", "severity": "high", "area_ha": 1234.5,
   "observed_at": "2026-11-28T09:10:00Z", "updated_at": "2026-11-28T12:00:00Z",
   "source": {"name": "EFFIS", "license": "…", "url": "…", "retrieved_at": "2026-11-29T09:30:00Z"},
   "distance_km": 47.1}], "next_cursor": null}
```
`GET /v1/events/evt_…/context` (LPFR event): `{"event_id": "evt_…", "point": [-7.97, 37.01], "radius_km": 25.0, "responders": {…}, "hazards": [{"id": "effis-ba-123456", …, "geometry": null, "distance_km": 47.1}]}`.
MCP `find_hazards {"airfield":"LPFR","kind":"wildfire","limit":2}` row:
`{"id":"effis-ba-123456","kind":"wildfire","status":"active","name":"Monchique","severity":"high","area_ha":1234.5,"country":"PT","distance_km":47.1,"observed_at":"2026-11-28T09:10:00Z","source":"EFFIS"}`.
A2A text `fires near FIHEL within 100km` parses to `SkillRequest(skill="find_hazards", kinds=("wildfire","burnt_area"), port="FIHEL", radius_km=100.0, limit=10)`; `active floods near EKCH` gives `kinds=("flood",)`, `statuses=("active",)`, `airfield="EKCH"`, `radius_km=50.0`.

## Errors and edge cases
- Missing parquet: `/hazards` gives `{items: [], next_cursor: null}`, `/hazards/geojson` gives an empty FeatureCollection with `truncated: false`, `/hazards/{id}` 404 `hazard_not_found`, `/context` gives `hazards: []`, MCP gives "no hazards match", A2A "no hazards within N km", explain is byte-identical to today. A parquet that changes on disk is picked up on the next request via `reload_if_changed()`.
- REST 422 `unknown_parameter` for unknown params. 422 `invalid_parameter` (has `code`): bad `kind`, `status`, `bbox` (including `1,1,1,2`), `near`. Native FastAPI 422 (no `code`): `radius_km` outside `(0, 500]`, `limit` outside 1..500, bad `since`, bad `geometry`. 400 `invalid_cursor` only from `store.query()`. 401/503 from `require_api_key`. 404 `hazard_not_found`, `event_not_found`.
- `/v1/hazards/geojson` is never captured by `/{hazard_id}` (route order; a test pins it). Geometry may be null for a Feature; that is valid GeoJSON.
- Past or stale hazards are returned (they carry `status`); filtering is the caller's choice. The context lists active first so a stale burnt area does not push out a live fire.
- The 50 km context radius is fixed in T36; the explain header states it.
- Thread safety: store calls run in the threadpool (REST plain `def`) or `asyncio.to_thread` (MCP, A2A).
- Existing context tests that assert the exact `responders` shape keep passing; none asserts the full key set of the context body (implementer: grep before editing and adjust only if one does).

## Tests
All offline. `tests/api/hazards_fixture.py` builds a store in `tmp_path` with T35's `make_hazard` and `write_hazards_parquet`: 7 hazards with simple square Polygon geometries: H_FIRE_LPFR (wildfire, active, high, about 45 km from LPFR), H_BURNT_LPFR (burnt_area, recent, about 30 km from LPFR), H_FLOOD_PT (flood, past, far from LPFR, country PT), H_FLOOD_EKCH (flood, recent, medium, about 20 km from EKCH, country DK), H_INSIDE_EKCH (wildfire, active, polygon containing the EKCH point, distance 0), H_FIRE_ES (wildfire, active, Spain, more than 500 km from EKCH), H_OTHER (kind other, Point geometry, country CZ). `build_store(tmp_path)` and `empty_store(tmp_path)` (missing path) mirror the facilities fixture. The `app` fixture calls `create_app(settings, hazard_store=store)`.

`tests/api/test_api_hazards.py`
- `test_hazards_requires_api_key`: 401 on all four routes (list, geojson, id, context).
- `test_list_no_filter`: 7 items, `next_cursor` null, `distance_km` null on all, `geometry` null on all.
- `test_list_geometry_true`: `geometry=true` returns the GeoJSON dict for each item.
- `test_list_kind_status_repeat_and_comma`: `kind=wildfire&kind=flood` equals `kind=wildfire,flood` (same id set); `status=active` returns only active ids.
- `test_list_near_sorted_with_distance`: `near=12.656,55.618&radius_km=50` has non-decreasing `distance_km`, H_INSIDE_EKCH first with `0.0`, H_FIRE_ES absent, H_FLOOD_EKCH present.
- `test_list_filters`: `country=PT` (case-insensitive input), `bbox=…`, `since=<ISO>` (hazards older than `since` are dropped) each return the expected ids; `near` plus `bbox` is ANDed.
- `test_list_pagination`: `limit=3` plus following `next_cursor` until null yields all 7 with no duplicates.
- `test_list_param_errors`: `foo=1` gives 422 `unknown_parameter`; `kind=fire`, `status=old`, `near=abc`, `near=200,10`, `bbox=1,2,3`, `bbox=1,1,1,2` give 422 with `code == "invalid_parameter"`; `radius_km=0`, `radius_km=501`, `limit=0`, `limit=501`, `since=abc` give 422 with NO `code`; a bad `cursor` gives 400 `invalid_cursor`.
- `test_get_hazard_with_geometry_and_404`: known id returns geometry and `distance_km` null; unknown id gives 404 `hazard_not_found`; `?limit=1` gives 422 `unknown_parameter`.
- `test_geojson_route_not_captured_by_id`: `/v1/hazards/geojson` returns `type == "FeatureCollection"` (not 404); each feature has `id`, non-null `geometry`, `properties.kind`, no `properties.geometry`; `?kind=flood` filters; `?cursor=x` and `?geometry=true` give 422 `unknown_parameter`; `limit=2` gives `truncated: true`.
- `test_context_has_hazards`: LPFR event: `hazards` ids are exactly {H_FIRE_LPFR, H_BURNT_LPFR} ordered active before recent, each `distance_km <= 50`, `geometry` null; EKCH event: H_INSIDE_EKCH first (distance 0), then H_FLOOD_EKCH; `radius_km=5` shrinks `responders` but not `hazards`.
- `test_context_hazards_cap_and_order`: a store with 12 near hazards of mixed status returns 10, active first, then by distance.
- `test_empty_store`: list, geojson (`features == []`), context (`hazards == []`) return 200; `/hazards/x` is 404.
- `test_reload_on_change`: rewrite the parquet between two requests; the second sees the new content.

`tests/api/test_api_hazards_mcp.py` (reuse the `_factory`/`streamablehttp_client` pattern from `test_api_facilities_mcp.py`; all calls of a test in one session)
- `test_mcp_lists_find_hazards`: tool set gains `find_hazards`.
- `test_find_hazards_by_airfield`, `_by_port`, `_by_near_string_and_list`, `_by_event_id`: exact key set `id,kind,status,name,severity,area_ha,country,distance_km,observed_at,source`, sorted by distance, `source` is a string.
- `test_find_hazards_filters`: `kind` list, `status`, `limit=1` respected.
- `test_find_hazards_errors`: zero locators, two locators, `limit=51`, `radius_km=0`, `radius_km=501`, `kind=bogus`, `status=old`, `near="abc"`, unknown airfield `ZZZZ`, unknown port, unknown event each give `isError` with the matching code prefix.
- `test_find_hazards_empty`: far-away point gives one text block "no hazards match" and `structuredContent.result == []`.
- `test_get_event_context_equals_rest`: MCP dict equals the REST `/context` body including `hazards`.
- `test_explain_event_with_hazards_section`: golden literal of the full text with the section before the final line; with both datasets loaded the order is responders, hazards, final line.
- `test_explain_event_inside_zone_and_more_line`: `inside the zone` for distance 0; 7 hazards near gives 5 lines plus `- … and 2 more within 50 km`.
- `test_explain_event_empty_snapshot_prints_none`: store with a meta `retrieved_at` but zero rows prints the header and `- none within 50 km`.
- `test_explain_event_no_snapshot_unchanged`: the existing `GOLDEN_EXPLAIN` literal in `tests/api/test_api_mcp_golden.py` passes unmodified with a missing hazards file (that file is NOT edited).
- `test_explain_vessel_event_section_order`: maritime event keeps the AIS caveat as `lines[-2]` with the hazards section above it.

`tests/a2a/test_a2a_parser_hazards.py` (pure; helpers as in `test_a2a_parser_facilities.py`)
- `hazards near LPFR`, `Hazards near lpfr`, `find hazards near LPFR`, `fires near FIHEL`, `wildfires near EKCH`, `floods near EKCH`, `flood at EKCH`, `hazards near 14.26,50.10`, `active fires near FIHEL`: expected `kinds`, `statuses`, locator, `radius_km=50.0`, `limit=10`.
- `fires near FIHEL within 100km`, `... within 100 km`, `... radius 100.5`: radius parsed; `within 0`, `within 501`, `within abc`: NeedInput; `hazards near LPFR limit 5` gives `limit=5`; `limit 51` NeedInput; `hazards for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC` sets `event_id`; `hazards for evt_bad` NeedInput; `hazards near XY` and bare `hazards near` NeedInput with EXAMPLES.
- Data forms: airfield with kind and limit; `near` as list and string; `kind` as comma string and as list; `status`; errors: two locators, no locator, unknown key (`filter`, `id`) with the hazards key list in the message, `limit` 51, `radius_km` 0, `radius_km` 501, bool `limit`, `kind="x"`, `status="old"`.
- Regression: `fire near EKCH` and `fire stations near EKCH` still give `find_facilities`; `find events at EKCH` still `query_events`; `emergency fire near X` still NeedInput; every pre-existing parser test (`test_a2a_parser.py`, `test_a2a_parser_facilities.py`) passes unchanged.

`tests/a2a/test_a2a_hazards.py` (reuse `run_a2a`, `_msg`, `final_task`, `artifact_dicts`; apps via `build_a2a_app(settings, hazard_store=store)`)
- `test_card_lists_find_hazards_skill`: id, tags `["hazards","fire","flood","air","maritime"]`, listed with and without watch enabled.
- `test_fires_near_airfield_text`: completed task, artifact name `hazards`, `parts[0].text` starts with the count line, `parts[1].data["hazards"][0]["kind"]` in the requested kinds, distances ascending.
- `test_floods_near_port_text`, `test_find_by_data_part_near`, `test_hazards_for_event`.
- `test_find_unknown_airfield_fails` (`airfield_not_found`), `test_find_unknown_event_fails` (`event_not_found`).
- `test_find_empty_store_completes`: text "no hazards within 50 km".
- `test_explain_event_over_a2a_has_hazards_section` and `test_explain_event_over_a2a_golden_unchanged_without_hazard_file` (existing `GOLDEN_EXPLAIN` literal from `test_a2a_oneshot.py`, unmodified).
- Regression: `test_a2a_oneshot`, `test_a2a_status`, `test_a2a_watch`, `test_a2a_push`, `test_a2a_auth_card`, `test_a2a_facilities` pass untouched.

Existing tests that must change: only the MCP tool-name set (and the card skill-id set only if it is an equality; `test_a2a_auth_card` uses `<=`).
Final check: `pytest tests/api tests/a2a -q`, then the full suite; report the counts.

## Out of scope
- Anything in `src/seclayer/hazards/` (fetchers, normaliser, parquet, store, fetch CLI, live-runner thread, `hazards` status feed): T35.
- The alerts board layer, event detail list, LifeGuard changes: T37. Dev console tabs.
- A REST `/v1/hazards/coverage`, an MCP `get_hazard`, a `hazard_radius_km` parameter on `/context`, hazards inside the Event, webhooks or A2A `watch`, routing around hazards, any warning semantics.

## Open questions
1. T35 interface above (field names, `since` meaning, `coverage()` keys, `testing.py` helpers, distance-to-geometry semantics in `query`) must be reconciled with `specs/T35-hazards-data.md`.
2. `/v1/hazards` hides geometry as `null` (not an omitted key); confirm this reading of §4.8 "omit".
3. Context ordering (active first) and cap of 10 are T36 choices; §4.8 only says "within 50 km, each with `distance_km`".

## Review
Reviewer verdict (29 Nov): **CHANGES** (reconcile with T35; the rest of the design mirrors T29 well). Prefer changing T36 to T35 unless noted.
1. **`since` meaning.** T36 says `observed_at >= since` (HazardQuery comment, REST text, `test_list_filters`). §4.8 (orchestrator note) and T35 use the latest activity time `ref_at`. Fix T36 in all three places and put "latest activity time" in the OpenAPI description. `HazardItem` does not expose `ref_at`, so the test should assert via the fixture's known `ref_at`, not `observed_at`.
2. **`testing.py` shapes.** T35: `make_hazard(**overrides) -> HazardRecord`, `write_hazards_parquet(path, records: list[HazardRecord])`. T36 assumes `Hazard`. Fix the fixture text: records carry `ref_at`/`is_current`; statuses come from them relative to the store clock, so `build_store` must create `HazardStore(path, now=lambda: FIXED_NOW)` (T35 review item 3 exports it) and inject it with `create_app(hazard_store=store)`. Otherwise H_FLOOD_PT "past" and H_FIRE_LPFR "active" depend on the real date.
3. **Default order without `near`.** T36 says "newest observed_at first"; T35 orders by status rank, severity rank, `observed_at` desc, id. Fix T36 text; keep `test_list_no_filter`/`test_list_pagination` asserting id sets only, plus one test that the first item is the active/high one. With `near` the order `(distance, id)` matches.
4. **Geometry argument.** T35's `query(q, *, include_geometry=False)`. T36 calls `store.query(q)` and then `hazard_row(hit, geometry)`, so `geometry=true` would return null. Fix: REST list calls `query(q, include_geometry=geometry)`, geojson calls it with `True`, context/MCP/A2A use the default. `store.get(id)` already includes geometry.
5. **`coverage()` keys.** T35 returns `{"retrieved_at", "total", "counts": {"by_kind", "by_status", "by_source"}, "sources"}`, not `counts: {kind: n}`. T36 only reads `retrieved_at` and `total`; correct the comment. `hazards_loaded` relies on T35 defining `retrieved_at` as the last successful fetch (None when no source ever succeeded; T35 review item 2); add `test_explain_all_sources_failed_is_not_loaded` using a meta with only failed sources.
6. **`query_all` / `nearest`.** T36 pages with `query` (geojson: `limit` max 500, `truncated`); T35 drops `query_all` (T35 review item 5). Say so in T36 and keep `query` for geojson.
7. **Context truncation bug.** `event_hazards` queries `limit=100` nearest first, then sorts active first and cuts to 10. With more than 100 hazards within 50 km (EFFIS month layer is dense after fire season), a far active one is dropped. Fix: use `limit=500` (the model max; 50 km radius keeps it small) or `statuses=("active",)` first then the rest.
8. **Constants.** Import `Kind`/`Status` from `seclayer.hazards` (`typing.get_args`) instead of hard-coding two tuples; T36 imports `HazardStore` anyway, so there is no extra coupling and no drift. T35 `Hazard.name` is non-null `str` (T36 says `str | None`); keep `unnamed` only as a defensive fallback and drop `name: str | None` from the assumed interface. `HazardQuery` raises pydantic `ValidationError` (a `ValueError`) for radius/limit, which T36 already routes to 422.
9. **Existing tests that WILL change (corrected).** `tests/api/test_api_facilities_mcp.py:67` is an equality on the tool set (not conditional) and `tests/api/test_api_mcp.py:37` too: both gain `find_hazards`. Grep found no card skill-id or `len(skills)` equality (A2A `test_a2a_auth_card` uses `<=` as stated). Update the "only if" wording.
10. **Size: split recommended** (parser refactor of `_parse_facility_text`/`_parse_facility_data` is the riskiest part and the whole task touches ~14 source files and 5 test files).
   - **T36a (REST + MCP + explain):** `routes_hazards.py`, `app.py`, `shared_views.py`, `schemas.py`, `params.py`, `routes_facilities.py` (context route), `mcp_server.py`, tests `tests/api/*` incl. the two MCP tool-set edits.
   - **T36b (A2A):** `a2a_agent/parser.py`, `executor.py`, `card.py`, `tests/a2a/*` incl. `conftest.py`. Depends on T36a (`shared_views` helpers, `explain_event_text(hazards=)`) and the T35a store.
   Files are disjoint. T36a depends only on T35a, so it can start before the fetchers exist.
11. **File ownership OK.** T36 never touches `status.py`/`FeedOut` (owned by T35b), `live_runner.py`, `src/seclayer/hazards/**`, or `src/alertsapp/*` (T37b). `schemas.py` has no feed model, so there is no overlap. Null-geometry reading of "omit" and the 10-item active-first context are fine (accepted by the orchestrator); keep `geometry` key always present as written.
12. **Minor.** `GET /hazards/{id}` with `distance_km: null` is fine. Context `hazards` uses `HazardItem` so OpenAPI gets `geometry: null`; make sure `EventContext.hazards` has a default so old test constructors keep working (already `= []`).

## Deviations
(empty)
