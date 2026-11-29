# T36 Hazards exposure (REST, event context, MCP, explain_event, A2A)
Status: approved
Brief: Serve the hazards dataset (EFFIS / GDACS / CEMS-RM fire and flood zones from T35) through REST, the event context, one MCP tool, the explain_event text and an A2A skill, exactly as CLAUDE.md §4.8 says; the event schema does not change and nothing is fetched on a request path.

Split (orchestrator, after review): **T36a** = REST + event context + MCP + explain (depends only on T35a); **T36b** = A2A (depends on T36a). Files of the two parts are disjoint. Each part has its own Files, Behaviour and Tests below; shared sections (T35 interface, data examples, errors) come first and last.

## Goal
T35 builds `data/hazards.parquet` and `HazardStore`. T36 only reads that store:
- T36a: REST `GET /v1/hazards`, `/v1/hazards/{id}`, `/v1/hazards/geojson`; `GET /v1/events/{id}/context` gains `hazards` (within 50 km of the event point); MCP read-only `find_hazards`; MCP `get_event_context` returns the same dict as REST, so it gains `hazards` too; a "Nearby hazards" section in the `explain_event` text (shared by MCP and A2A).
- T36b: A2A skill `find_hazards` with new text phrases, and the hazards section in the A2A `explain_event`.

A missing or empty hazards file gives empty results and a normal 200, never a 500. T36 mirrors T29 (`specs/T29-facilities-api.md`, implemented) and reuses its helpers.

## Depends on T35a (T35 is the source of truth; interface as of the T35 revision of 29 Nov)
```python
# seclayer.hazards  (re-exports Hazard, HazardHit, HazardQuery, HazardStore, Kind, Status)
Kind = Literal["wildfire","burnt_area","flood","other"];  Status = Literal["active","recent","past"]
class Hazard(BaseModel):     # exactly §4.8; name is a non-null str
    id; kind; status; name: str; geometry: dict | None; point; h3; bbox; country; severity; area_ha
    observed_at; updated_at; source: HazardSource(name, license, url, retrieved_at)
@dataclass(frozen=True) class HazardRecord: hazard: Hazard; ref_at: datetime; is_current: bool   # store-internal; status is recomputed from them
class HazardHit(BaseModel): hazard: Hazard; distance_km: float | None = None                       # 3 dp
class HazardQuery(BaseModel):   # raises pydantic ValidationError (a ValueError) on bad radius/limit
    kinds; statuses; country; bbox (hazard bbox intersects); near (lon, lat); radius_km=Field(50, gt=0, le=500)
    since: datetime | None   # tz-aware; matches ref_at >= since (latest activity time)
    limit=Field(100, ge=1, le=500); cursor: str | None
class HazardStore:
    def __init__(self, path, *, now=utcnow); @classmethod from_settings(cls, settings)   # settings.data_dir / "hazards.parquet"
    def reload_if_changed(self) -> None            # never raises; missing/corrupt file = empty store
    def get(self, id) -> Hazard | None             # WITH geometry, status recomputed
    def query(self, q, *, include_geometry=False) -> tuple[list[HazardHit], str | None]   # include_geometry=False gives hazard.geometry = None
    def coverage(self) -> dict    # {"retrieved_at": str|None, "total": int, "counts": {"by_kind","by_status","by_source"}, "sources": {...}}
# Order: with near, (distance_km, id); without near, status rank active<recent<past, severity rank high<medium<low<null, observed_at desc, id.
# Cursor = keyset on that order plus a filter fingerprint; a malformed or stale cursor raises ValueError. Bad bbox (min>=max) raises ValueError.
# retrieved_at = max last_ok_at over meta sources ("...Z"), None when there is no meta or no source ever succeeded; ok-but-empty snapshot is non-null.
# seclayer.hazards.testing
FIXED_NOW: datetime                                 # HazardStore(path, now=lambda: FIXED_NOW) gives the intended statuses
def make_hazard(**overrides) -> HazardRecord        # overrides: Hazard fields (incl. nested source) plus ref_at, is_current
def write_hazards_parquet(path, records: list[HazardRecord]) -> None
```
Status rule (T35): `active` if `is_current` and age <= 72 h; `recent` if age <= 30 d; else `past`; age = `FIXED_NOW - ref_at`. `store.nearest` and `query_all` are NOT used by T36 (T35 drops `query_all`; `nearest` is optional). The geojson route pages with `query` (limit max 500, `truncated`). If T35 changes any of this, the implementer adapts only the thin glue in `params.build_hazard_query` and `shared_views`.

`hazards_meta.json` (read by the store from the same directory) has `{"sources": {"effis": {"status": "ok"|"failed", "fetched_at": "…Z", "last_ok_at": "…Z"|null, "count": n, "error": …}}}`; T36 tests that need a snapshot time without rows write this file by hand.

---
# PART T36a: REST + event context + MCP + explain
Depends on: T35a. Status of the part follows the file Status.

## Files (T36a)
- create: `src/seclayer/api/routes_hazards.py`
- modify: `src/seclayer/api/app.py`, `src/seclayer/api/shared_views.py`, `src/seclayer/api/mcp_server.py`, `src/seclayer/api/schemas.py`, `src/seclayer/api/params.py`, `src/seclayer/api/routes_facilities.py` (only the `/events/{id}/context` route: pass the hazard store)
- create (tests): `tests/api/hazards_fixture.py`, `tests/api/test_api_hazards.py`, `tests/api/test_api_hazards_mcp.py`
- modify (tests, both are equality assertions and WILL change): `tests/api/test_api_mcp.py:37` (`test_mcp_protocol_and_tools`) and `tests/api/test_api_facilities_mcp.py:67` (tool-set equality): each tool set gains `find_hazards`.
- do NOT touch: `src/seclayer/hazards/**`, `src/seclayer/facilities/**`, `status.py`, `live_runner.py`, `routes.py`, `routes_sites.py`, `a2a_agent/**`, the alerts app, the dev console, `pyproject.toml`, `landing/`.

## Interfaces (T36a)

### Wiring (app.py)
```python
def create_app(settings=None, *, baselines=None, extensions=(), site_registry=None,
               facility_store=None, hazard_store: HazardStore | None = None) -> FastAPI:
    app.state.hazard_store = hazard_store if hazard_store is not None else HazardStore.from_settings(settings)
```
`import seclayer.api.routes_hazards  # noqa: F401` goes in the existing import block, BEFORE `app.include_router(protected)`. Tests inject a store via `create_app(..., hazard_store=store)`. Every existing fixture uses `Settings(data_dir=tmp_path)`, so a real `data/hazards.parquet` is never read.

### shared_views.py additions
```python
HAZARD_KINDS = typing.get_args(Kind); HAZARD_STATUSES = typing.get_args(Status)   # imported from seclayer.hazards, not hard-coded
HAZARD_CONTEXT_RADIUS_KM = 50.0; HAZARD_CONTEXT_LIMIT = 10; HAZARD_EXPLAIN_LINES = 5
HAZARD_DEFAULT_RADIUS_KM = 50.0; HAZARD_MAX_RADIUS_KM = 500.0
_HAZARD_LABEL = {"wildfire": "Wildfire", "burnt_area": "Burnt area", "flood": "Flood", "other": "Hazard"}

def get_hazard_store(state) -> HazardStore         # state.hazard_store after reload_if_changed()
def hazard_row(hit: HazardHit) -> dict             # hazard.model_dump(mode="json") + "distance_km"; geometry is whatever the store returned (None unless include_geometry=True)
def compact_hazard_row(hit: HazardHit) -> dict     # id, kind, status, name, severity, area_ha, country, distance_km, observed_at (ISO string), source (source.name string); nulls kept
def hazards_loaded(store) -> bool                  # cov = store.coverage(); cov["retrieved_at"] is not None or cov["total"] > 0
def event_hazards(store, event) -> list[dict]
    # hits, _ = store.query(HazardQuery(near=event_point(event), radius_km=50, limit=500))   (geometry omitted)
    # 500 is the model max; a 50 km radius keeps the set small, so a far active hazard is never cut before sorting
    # rows = [hazard_row(h) ...]; stable sort by (status rank active<recent<past, distance_km); return rows[:10]
def event_context(store, event, radius_km=DEFAULT_RADIUS_KM, hazard_store=None) -> dict
    # existing behaviour; when hazard_store is not None the dict gains "hazards": event_hazards(hazard_store, event)
def hazard_lines(items: list[dict], retrieved_at: str | None) -> list[str]     # the explain section
def explain_event_text(event, context=None, hazards: dict | None = None) -> str
    # new optional third arg: {"retrieved_at": str | None, "items": [hazard_row, ...]}
```
`resolve_locator` is reused unchanged.

### schemas.py additions (OpenAPI only; responses go through `json_response(model)`, never a dict)
```python
class HazardItem(Hazard):                 # Hazard fields; geometry optional with default, plus distance
    geometry: dict | None = None
    distance_km: float | None = None
class HazardsPage(BaseModel):  items: list[HazardItem]; next_cursor: str | None
# existing EventContext gains:  hazards: list[HazardItem] = []      (default keeps old constructors valid)
```
`/v1/hazards/geojson` has a free-form body and returns `JSONResponse(dict)` directly.

### params.py additions
```python
HAZARD_QUERY_PARAMS = frozenset({"kind","status","country","bbox","near","radius_km","since","geometry","limit","cursor"})
GEOJSON_QUERY_PARAMS = HAZARD_QUERY_PARAMS - {"geometry", "cursor"}
def _parse_bbox(bbox: str) -> tuple[float, float, float, float]   # extracted from build_facility_query, behaviour unchanged
def build_hazard_query(*, kind, status, country, bbox, near, radius_km, since, limit, cursor) -> HazardQuery
```
`kind`/`status` are repeatable and comma-separated, lower-cased, checked against `HAZARD_KINDS`/`HAZARD_STATUSES` (ValueError otherwise). `country` upper-cased. `near` through `parse_lonlat`. A naive `since` is converted to UTC before building the query (the model needs tz-aware).

## Behaviour (T36a)

### REST (all under `protected`, so X-API-Key; routes are plain `def`)
Registration order in `routes_hazards.py` is the contract (`/{hazard_id}` would capture `geojson`): 1. `/hazards/geojson` 2. `/hazards` 3. `/hazards/{hazard_id}`.

**`GET /v1/hazards`**, `strict_query(HAZARD_QUERY_PARAMS)`:
- `kind[]`, `status[]` (any-match), `country`, `bbox` (`minLon,minLat,maxLon,maxLat`; hazard bbox intersects it), `near=lon,lat`, `radius_km` (native `gt=0, le=500`, default 50, used only with `near`, else ignored), `since` (ISO 8601 `datetime | None`, native parsing; OpenAPI description: "latest activity time (`ref_at`), so a still-active hazard matches a recent `since`"), `geometry` (bool, default false), `limit` (native 1..500, default 100), `cursor`.
- `build_hazard_query(...)` runs OUTSIDE the store try block: its ValueError/ValidationError gives 422 `invalid_parameter` (one-line message, no input echo). Only `store.query()` ValueError gives 400 `invalid_cursor` (a cursor can go stale after a filter change or file reload; a normal outcome).
- The route calls `store.query(q, include_geometry=geometry)`. Items are `hazard_row(hit)`; the `geometry` key is always present and is `null` unless `geometry=true` (accepted reading of §4.8 "omit").
- Order: with `near`, `(distance_km, id)` and `distance_km` is a number (0.0 inside a zone); without `near`, the store's default order (active before recent before past, then severity high to low, then newest `observed_at`, then id) and `distance_km` is null.

**`GET /v1/hazards/{hazard_id}`**: `strict_query(frozenset())`; `store.get(id)` (includes geometry) or 404 `hazard_not_found`; `distance_km: null`.

**`GET /v1/hazards/geojson`**, `strict_query(GEOJSON_QUERY_PARAMS)`: same filters, no `cursor`, no `geometry`; the route calls `store.query(q, include_geometry=True)`. `limit` default 500, max 500. Body:
```json
{"type": "FeatureCollection", "truncated": false,
 "features": [{"type": "Feature", "id": "<hazard id>", "geometry": {…} | null,
               "properties": {…every Hazard field except geometry…, "distance_km": 3.2 | null}}]}
```
`truncated` is `next_cursor is not None`. Same order as the list route.

**`GET /v1/events/{event_id}/context?radius_km=`**: `responders` and `radius_km` unchanged (the radius applies to responders only). The route calls `event_context(fstore, event, radius_km, hazard_store=hstore)`, so the body gains `hazards`: up to 10 hazards within a fixed 50 km of the event point, each with `distance_km` and `geometry: null`, ordered active, recent, past, then by distance; `[]` when the store is empty or nothing is near. `CONTEXT_QUERY_PARAMS` unchanged.

### MCP (mcp_server.py, same style as `find_facilities`; read-only)
`find_hazards(kind=None, near=None, airfield=None, port=None, event_id=None, radius_km=50, status=None, limit=10)`
- `kind`, `status`: `list[str] | str | None` through `_as_list`; `near`: `str | list[float] | None`.
- Errors via `_tool_error(code, msg)`: `invalid_limit` (not 1..50), `invalid_radius` (not `0 < r <= 500`, NaN rejected), `invalid_kind` (lists the four kinds), `invalid_status` (lists the three), and the `resolve_locator` codes.
- Work in `asyncio.to_thread`: `resolve_locator`, `get_hazard_store`, `store.query(HazardQuery(kinds, statuses, near=centre, radius_km, limit))` (default `include_geometry=False`). Rows are `compact_hazard_row`, nearest first, `distance_km` non-null.
- Return like `find_facilities`: one `TextContent` per row (`json.dumps(row, separators=(",", ":"))`) plus `structuredContent={"result": rows}`; empty gives one text block `"no hazards match"` with `{"result": []}`.
- Docstring: "Find fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near a point, airfield, port or event. Not an official warning; burnt areas show what has already burned."
- `get_event_context(id)` calls `event_context(fstore, event, 25, hazard_store=hstore)`.
- `explain_event` work function also loads the hazards (below). No other tool changes.

### explain_event "Nearby hazards" section
`explain_event_text(event, context=None, hazards=None)` stays pure. The callers (MCP `explain_event` here; A2A in T36b), inside their existing `asyncio.to_thread` work function, compute `hstore = get_hazard_store(state)`; if `hazards_loaded(hstore)` they pass `hazards={"retrieved_at": hstore.coverage()["retrieved_at"], "items": event_hazards(hstore, event)}`, otherwise `None`. With `None` the text is byte-identical to today, so the golden MCP and A2A literals stay unchanged.

Placement: after the "Nearby responders" lines (or after the Evidence lines when there is none), BEFORE the maritime AIS caveat and the final attribution line, so `lines[-1]` / `lines[-2]` assertions still hold.
```
Nearby hazards (EFFIS/GDACS, Copernicus-derived, snapshot 2026-11-29T09:30Z, within 50 km of the event point; not an official warning):
- Wildfire (active, high): Monchique, 12.3 km, observed 2026-11-28T09:10Z, EFFIS
- Flood (recent): Guadiana basin, inside the zone, observed 2026-11-27T00:00Z, GDACS
```
- At most `HAZARD_EXPLAIN_LINES` (5) lines in `items` order; if `items` holds more than 5, append `- … and N more within 50 km` with N = len(items) - 5 (`items` is already capped at 10). Labels from `_HAZARD_LABEL`. Parenthesis: `status`, then `, <severity>` if present. `name` is non-null in T35; an empty name prints `unnamed` as a defensive fallback. Distance `<d:.1f> km`, or `inside the zone` when `distance_km == 0`. `observed_at` is cut to minutes (`s[:16] + "Z"`). Source is `source.name`.
- `snapshot <retrieved_at minutes>Z` is omitted from the header when `retrieved_at` is null.
- Snapshot loaded but nothing within 50 km: the header is followed by `- none within 50 km`.

## Tests (T36a)
All offline. `tests/api/hazards_fixture.py` builds a store in `tmp_path` with T35's `make_hazard` and `write_hazards_parquet`: `FIXED_NOW` from `seclayer.hazards.testing`; `ref_at` values are chosen relative to it (active: `FIXED_NOW - 6h`, recent: `-10 d`, past: `-45 d`; `is_current=True` for the active ones). Seven records with simple square Polygon geometries: H_FIRE_LPFR (wildfire, active, high, about 45 km from LPFR, country PT), H_BURNT_LPFR (burnt_area, recent, about 30 km from LPFR), H_FLOOD_PT (flood, past, far from LPFR, PT), H_FLOOD_EKCH (flood, recent, medium, about 20 km from EKCH, DK), H_INSIDE_EKCH (wildfire, active, polygon containing the EKCH point), H_FIRE_ES (wildfire, active, Spain, more than 500 km from EKCH), H_OTHER (kind other, Point geometry, CZ). `build_store(tmp_path)` returns `HazardStore(path, now=lambda: FIXED_NOW)` and `empty_store(tmp_path)` a store on a missing path; `write_meta(tmp_path, ok: bool)` writes `hazards_meta.json` by hand. The `app` fixture calls `create_app(settings, hazard_store=store)`, so statuses never depend on the real date.

`tests/api/test_api_hazards.py`
- `test_hazards_requires_api_key`: 401 on list, geojson, id and context.
- `test_list_no_filter`: 7 ids as a set, `next_cursor` null, `distance_km` and `geometry` null on every item; the first item is an active, high-severity hazard (default order: status, then severity).
- `test_list_geometry_true`: `geometry=true` returns the GeoJSON dict on each item (proves `include_geometry` pass-through).
- `test_list_kind_status_repeat_and_comma`: `kind=wildfire&kind=flood` equals `kind=wildfire,flood`; `status=active` returns only the active ids.
- `test_list_near_sorted_with_distance`: `near=12.656,55.618&radius_km=50` has non-decreasing `distance_km`, H_INSIDE_EKCH first with `0.0`, H_FIRE_ES absent, H_FLOOD_EKCH present.
- `test_list_filters`: `country=PT` (lower-case input accepted), `bbox=…`, `since=<ISO>` (compared with the fixture's known `ref_at`: a `since` between the recent and active `ref_at` keeps only the active ones; `observed_at` is not used) each give the expected ids; `near` plus `bbox` is ANDed.
- `test_list_pagination`: `limit=3` plus following `next_cursor` until null yields all 7 with no duplicates (ids only).
- `test_list_param_errors`: `foo=1` gives 422 `unknown_parameter`; `kind=fire`, `status=old`, `near=abc`, `near=200,10`, `bbox=1,2,3`, `bbox=1,1,1,2` give 422 `invalid_parameter`; `radius_km=0`, `radius_km=501`, `limit=0`, `limit=501`, `since=abc` give 422 with NO `code`; a bad `cursor` gives 400 `invalid_cursor`.
- `test_get_hazard_with_geometry_and_404`: known id returns geometry and `distance_km` null; unknown id 404 `hazard_not_found`; `?limit=1` gives 422 `unknown_parameter`.
- `test_geojson_route_not_captured_by_id`: `/v1/hazards/geojson` returns `type == "FeatureCollection"`; each feature has `id`, non-null `geometry`, `properties.kind`, no `properties.geometry`; `?kind=flood` filters; `?cursor=x` and `?geometry=true` give 422 `unknown_parameter`; `limit=2` gives `truncated: true`.
- `test_context_has_hazards`: LPFR event: `hazards` ids are exactly {H_FIRE_LPFR, H_BURNT_LPFR}, active before recent, each `distance_km <= 50`, `geometry` null; EKCH event: H_INSIDE_EKCH first (distance 0), then H_FLOOD_EKCH; `radius_km=5` shrinks `responders` but not `hazards`.
- `test_context_hazards_cap_and_far_active_kept`: a store with 12 hazards within 50 km (11 past/recent near, 1 active at about 49 km) returns 10 items with the far active one first.
- `test_empty_store`: list, geojson (`features == []`, `truncated` false) and context (`hazards == []`) return 200; `/hazards/x` is 404.
- `test_reload_on_change`: rewrite the parquet between two requests; the second sees the new content.

`tests/api/test_api_hazards_mcp.py` (reuse `_factory`/`streamablehttp_client` from `test_api_facilities_mcp.py`; all calls of a test in one session)
- `test_mcp_lists_find_hazards`: the tool set equals the previous eight plus `find_hazards`.
- `test_find_hazards_by_airfield`, `_by_port`, `_by_near_string_and_list`, `_by_event_id`: exact key set `id,kind,status,name,severity,area_ha,country,distance_km,observed_at,source`, sorted by distance, `source` is a string.
- `test_find_hazards_filters`: `kind` list, `status`, `limit=1` respected.
- `test_find_hazards_errors`: zero locators, two locators, `limit=51`, `radius_km=0`, `radius_km=501`, `kind=bogus`, `status=old`, `near="abc"`, unknown airfield `ZZZZ`, unknown port, unknown event each give `isError` with the matching code prefix.
- `test_find_hazards_empty`: a far-away point gives one text block "no hazards match" and `structuredContent.result == []`.
- `test_get_event_context_equals_rest`: MCP dict equals the REST `/context` body including `hazards`.
- `test_explain_event_with_hazards_section`: golden literal of the full text; with both datasets loaded the order is responders, hazards, final line.
- `test_explain_event_inside_zone_and_more_line`: `inside the zone` for distance 0; 7 hazards near the event give 5 lines plus `- … and 2 more within 50 km`.
- `test_explain_event_ok_but_empty_snapshot_prints_none`: meta with an ok source and `last_ok_at`, zero rows: header plus `- none within 50 km`.
- `test_explain_all_sources_failed_is_not_loaded`: meta with only failed sources (`last_ok_at` null), no rows: no "Nearby hazards" in the text.
- `test_explain_event_no_snapshot_unchanged`: the existing `GOLDEN_EXPLAIN` literal in `tests/api/test_api_mcp_golden.py` passes unmodified with a missing hazards file (that file is NOT edited).
- `test_explain_vessel_event_section_order`: a maritime event keeps the AIS caveat as `lines[-2]` with the hazards section above it.

Final check (T36a): `pytest tests/api -q`, then the full suite; report counts.

---
# PART T36b: A2A
Depends on: T36a (`shared_views` helpers, `explain_event_text(hazards=)`) and T35a.

## Files (T36b)
- modify: `src/seclayer/a2a_agent/parser.py`, `src/seclayer/a2a_agent/executor.py`, `src/seclayer/a2a_agent/card.py`
- create (tests): `tests/a2a/test_a2a_parser_hazards.py`, `tests/a2a/test_a2a_hazards.py`
- modify (tests, minimal): `tests/a2a/conftest.py` (`_build(settings, facility_store=None, hazard_store=None, **mount_kw)`, both forwarded explicitly to `create_app`; default behaviour unchanged). The new fixture helper is imported from `tests/api/hazards_fixture.py` by the same `sys.path` trick as `test_a2a_facilities.py`.
- do NOT touch: everything listed in T36a's do-not-touch list, and `src/seclayer/api/**` (T36a owns it).

## Behaviour (T36b)

**Card:** add `_skill("find_hazards", "Find nearby hazards", "Fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near an airfield, port, point or event. Not an official warning.", ["hazards near LPFR", "fires near FIHEL", "floods near EKCH", '{"skill":"find_hazards","airfield":"LPFR","kind":"wildfire","limit":5}'], tags=["hazards","fire","flood","air","maritime"])`, after `find_facilities`, before `status`; always listed. No existing test asserts card skill-id or count equality (`test_a2a_auth_card` uses `<=`).

**Parser (parser.py):**
- `Skill` and `_SKILLS` gain `"find_hazards"`. `SkillRequest` gains `statuses: tuple[str, ...] | None = None`; existing `kinds`, `near`, `airfield`, `port`, `event_id`, `radius_km`, `limit` are reused (`kinds` holds hazard kinds; the parser always sets `radius_km=50.0` and `limit=10` when absent; radius `(0, 500]`, limit 1..50). Exactly one of `near`, `airfield`, `port`, `event_id`.
- EXAMPLES: insert `"hazards near LPFR"`, `"fires near FIHEL"`, `"floods near EKCH"` before `"events at port FIHEL last 24h"` (keeps `EXAMPLES[:3]` and `EXAMPLES[-3:]` valid, as in T29).
- **Text grammar** (case-insensitive; optional leading `find`/`show`/`list` skipped; checked in the same early block as facilities, BEFORE the verb dispatch):
  ```
  hazard_request := ["active"] HAZ_WORD ("near"|"at"|"around") SITE [("within"|"radius") N ["km"]] ["limit" N]
                  | ["active"] HAZ_WORD "for" EVENT_ID [("within"|"radius") N ["km"]] ["limit" N]
  HAZ_WORD := hazard | hazards                 -> kinds None (all kinds)
            | fires | wildfire | wildfires     -> ("wildfire", "burnt_area")
            | flood | floods                   -> ("flood",)
  ```
  `SITE` is the facilities SITE, parsed by the existing `_fac_site`. `active` sets `statuses=("active",)`; the text cannot express `recent`/`past` (data form only). The singular `fire` keeps meaning fire stations (T29); only `fires` is a hazard word. Radius NeedInput text: "the radius must be greater than 0 and at most 500 km."
  Refactor: extract the `within/radius/limit` tail loop of `_parse_facility_text` into `_parse_tail(tokens, i, default_radius, max_radius) -> (radius, limit, i)` used by both; extract the locator block of `_parse_facility_data` into `_parse_locator(data) -> dict`. Facility behaviour and messages stay byte-identical (every T29 parser test passes unchanged); this refactor is the riskiest part, so run the T29 parser tests after it before adding hazards.
- **Data form:** `{"skill": "find_hazards", "near"|"airfield"|"port"|"event_id": …, "kind": "wildfire" | [...], "status": "active" | [...], "radius_km": 100, "limit": 5}`. Allowed keys exactly `skill, near, airfield, port, event_id, kind, status, radius_km, limit`; anything else (incl. `filter`, `id`) is NeedInput with that key list. Dispatched BEFORE the generic `allowed` check, like `find_facilities`. `kind`/`status`: string (comma-separated allowed) or list of strings, each valid (lower-cased), else NeedInput. Locator, `radius_km` (number, not bool, `(0, 500]`) and `limit` (whole number 1..50, not bool) as in T29. NeedInput skill lists gain `find_hazards`.

**Executor (executor.py):** new branch `elif req.skill == "find_hazards": await self._find_hazards(updater, req)`:
- In `asyncio.to_thread`: `resolve_locator(...)` (a ValueError becomes `updater.failed` with `"<code>: <message>"`), `get_hazard_store`, `store.query(HazardQuery(kinds=list(req.kinds) if req.kinds else None, statuses=list(req.statuses) if req.statuses else None, near=centre, radius_km=req.radius_km, limit=req.limit))`.
- Artifact name `hazards`, parts `[text, data]`, then `complete()`. Data: `{"center": [lon,lat], "radius_km", "event_id": str|None, "count", "truncated": nxt is not None, "hazards": [compact_hazard_row...]}` (numbers return as floats, as for `find_facilities`).
- Text: `"<n> hazards within <r> km of <label>, nearest first:\n- <Kind label> (<status>[, <severity>]) <name>, <d> km (or "inside the zone"), observed <minute Z>"`, or `"no hazards within <r> km"`. `<label>` is the airfield, port, event id, or `lon,lat`.
- The `explain_event` branch adds the hazards computation to its `explain_work` (same thread call) as described under T36a. Other branches unchanged. An empty store completes with the "no hazards" text.

## Tests (T36b)
`tests/a2a/test_a2a_parser_hazards.py` (pure; helpers as in `test_a2a_parser_facilities.py`)
- `hazards near LPFR`, `Hazards near lpfr`, `find hazards near LPFR`, `fires near FIHEL`, `wildfires near EKCH`, `floods near EKCH`, `flood at EKCH`, `hazards near 14.26,50.10`, `active fires near FIHEL`: expected `kinds`, `statuses`, locator, `radius_km=50.0`, `limit=10`.
- `fires near FIHEL within 100km`, `... within 100 km`, `... radius 100.5` parse; `within 0`, `within 501`, `within abc` are NeedInput; `hazards near LPFR limit 5` gives `limit=5`; `limit 51` NeedInput; `hazards for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC` sets `event_id`; `hazards for evt_bad` NeedInput; `hazards near XY` and bare `hazards near` NeedInput with EXAMPLES.
- Data forms: airfield with kind and limit; `near` as list and string; `kind` as comma string and list; `status`; errors: two locators, no locator, unknown key (`filter`, `id`) with the hazards key list in the message, `limit` 51, `radius_km` 0 and 501, bool `limit`, `kind="x"`, `status="old"`.
- Regression: `fire near EKCH` and `fire stations near EKCH` still give `find_facilities`; `find events at EKCH` still `query_events`; `emergency fire near X` still NeedInput; every pre-existing parser test (`test_a2a_parser.py`, `test_a2a_parser_facilities.py`) passes unchanged.

`tests/a2a/test_a2a_hazards.py` (reuse `run_a2a`, `_msg`, `final_task`, `artifact_dicts`; apps via `build_a2a_app(settings, hazard_store=store)`)
- `test_card_lists_find_hazards_skill`: id, tags `["hazards","fire","flood","air","maritime"]`, listed with and without watch enabled.
- `test_fires_near_airfield_text`: completed task, artifact name `hazards`, `parts[0].text` starts with the count line, `parts[1].data["hazards"][0]["kind"]` in the requested kinds, distances ascending.
- `test_floods_near_port_text`, `test_find_by_data_part_near`, `test_hazards_for_event`.
- `test_find_unknown_airfield_fails` (`airfield_not_found`), `test_find_unknown_event_fails` (`event_not_found`).
- `test_find_empty_store_completes`: text "no hazards within 50 km".
- `test_explain_event_over_a2a_has_hazards_section` and `test_explain_event_over_a2a_golden_unchanged_without_hazard_file` (existing `GOLDEN_EXPLAIN` literal from `test_a2a_oneshot.py`, unmodified).
- Regression: `test_a2a_oneshot`, `test_a2a_status`, `test_a2a_watch`, `test_a2a_push`, `test_a2a_auth_card`, `test_a2a_facilities` pass untouched.

Final check (T36b): `pytest tests/a2a -q`, then the full suite; report counts.

---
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
- Missing parquet: `/hazards` gives `{items: [], next_cursor: null}`, geojson an empty FeatureCollection, `/hazards/{id}` 404 `hazard_not_found`, `/context` gives `hazards: []`, MCP "no hazards match", A2A "no hazards within N km", explain byte-identical to today. A parquet or meta that changes on disk is picked up on the next request via `reload_if_changed()`.
- REST 422 `unknown_parameter` for unknown params. 422 `invalid_parameter` (has `code`): bad `kind`, `status`, `bbox` (incl. `1,1,1,2`), `near`. Native FastAPI 422 (no `code`): `radius_km`, `limit`, `since`, `geometry`. 400 `invalid_cursor` only from `store.query()`. 401/503 from `require_api_key`. 404 `hazard_not_found`, `event_not_found`.
- A first fetch where every source failed writes meta only with no successful source: `retrieved_at` is null, so explain omits the section (not "loaded").
- Past or stale hazards are returned (they carry `status`); filtering is the caller's choice. The context lists active first so a stale burnt area does not push out a live fire.
- Thread safety: store calls run in the threadpool (REST plain `def`) or `asyncio.to_thread` (MCP, A2A).
- Implementer greps `tests/` for assertions on the exact key set of the `/context` body before editing; the existing T29 tests only assert `responders`.

## Out of scope
- Anything in `src/seclayer/hazards/` (T35). The alerts board layer, event detail list, LifeGuard changes (T37). Dev console tabs.
- A REST `/v1/hazards/coverage`, an MCP `get_hazard`, a `hazard_radius_km` parameter on `/context`, hazards inside the Event, webhooks or A2A `watch`, routing around hazards, any warning semantics.
- EFFIS North Africa rows (DZ, TN) are kept with their `country` (T35 open point 3); no Europe filter here.

## Open questions
1. If T35 changes names after this revision (`coverage()` keys, `FIXED_NOW`, meta file keys), adapt the glue only; the reviewer should re-read T35 once more before approving.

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

### Revision 1 (writer, after review)
1. `since` is `ref_at` (latest activity time) in the T35 interface, REST text, OpenAPI description and `test_list_filters` (asserted via fixture `ref_at`).
2. Fixtures use T35's `make_hazard` (`HazardRecord`, overrides incl. `ref_at`/`is_current`), `FIXED_NOW`, `HazardStore(path, now=lambda: FIXED_NOW)` injected through `create_app(hazard_store=...)`; relative `ref_at` values fix the statuses.
3. Default order without `near` rewritten to T35's (status, severity, observed_at desc, id); id-set assertions plus one first-item test.
4. `include_geometry` pass-through: list route `query(q, include_geometry=geometry)`, geojson `True`, context/MCP/A2A default; `hazard_row(hit)` no longer takes a geometry argument.
5. `coverage()` shape corrected (nested `counts`); `retrieved_at` semantics stated; added `test_explain_all_sources_failed_is_not_loaded` and the ok-but-empty test.
6. `query_all`/`nearest` noted as unused; geojson uses `query` (limit 500, `truncated`).
7. `event_hazards` queries `limit=500`, sorts active first, then caps at 10; test with a far active hazard added.
8. `HAZARD_KINDS/STATUSES` come from `typing.get_args(Kind/Status)`; `name` is non-null (`unnamed` kept only as a fallback).
9. Both MCP tool-set equality tests (`test_api_mcp.py:37`, `test_api_facilities_mcp.py:67`) now listed as changes; card tests need none.
10. Split into T36a (REST + context + MCP + explain, tests/api) and T36b (A2A, tests/a2a, depends on T36a), each with its own Files, Behaviour and Tests.
11. File ownership unchanged (no `status.py`, `live_runner.py`, `hazards/**`, alertsapp). 12. `EventContext.hazards` has a default.


### Round 2 (orchestrator)
APPROVE. Revision 1 resolves items 1–12; reconciled with approved T35.

## Deviations
T36a (implemented 29 Nov):
- Added one helper not in the spec: `shared_views.explain_hazards(store, event) -> {"retrieved_at", "items"} | None` (None when `hazards_loaded` is false); MCP uses it, T36b should too. The `get_hazard_store` / `event_hazards` / `hazards_loaded` / `hazard_lines` / `explain_event_text(event, context, hazards)` signatures are as specified.
- `params.build_hazard_query` imports `HAZARD_KINDS`/`HAZARD_STATUSES` from `shared_views` inside the function (same lazy-import style as `parse_lonlat`).
- `/v1/hazards/geojson` properties are `hazard_row` minus `geometry` (so they include `distance_km`, null without `near`).
- Fixture tests: the port test uses catalog ports PTLEI (Leixoes, near Porto) and PTFAO (Faro), the catalog fallback of `resolve_locator`; `test_explain_event_no_snapshot_unchanged` compares against the imported `GOLDEN_EXPLAIN` and `golden_event()` directly.

T36b (implemented 29 Nov):
- `_parse_locator(data, skill="find_facilities")` takes an optional skill name so the "needs exactly one of near, airfield, port, event_id" message stays byte-identical for facilities and names `find_hazards` for hazards (the spec signature had `data` only).
- `kind`/`status` data values are validated against `typing.get_args(Kind/Status)` imported from `seclayer.hazards` into the parser (no hard-coded copy); the parser stays pure (no I/O).
- The executor imports the private `_HAZARD_LABEL` from `shared_views` for the A2A text lines (no public label helper exists); the A2A text for a status with severity reads `(active, high)` without a colon, as in the spec.
- Tests: `test_a2a_hazards.py` has extra cases (active filter with "inside the zone", limit truncation, ok-but-empty snapshot in explain); the port test uses catalog port PTLEI.
