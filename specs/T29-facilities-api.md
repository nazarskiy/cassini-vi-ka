# T29 Facilities exposure (REST, event context, MCP, explain_event, A2A)
Status: approved
Brief: Serve the facilities dataset (hospitals, police, fire stations) and per-event nearby responders through REST, MCP, explain_event text and the A2A agent, exactly as CLAUDE.md §4.6 says; the event schema does not change.

## Goal
T28 builds `data/facilities.parquet` and `FacilityStore` (`src/seclayer/facilities/`). T29 only reads that store and exposes it:
- REST `GET /v1/facilities`, `/v1/facilities/{id}`, `/v1/facilities/coverage`, `GET /v1/events/{id}/context`;
- MCP tools `find_facilities` and `get_event_context`;
- a "Nearby responders" section in the `explain_event` text (shared by MCP and A2A);
- A2A skill `find_facilities` with new text phrases.

Context is computed on read. Nothing is written, nothing is added to `Event`, and Overpass is never called here.

## Files
- create: `src/seclayer/api/routes_facilities.py`
- modify: `src/seclayer/api/app.py`, `src/seclayer/api/shared_views.py`, `src/seclayer/api/mcp_server.py`, `src/seclayer/api/schemas.py`, `src/seclayer/api/params.py`
- modify: `src/seclayer/a2a_agent/parser.py`, `src/seclayer/a2a_agent/executor.py`, `src/seclayer/a2a_agent/card.py`
- create (tests): `tests/api/test_api_facilities.py`, `tests/api/test_api_facilities_mcp.py`, `tests/api/facilities_fixture.py`, `tests/a2a/test_a2a_facilities.py`, `tests/a2a/test_a2a_parser_facilities.py`
- modify (tests, minimal): `tests/api/test_api_mcp.py` (tool-name set in `test_mcp_protocol_and_tools`, line 37), `tests/a2a/conftest.py` (`_build(settings, facility_store=None, **mount_kw)`: the new kwarg is named explicitly so it is not passed to `mount_a2a`, and is forwarded to `create_app(settings, facility_store=facility_store, extensions=...)`; default behaviour unchanged). `tests/api/conftest.py::build_app` already forwards `**kw`, so it is not edited. `test_a2a_status.py` and `test_a2a_auth_card.py` are not edited (both use `<=`).
- do NOT touch: `src/seclayer/facilities/**` (T28), `src/seclayer/api/routes.py`, `routes_sites.py`, `status.py`, the alerts app, the dev console, `pyproject.toml`.

## Interfaces

### Imports (binding, from T28)
```python
from seclayer.facilities.model import Facility, FacilityHit, FacilityQuery, Kind   # Kind = Literal["hospital","police","fire_station"]
from seclayer.facilities.store import FacilityStore
# FacilityQuery(kinds, country, bbox, near, radius_km=25, specialities, emergency, q, limit=100, cursor)
# store.get(id) -> Facility | None
# store.query(FacilityQuery) -> (list[FacilityHit], next_cursor | None)   # with near: sorted by distance, distance_km set
# store.nearest(point, radius_km=25, per_kind=3, kinds=None) -> dict[Kind, list[FacilityHit]]   # all kinds present; emergency hospitals first
# store.coverage() -> {"retrieved_at","regions","counts":{kind:{country:n}},"total"}
# store.reload_if_changed(); a missing parquet gives an empty store and never raises.
```
Types not pinned by T28 and assumed here (see Open questions): `FacilityQuery.bbox` is a 4-tuple `(minLon, minLat, maxLon, maxLat)`; `near` is `(lon, lat)`; `kinds` and `specialities` are lists (or None); a malformed `cursor` makes `store.query` raise `ValueError`.

### Wiring (app.py)
```python
def create_app(settings=None, *, baselines=None, extensions=(), site_registry=None,
               facility_store: FacilityStore | None = None) -> FastAPI:
    app.state.facility_store = facility_store if facility_store is not None else FacilityStore.from_settings(settings)
```
- `import seclayer.api.routes_facilities  # noqa: F401` goes with the other route-module imports, BEFORE `app.include_router(protected)`.
- Default path: `FacilityStore.from_settings(settings)` reads `settings.data_dir / "facilities.parquet"` (no new Settings field). Every existing test fixture builds `Settings(data_dir=tmp_path)`, so a real `data/facilities.parquet` is never read and "no dataset" tests see an empty store.
- Tests inject a store through `create_app(..., facility_store=store)`.
- Rounding rule: `distance_km` is rounded to 3 decimals by T28; `facility_row` and `compact_facility_row` pass it through unchanged (no re-rounding). Only the explain/A2A text formats it with `:.1f`.

### shared_views.py additions (used by REST, MCP, A2A, explain)
```python
RESPONDER_KINDS: tuple[str, ...] = ("hospital", "police", "fire_station")
DEFAULT_RADIUS_KM = 25.0
CONTEXT_PER_KIND = 3

def get_facility_store(state) -> FacilityStore:
    """state.facility_store after .reload_if_changed(). Called once per request/tool call; cheap (stat only)."""

def facility_row(hit: FacilityHit) -> dict:
    """Full JSON: hit.facility fields (model_dump(mode="json")) + "distance_km" (float | None). Flat, one level."""

def compact_facility_row(hit: FacilityHit) -> dict:
    """MCP/A2A compact row: id, kind, name, subtype, specialities, emergency, distance_km, city (address.city),
    phone, description. Missing values are null; no key is dropped."""

def event_point(event: Event) -> tuple[float, float]:
    """(lon, lat) from event.location.point (required on Event, never None)."""

def event_context(store: FacilityStore, event: Event, radius_km: float = DEFAULT_RADIUS_KM) -> dict:
    """{"event_id", "point": [lon,lat], "radius_km", "responders": {kind: [facility_row,...]}}   # exactly the §4.6 shape
    responders = {k: [facility_row(h) ...] for k, hits in store.nearest(point, radius_km, per_kind=3).items()}.
    An empty store gives three empty lists (store.nearest never raises)."""

def dataset_loaded(store: FacilityStore) -> bool:
    """store.coverage()["total"] > 0. Used by the explain_event callers."""

def resolve_locator(state, *, near=None, airfield=None, port=None, event_id=None) -> tuple[float, float]:
    """Exactly one of the four, else ValueError("invalid_location: give exactly one of near, airfield, port, event_id").
    near: "lon,lat" string (whitespace around the comma and the ends is allowed, e.g. "14.26, 50.10") or a list/tuple of exactly 2 numbers. Reject bool, non-numeric, NaN and infinity, and ranges outside lon -180..180 / lat -90..90, all with ValueError("invalid_near: ..."). REST `near` goes through the same `parse_lonlat`.
    airfield: seclayer.sites.lookup_airfield(icao) returns an Airfield dataclass with `.lat` and `.lon` (no `point`) -> (a.lon, a.lat); None -> ValueError("airfield_not_found: ...").
    port: state.site_registry.get_port(locode) returns a PortSite (`.lat`, `.lon`), else seclayer.sites.load_port_catalog().get(locode.strip().upper()) returns a CatalogPort (`.lat`, `.lon`); both -> (lon, lat); neither -> ValueError("port_not_found: ...").
    event_id: state.event_store.get(id); None -> ValueError("event_not_found: ..."); else `event.location.point` (already (lon, lat)).
    Codes are the part before the first ': ' (same convention as _baseline_series)."""

def explain_event_text(event: Event, context: dict | None = None) -> str:   # existing function, new optional arg
```

### schemas.py additions (OpenAPI only; responses go through `json_response`)
```python
class FacilityItem(Facility):            # Facility fields + distance_km
    distance_km: float | None = None
class FacilitiesPage(BaseModel):  items: list[FacilityItem]; next_cursor: str | None
class EventContext(BaseModel):
    event_id: str; point: tuple[float, float]; radius_km: float
    responders: dict[str, list[FacilityItem]]
class FacilityCoverage(BaseModel):  retrieved_at: str | None; regions: list; counts: dict[str, dict[str, int]]; total: int
```
Serialisation (decision): every route builds these Pydantic models and returns `json_response(model)`; `json_response` only accepts a BaseModel or a sequence of models, never a dict. So `FacilitiesPage(items=[FacilityItem.model_validate(facility_row(h)) ...], next_cursor=...)`, `EventContext(**event_context(...))`, `FacilityCoverage(**store.coverage())` (an empty store gives `retrieved_at` null, `regions` `[]`, `counts` `{}`, `total` 0), and a single facility is `FacilityItem.model_validate(facility_row(...))` (distance null). `point` serialises as a JSON list; nulls are kept. MCP/A2A use the dict helpers directly.

### params.py additions
```python
FACILITY_QUERY_PARAMS = frozenset({"kind","country","bbox","near","radius_km","speciality","emergency","q","limit","cursor"})
CONTEXT_QUERY_PARAMS = frozenset({"radius_km"})
FACILITY_DEFAULT_LIMIT = 100; FACILITY_MAX_LIMIT = 500; FACILITY_MAX_RADIUS_KM = 100.0
def parse_lonlat(value: str) -> tuple[float, float]       # "lon,lat"; ValueError("invalid_near: ...")
def build_facility_query(*, kind, country, bbox, near, radius_km, speciality, emergency, q, limit, cursor) -> FacilityQuery
```
`kind` and `speciality` are repeatable and comma-separated (`kind=hospital&kind=police` and `kind=hospital,police`), exactly like the EventFilter list params. Kinds are lower-cased and checked against `RESPONDER_KINDS`; specialities are lower-cased and trimmed.

## Behaviour

### REST (all under `protected`, so X-API-Key; routes are plain `def`)
Route registration order in `routes_facilities.py` (this order is the contract, because `/{facility_id}` would otherwise capture `coverage`):
1. `GET /facilities/coverage`
2. `GET /facilities`
3. `GET /facilities/{facility_id}`
4. `GET /events/{event_id}/context`

**`GET /v1/facilities`**, with `dependencies=[Depends(strict_query(FACILITY_QUERY_PARAMS))]`:
- `kind` (repeatable), `country` (ISO alpha-2, upper-cased), `bbox` (`minLon,minLat,maxLon,maxLat`, parsed as in §4.3 by reusing `EventFilter`'s bbox validator or an equivalent), `near=lon,lat`, `radius_km` (float, `0 < r <= 100`, default 25, used only with `near`; without `near` it is accepted and ignored), `speciality` (repeatable, any-match), `emergency` (bool; filters hospitals only: with `emergency=true` a police or fire station is excluded because the field is null for them, i.e. the store's rule; T29 passes it through and does not special-case kinds), `q` (name substring, case-insensitive, handled by the store), `limit` (1..500, default 100), `cursor`.
- Call `store = get_facility_store(request.app.state)`, then `items, nxt = store.query(FacilityQuery(...))`.
- Response `{items: [facility_row...], next_cursor}`. With `near` the items are in distance order and `distance_km` is a number; without `near` `distance_km` is `null` and the order is whatever the store defines.
- Combining `near` and `bbox` is allowed; the store ANDs them.

**`GET /v1/facilities/{facility_id}`**: `store.get(id)` or 404 `facility_not_found`. Returns the Facility with `distance_km: null`. No query parameters allowed (`strict_query(frozenset())`).

**`GET /v1/facilities/coverage`**: `store.coverage()` as is, `{retrieved_at, regions, counts, total}`. An empty store returns `{retrieved_at: null, regions: [], counts: {}, total: 0}`. No query parameters allowed.

**`GET /v1/events/{event_id}/context?radius_km=`**, with `strict_query(CONTEXT_QUERY_PARAMS)`:
- `radius_km` float, `0 < r <= 100`, default 25 (native FastAPI validation gives 422 outside it).
- 404 `event_not_found` for an unknown event (reuse `_event_or_404` from routes.py).
- Returns `event_context(store, event, radius_km)`, i.e. `{event_id, point, radius_km, responders: {hospital:[...], police:[...], fire_station:[...]}}`. All three keys are always present. At most 3 per kind; emergency hospitals first, then by distance (guaranteed by `store.nearest`). Every item carries `distance_km`.
- `Event.location.point` is required, so there is no "no point" case. An empty store gives three empty lists with 200.

### MCP (mcp_server.py, same registration style as `query_events`; read-only)
`find_facilities(kind=None, near=None, airfield=None, port=None, event_id=None, radius_km=25, speciality=None, emergency=None, limit=10)`
- `kind: list[str] | str | None` (comma-separated or list), `near: str | list[float] | None` (`"lon,lat"` or `[lon, lat]`), `speciality: list[str] | str | None`, `emergency: bool | None`.
- `limit` must be in 1..50, else `_tool_error("invalid_limit", "limit must be in 1..50")`. `radius_km` must satisfy `0 < r <= 100`, else `invalid_radius`. An unknown kind gives `invalid_kind` (message lists the three valid kinds).
- Resolve the centre with `resolve_locator`; a `ValueError("code: msg")` becomes `_tool_error(code, msg)`. Codes: `invalid_location`, `invalid_near`, `airfield_not_found`, `port_not_found`, `event_not_found`.
- Run `store.query(FacilityQuery(kinds, near=centre, radius_km, specialities, emergency, limit))`, sorted by distance.
- Return as `query_events` does: a `CallToolResult` with one `TextContent` per row (`json.dumps(compact_facility_row(h), separators=(",", ":"))`) and `structuredContent={"result": rows}`. An empty result returns a single text block `"no facilities match"` with `structuredContent={"result": []}`. `distance_km` is non-null in MCP rows.
- Tool docstring: "Find hospitals, police stations and fire stations near a point, airfield, port or event. OpenStreetMap data; no capacity or live availability."

`get_event_context(id: str) -> dict`: event lookup (`event_not_found` via `_tool_error`), returns `event_context(store, event, 25)`. The same dict as REST, with the default radius. `radius_km` is not exposed (kept simple; `find_facilities(event_id=…, radius_km=…)` covers it).

Both tools call `get_facility_store(app.state)` per call, and sync store work runs via `asyncio.to_thread`.

### explain_event "Nearby responders" section
Decision: `explain_event_text(event, context=None)` stays pure. The callers (MCP `explain_event`, A2A `explain_event`) compute `ctx = event_context(get_facility_store(state), event)` and pass it in only when `dataset_loaded(store)` is true. Otherwise they pass `None` and the text is byte-identical to today. This keeps the golden MCP and A2A literals unchanged for apps without a dataset.

Rendering when `context` is given (inserted after the Evidence lines and BEFORE the maritime AIS caveat and the final attribution line, so the existing `lines[-1]` / `lines[-2]` assertions still hold):
```
Nearby responders (OpenStreetMap, within 25 km of the event point; no live availability or capacity):
- Hospital: <name>, <d> km (emergency; <spec1>, <spec2>; tel <phone>)
- Hospital: ...
- Police: <name>, <d> km (<subtype>; tel <phone>)
- Fire station: <name>, <d> km (<subtype>)
```
- At most 3 lines per kind, in the order of `responders[kind]`. Kinds in the order hospital, police, fire_station.
- `<d>` has one decimal. The parenthesis lists only the parts that exist, joined with `"; "`: `emergency` if true, then up to 3 specialities joined with `", "`, `tel <phone>` if present; for police and fire stations the `subtype` instead of emergency/specialities. A hospital with no extra data prints no parentheses. An empty `name` prints `unnamed <kind label>`.
- A kind with no results prints `- Police: none within 25 km` (radius taken from `context["radius_km"]`, formatted `:g`).
- Last line of the section when any hospital specialities are inferred: not added (not in scope; the facility JSON carries `speciality_source`).
- If all three kinds are empty the header is followed by the three "none within" lines (it still prints, because the dataset is loaded and that is information).

### A2A

**Card (card.py):** add `_skill("find_facilities", "Find nearby responders", "Hospitals, police stations and fire stations near an airfield, port, point or event (OpenStreetMap). Without a kind it returns the nearest 3 of each kind.", examples, tags=["facilities","responders","air","maritime"])`, placed before `status` (after `watch`). Examples: `"hospitals near LKPR"`, `"police near FIHEL"`, `"responders for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"`, `'{"skill":"find_facilities","airfield":"LKPR","kind":"hospital","limit":5}'`. Always listed (it does not depend on `watch_enabled`).

**Parser (parser.py):**
- `Skill` gains `"find_facilities"`. `SkillRequest` gains optional fields (defaults keep every existing construction valid): `kinds: tuple[str, ...] | None = None`, `near: tuple[float, float] | None = None`, `airfield: str | None = None`, `port: str | None = None`, `radius_km: float = 25.0`, `speciality: tuple[str, ...] | None = None`, `emergency: bool | None = None`. The existing `event_id` and `limit` are reused (for this skill `limit` is 1..50, default 10; `limit` is ignored in grouped mode). Exactly one of `near`, `airfield`, `port`, `event_id` is set.
- EXAMPLES gains the four phrases above (the `EXAMPLES[:2]` and `EXAMPLES[2]` indices used in card.py stay valid because new examples are appended at the end).
- **Text grammar** (case-insensitive; first token decides). An optional leading `find`/`show`/`list` is skipped.
  ```
  facility_request := [emergency] KIND_WORD ("near"|"at"|"around") SITE [("within"|"radius") N ["km"]] ["limit" N]
                    | "responders" "for" EVENT_ID [("within"|"radius") N ["km"]]
                    | "responders" ("near"|"at"|"around") SITE [...]
  KIND_WORD := hospital | hospitals | police | fire | fire station | fire stations | firefighters
  SITE      := ICAO (4 alphanumerics) -> airfield (upper-cased)
             | LOCODE (2 letters + 3 alphanumerics, 5 chars) -> port (upper-cased)
             | "port" LOCODE | "airport"|"airfield" ICAO
             | "<lon>,<lat>" -> near
  ```
  - `fire` may be followed by `station`/`stations` (consumed). `responders` means all kinds (`kinds=None`, grouped mode, top 3 per kind). `emergency` before the kind word sets `emergency=True`.
  - `within 10km`, `within 10 km`, `within 10` and `radius 10` all give `radius_km=10`; it must satisfy `0 < r <= 100`, else NeedInput.
  - A 4-character token is an airfield, a 5-character token matching `_LOCODE_RE` is a port; anything else gives NeedInput `"'XYZ' is not a 4-letter ICAO code, a 5-character UN/LOCODE, or lon,lat"`. A bad event id gives the same NeedInput text as `explain`.
  - `emergency` is accepted only directly before the hospital kind word (`emergency hospitals near X`); before any other kind word or `responders` it is NeedInput; `emergency police ...` and `emergency fire ...` are NeedInput ("emergency applies to hospitals only"). The text grammar cannot express `speciality` (data form only). `within`/`radius` take a decimal number optionally glued to `km` (tokens `10`, `10.5`, `10km`, `10.5km`, or `10` followed by `km`); regex `^(\d+(?:\.\d+)?)(km)?$`. In grouped mode (`responders ...` or data form without `kind`) `limit` is accepted and ignored.
  - These phrases must be checked BEFORE the existing verb dispatch, because `find`/`show`/`list` are also query verbs: if the (verb-stripped) first word is a KIND_WORD or `responders`, take the facility path; otherwise keep today's behaviour unchanged (`find events ...` still works).
  - `kinds` values are canonical (`hospital`, `police`, `fire_station`).
- **Data form:** `{"skill": "find_facilities", "near": [lon,lat] | "lon,lat", "airfield": "LKPR", "port": "FIHEL", "event_id": "evt_…", "kind": "hospital" | ["hospital","police"], "radius_km": 10, "speciality": [...], "emergency": true, "limit": 5}`. Allowed keys are exactly those plus `skill`; any other key (including `filter`, `id`) is NeedInput with the facilities key list (`Allowed: skill, near, airfield, port, event_id, kind, radius_km, speciality, emergency, limit`). Exactly one locator, else NeedInput. Field rules: `kind` is a string (comma-separated allowed, e.g. `"hospital,police"`) or a list of strings, each one of `hospital|police|fire_station` (lower-cased), else NeedInput; `speciality` the same list-or-string form (any text); `emergency` must be a JSON bool, else NeedInput; `radius_km` a number, not a bool, in `(0, 100]`; `limit` a whole number 1..50 (not a bool); `airfield` must be 4 alphanumerics and `port` a LOCODE (upper-cased); `event_id` must match `EVENT_ID_RE`. When `limit` is absent the parser ALWAYS sets `limit=10` for this skill (the dataclass default of 50 must never leak). The existing `allowed = {"skill","filter","limit","id"}` check keeps applying to the other skills, so the `find_facilities` branch must be taken before it (the unknown-key rejection for `find_facilities` uses its own set). `"find_facilities"` is added to the skill list in the NeedInput messages.

**Executor (executor.py):** new branch `elif req.skill == "find_facilities"`:
- `centre`: `resolve_locator(state, near=..., airfield=..., port=..., event_id=...)` in `asyncio.to_thread`. A `ValueError` becomes `updater.failed` with a text part `"<code>: <message>"` (same style as `event_not_found: no event with id …`).
- Grouped mode (`req.kinds is None` and no speciality/emergency filter): `store.nearest(centre, req.radius_km, per_kind=3)`; data = `{"center": [lon,lat], "radius_km", "event_id": str|None, "responders": {kind: [facility_row...]}}` (same shape as the REST context, so `event_context` is reused when `event_id` is set).
- Kind mode: `store.query(FacilityQuery(kinds=list(req.kinds), near=centre, radius_km, specialities, emergency, limit=req.limit))`; data = `{"center", "radius_km", "count", "truncated": next_cursor is not None, "facilities": [compact_facility_row...]}`. If speciality or emergency is given without a kind, treat it as kind mode over all three kinds.
- Artifact name `facilities`, parts `[text summary, data]`, then `updater.complete()`.
- Text summary: grouped = the same per-kind lines as the explain section (reuse one shared renderer in shared_views, e.g. `responders_lines(context) -> list[str]`, used by both `explain_event_text` and the executor); kind mode = `"<n> facilities within <r> km of <centre label>, nearest first:\n- <name> (<kind>, <subtype>) <d> km[; emergency][; <specialities>]"`, or `"no facilities within <r> km"`. Data-part numbers come back as floats (protobuf Struct), as for `status`.
- The existing `explain_event` branch passes `context=ctx` as described under explain_event. `get_facility_store`, `dataset_loaded` and `event_context` (parquet reload is I/O) run inside the same `asyncio.to_thread` call as the event lookup, never on the event loop; the MCP `explain_event` and `get_event_context` do the same. The `watch` and `query_events` branches are unchanged. An empty store returns the normal "no facilities" outcome, not an error.

## Data examples
Request: `GET /v1/facilities?kind=hospital&near=14.26,50.10&radius_km=10&emergency=true&limit=2`
```json
{"items": [
  {"id": "osm-way-4455", "kind": "hospital", "name": "Nemocnice Na Homolce", "name_en": null,
   "point": [14.3712, 50.0745], "h3": "871e…ffffff", "country": "CZ",
   "address": {"street": "Roentgenova", "housenumber": "2", "postcode": "15030", "city": "Praha"},
   "operator": null, "operator_type": "public", "phone": "+420 257 271 111", "website": null, "email": null,
   "opening_hours": "24/7", "wikidata": "Q1963847", "subtype": "general",
   "specialities": ["trauma", "cardiology"], "speciality_source": "osm", "emergency": true, "beds": 800, "helipad": true,
   "description": "General hospital with emergency department and helipad.",
   "source": {"name": "OpenStreetMap", "license": "ODbL", "osm_id": "way/4455", "retrieved_at": "2026-11-28T10:00:00Z"},
   "distance_km": 8.4}],
 "next_cursor": "…"}
```
`GET /v1/events/evt_…/context` (EKCH event): `{"event_id": "evt_…", "point": [12.656, 55.618], "radius_km": 25.0, "responders": {"hospital": [{…, "distance_km": 6.1}, …(≤3)], "police": [], "fire_station": [{…, "distance_km": 3.2}]}}`.

MCP `find_facilities {"airfield":"LKPR","kind":"hospital","limit":2}` returns two text blocks, each like
`{"id":"osm-way-4455","kind":"hospital","name":"Nemocnice Na Homolce","subtype":"general","specialities":["trauma","cardiology"],"emergency":true,"distance_km":8.4,"city":"Praha","phone":"+420 257 271 111","description":"General hospital with emergency department and helipad."}`.

explain_event tail (with a dataset):
```
Evidence ev2: kind=coverage, …
Nearby responders (OpenStreetMap, within 25 km of the event point; no live availability or capacity):
- Hospital: Nemocnice Na Homolce, 8.4 km (emergency; trauma, cardiology; tel +420 257 271 111)
- Police: none within 25 km
- Fire station: HZS Praha, 3.2 km (professional)
Event evidence supports the stated detection and does not establish attribution or intent.
```
A2A text `fire stations near EKCH within 10km` parses to `SkillRequest(skill="find_facilities", kinds=("fire_station",), airfield="EKCH", radius_km=10.0, limit=10)`.

## Errors and edge cases
- REST: unknown query parameter gives 422 `unknown_parameter` (existing `strict_query` behaviour; this API uses 422, not 400, for bad parameters). Custom errors with a `code` (422 `invalid_parameter`, one-line message, no echo of the input): bad `kind`, `bbox`, `near` (via `parse_lonlat`; same rules as MCP). Native FastAPI 422s (body has no `code`, as in the existing events tests): `radius_km` (`gt=0, le=100`), `limit` (`ge=1, le=500`), `emergency` (declared `bool | None`, so `emergency=maybe` fails natively). `speciality` has no failure mode (free text, lower-cased). A malformed `cursor` (store raises `ValueError`) gives 400 `invalid_cursor`, as for events. Missing/wrong key gives the existing 401/503 from `require_api_key`. Unknown id gives 404 `facility_not_found`; unknown event gives 404 `event_not_found`.
- Error bodies use `err()`: `detail={"code","message"}`.
- Missing parquet: `/v1/facilities` returns `{items: [], next_cursor: null}`, `/coverage` returns total 0, `/context` returns empty lists; none of it raises. A parquet that changes on disk is picked up at the next request via `reload_if_changed()`.
- `/v1/facilities/coverage` is never treated as an id (route order above; test pins it).
- MCP: all failures are `ToolError` via `_tool_error(code, message)`; more than one or zero locators gives `invalid_location`. `near` given as a list needs exactly 2 numbers.
- A site (airfield/port) known only from the catalog but not monitored is accepted by `find_facilities` (it only needs a point); the dataset may then be empty around it, which is reported as "no facilities match".
- A2A: unparsable phrases give `input-required` with the EXAMPLES list. A `watch` or `query_events` request is never affected by the new words.
- Thread safety: store calls happen in the threadpool (REST plain `def`) or `asyncio.to_thread` (MCP, A2A).

## Tests
All offline. `tests/api/facilities_fixture.py` builds a small store in `tmp_path`: about 8 facilities (3 hospitals around EKCH with one non-emergency and one with specialities, 2 police, 2 fire stations, 1 hospital in LKPR's area), writes the parquet the way T28's builder/writer expects (use T28's helper `seclayer.facilities.testing.write_facilities_parquet(path, facilities)`), and returns `FacilityStore(path)`. The `app` fixture used by these tests calls `create_app(settings, facility_store=store)`; tests that need an empty store pass a store on a missing path.

`tests/api/test_api_facilities.py`
- `test_facilities_requires_api_key`: no key gives 401 on all four routes.
- `test_list_no_filter_returns_all_default_limit`: 8 items, `next_cursor` null, `distance_km` null on every item.
- `test_list_kind_repeat_and_comma`: `kind=hospital&kind=police` and `kind=hospital,police` give identical id sets.
- `test_list_near_sorted_with_distance`: `near=12.656,55.618&radius_km=10` gives non-decreasing numeric `distance_km`, and facilities beyond 10 km are absent.
- `test_list_flat_shape`: an item has the Facility keys plus `distance_km` at the same level (no nested `facility`).
- `test_list_filters`: `country=CZ`, `speciality=trauma`, `emergency=true`, `q=nemocnice` (case-insensitive), `bbox=…` each return the expected ids; `near`+`bbox` is ANDed.
- `test_list_pagination`: `limit=3` plus following `next_cursor` until null yields all 8 with no duplicates.
- `test_list_param_errors`: `foo=1` gives 422 `unknown_parameter`; `kind=hospitall`, `near=abc`, `near=200,10`, `near=14,NaN`, `bbox=1,2,3` give 422 with `code == "invalid_parameter"`; `radius_km=0`, `radius_km=101`, `limit=0`, `limit=501`, `emergency=maybe` give 422 with NO `code` (native); a malformed `cursor` gives 400 `invalid_cursor`. `near=14.26, 50.10` (space, URL-encoded) is accepted.
- `test_get_facility_rejects_params`: `/v1/facilities/<id>?limit=1` gives 422 `unknown_parameter`.
- `test_get_facility_and_404`: known id returns the facility with `distance_km` null; unknown id gives 404 `facility_not_found`.
- `test_coverage_route_not_captured_by_id`: `/v1/facilities/coverage` returns `counts` and `total` (not 404); counts match the fixture per kind and country; `?x=1` gives 422.
- `test_context_ok`: event at EKCH gives three keys, at most 3 per kind, emergency hospitals first, all items have `distance_km <= 25`.
- `test_context_radius_param`: `radius_km=5` shrinks the result; `radius_km=101` gives 422; `?foo=1` gives 422.
- `test_context_unknown_event_404`.
- `test_empty_store`: list, coverage (`total` 0) and context (three empty lists) all return 200.
- `test_reload_on_change`: rewrite the parquet between two requests; the second sees the new content.

`tests/api/test_api_facilities_mcp.py` (reuse the `_factory`/`streamablehttp_client` pattern from `test_api_mcp_golden.py`)
- `test_mcp_lists_new_tools`: tool set is the previous six plus `find_facilities`, `get_event_context`.
- `test_find_facilities_by_airfield`, `_by_port` (monitored seed port, e.g. FIHEL, plus a catalog-only port), `_by_near_string_and_list`, `_by_event_id`: rows are compact (exact key set `id,kind,name,subtype,specialities,emergency,distance_km,city,phone,description`) and sorted by distance.
- `test_find_facilities_filters`: kind list, `speciality`, `emergency`, and `limit=2` respected.
- `test_find_facilities_errors`: zero locators, two locators, `limit=51`, `radius_km=0`, `kind=bogus`, `near=[1]`, `near="abc"` (`invalid_near`), an unknown airfield (`ZZZZ`), an unknown port, and an unknown event each give `isError` with the matching code prefix. No code is promised for SDK-level type errors (`radius_km="x"`, `kind=5`).
- `test_find_facilities_empty`: a far-away point gives the single text block "no facilities match" and an empty `structuredContent.result`.
- `test_get_event_context_equals_rest`: `structuredContent`/JSON equals the REST `/context` body for the same event (radius 25); unknown id gives `event_not_found`.
- `test_explain_event_with_dataset_has_responders_section`: golden literal of the full text, with the section before the final line.
- `test_explain_event_without_dataset_unchanged`: the existing `GOLDEN_EXPLAIN` literal in `tests/api/test_api_mcp_golden.py` still passes unmodified (the golden test itself is NOT edited); with an empty store the text has no "Nearby responders".
- `test_explain_event_all_empty_prints_none_within`: dataset loaded, event far from everything gives the header and three "none within 25 km" lines.
- `test_explain_vessel_event_section_order`: for a maritime event the AIS caveat is still `lines[-2]` and the responders section is above it (extends the `test_api_maritime.py` pattern in the new file; that file is not edited).

`tests/a2a/test_a2a_parser_facilities.py` (pure; same helpers as `test_a2a_parser.py`)
- `hospitals near LKPR`, `Hospital near lkpr`, `police near FIHEL`, `fire stations near EKCH`, `fire station near EKCH`, `fire near EKCH`, `find hospitals near LKPR`, `emergency hospitals near LKPR`: expected `kinds`, `airfield` or `port`, `radius_km=25`, `limit=10`.
- `hospitals near EKCH within 10km`, `... within 10 km`, `... radius 10`: `radius_km=10`. `within 0`, `within 101`, `within abc`: NeedInput.
- `responders for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC`: `event_id` set, `kinds=None`. `responders for evt_bad`: NeedInput. `responders near FIHEL`: port, grouped.
- `hospitals near 14.26,50.10` gives `near=(14.26, 50.10)`; `hospitals near XY` and `hospitals near` give NeedInput with EXAMPLES.
- Data forms: `{"skill":"find_facilities","airfield":"LKPR","kind":"hospital","limit":5}`, `near` as a list and as a string, `kind` as a list, `event_id` form; errors: two locators, no locator, unknown key, `limit` 51, `radius_km` 0, bool `limit`.
- `hospitals near LKPR limit 5` gives `limit=5`; `hospitals near LKPR` gives `limit=10` (not 50); `hospitals near EKCH within 10.5km` gives 10.5; `emergency hospitals near LKPR` sets `emergency=True`; `emergency police near X` and `emergency fire near X` are NeedInput; `responders near FIHEL limit 3` parses and `limit` is ignored by the executor (test in the a2a executor file).
- `{"skill":"find_facilities","filter":{}}` is NeedInput whose message contains the facilities key list (not the old `skill, filter, limit, id` list); data `kind="hospital,police"` gives two kinds; `kind="x"`, `emergency="yes"`, `radius_km=true`, `speciality=5` are NeedInput.
- Regression: `find events at EKCH` and `show events ...` still parse as `query_events`; every pre-existing parser test passes unchanged.

`tests/a2a/test_a2a_facilities.py` (reuse `run_a2a`, `_msg`, `final_task`, `artifact_dicts` from `test_a2a_oneshot.py`; build apps with `build_a2a_app(settings, facility_store=store)`)
- `test_card_lists_find_facilities_skill`: id present, tags `["facilities","responders","air","maritime"]`, listed with and without watch enabled, examples non-empty.
- `test_hospitals_near_airfield_text`: completed task, artifact name `facilities`, `parts[0].text` starts with the count line, `parts[1].data["facilities"][0]["kind"] == "hospital"`, distances ascending.
- `test_fire_stations_near_port_text` and `test_find_by_data_part_near`.
- `test_responders_for_event_grouped`: data has `responders` with all three kinds and ≤3 per kind, plus `event_id`; the text contains the same lines as the explain section.
- `test_find_unknown_airfield_fails`: task failed with `airfield_not_found` in the message. Unknown event: `event_not_found`.
- `test_responders_grouped_ignores_limit`: `responders near FIHEL limit 3` returns up to 3 per kind.
- `test_find_empty_store_completes`: completed, text "no facilities within 25 km".
- `test_explain_event_over_a2a_has_responders_section` (with dataset) and `test_explain_event_over_a2a_golden_unchanged_without_dataset` (the existing GOLDEN_EXPLAIN literal from `test_a2a_oneshot.py`, unmodified).
- `test_unparsable_facility_phrase_input_required`.
- Regression: the existing a2a suites (`test_a2a_oneshot`, `test_a2a_status`, `test_a2a_watch`, `test_a2a_push`, `test_a2a_auth_card`) pass untouched.

Existing tests that must change: only the MCP tool-name set in `tests/api/test_api_mcp.py::test_mcp_protocol_and_tools` (line 37) gains `find_facilities` and `get_event_context`. No golden explain/query literal changes, because the section is omitted when no dataset is loaded; this is deliberate, and tests above pin it.

Final check: `pytest tests/api tests/a2a -q`, then the full suite; report the counts.

## Out of scope
- Anything in `src/seclayer/facilities/` (model, parquet, builder, Overpass, runtime ring fetch): T28.
- The alerts app panel and the board map layer (§4.6 last bullet): a later task (T30). Also dev console tabs.
- Writing facilities through REST; MCP `coverage` tool; `get_event_context` radius argument; routing/travel time; capacity or live availability.
- Putting responders into the Event, into webhooks or into A2A `watch` artifacts.
- Changing the `/v1/status` payload.

## Open questions (for the orchestrator or the T28 spec)
1. T28 type details assumed here: bbox/near tuple order, list-typed `kinds`/`specialities`, and that a bad cursor raises `ValueError`. T28 should confirm, or the implementer adapts in the thin `build_facility_query`.
2. The fixture must write a parquet in T28's schema; ask T28 to ship a test helper (`make_facility(...)` and a writer) that T29 tests import.
3. Resolved: the context response keeps exactly the §4.6 shape (no `note`); `Event.location.point` is required.
4. Resolved: `radius_km` without `near` is ignored silently (documented in REST behaviour).
5. MCP `find_facilities(limit ≤ 50)` default is 10 here (the contract gives no default).

## Review
**Verdict: CHANGES** (reviewed against CLAUDE.md §4.6, current src/tests; T28 module does not exist yet, so only its stated interface was checked).

Blocking
1. `json_response(payload)` accepts only a BaseModel or a sequence of models; it iterates anything else. The spec says to serialise dicts (`event_context(...)` returns a dict, `store.coverage()` is "as is", `{items: [facility_row...], next_cursor}` is a dict) "with `json_response`". That would crash. Say explicitly: build `FacilitiesPage`/`EventContext`/`FacilityCoverage` models and pass those, or return `JSONResponse(dict)` directly. Note `point` must serialise as a JSON list and nulls must stay.
2. Test and behaviour contradiction on 422 bodies. `test_list_param_errors` expects every case, including `radius_km=0/101`, `limit=0/501`, `emergency=maybe`, to carry a `code`. Native FastAPI 422 (`limit=0`, `limit=abc`) has no `code`; the existing tests assert `None` there (tests/api/test_api_events.py:149). `emergency: bool|None` as a Query param also fails natively. Either declare these as `str` and parse by hand into `invalid_parameter`, or assert `code` only for the custom cases. Pick one and write it down. `radius_km` is described both as "native" and as covered by `invalid_parameter`.
3. A2A test fixtures cannot inject a store. `tests/a2a/conftest.py::build_a2a_app` calls `create_app(settings, extensions=...)` with no `facility_store`, and that conftest is not in the allowed-file list. Add `tests/a2a/conftest.py` (a `facility_store` kwarg), or state that tests set `app.state.facility_store = store` after the build. Same check for `tests/api/conftest.py::build_app` (it forwards `**kw`, so it is fine). Also say which `Settings` field gives the default parquet path, since `FacilityStore.from_settings(settings)` must resolve under tmp `data_dir` in every existing test, or the golden "no dataset" tests could pick up a real `data/facilities.parquet`.
4. Wrong test name and line: the tool-name set sits in `tests/api/test_api_mcp.py::test_mcp_protocol_and_tools` (line 37), not `test_mcp_tools_list`. Fix, or the implementer will hunt for it.
5. `resolve_locator` details are not codable as written. `lookup_airfield` returns an `Airfield` dataclass (`lat`, `lon`, no `point`); `registry.get_port` returns `PortSite` (`lat`, `lon`); `load_port_catalog()` returns `CatalogPort` (`lat`, `lon`). State the mapping to `(lon, lat)`. Specify that `near` as a list rejects non-numeric, bool and NaN, and whether whitespace in `"lon, lat"` is allowed.
6. Parser data form under-specified. `kind` as a comma string (`"hospital,police"`), unknown kinds, non-bool `emergency`, non-list `speciality`, `limit` default (10, not the dataclass default 50) and `radius_km` bool must each be a defined NeedInput or accepted. `SkillRequest.limit` default of 50 would leak into find_facilities if the parser forgets to set 10. Say "always set limit=10 for this skill when absent". Also `_parse_data` has the `allowed` check before the skill lookup, so the branch must read `data.get("skill") == "find_facilities"` first (spec says so; add a test that `{"skill":"find_facilities","filter":{}}` fails with the facilities key list, not the old list).

Non-blocking
7. Parser text: `emergency police near X` or `emergency fire ...` sets emergency on kinds that have no emergency field and would silently return nothing. Reject (NeedInput) or restrict `emergency` to hospitals. The text grammar has no way to give `speciality`; fine for the Contract phrases, but say so. `limit N` is in the grammar, yet no test covers it; add one. `within 10km` needs a defined tokenizer (the `10km` token has no space); add `within 10.5km` or say integers only. `responders near FIHEL` grouped mode with `limit` present: spec says ignored; add a test.
8. `explain_event` callers: the `explain_event` A2A branch currently runs `store.get` in a thread; also compute `event_context` and `dataset_loaded` in `asyncio.to_thread` (parquet reload is I/O). Spec says store work is threaded, but the explain branch code is not shown; one sentence suffices.
9. `event_context` docstring says `point: [lon,lat] | None`, while Behaviour says there is no None case, and `EventContext.point` is `tuple|None`. Make it non-optional (the Contract shows a point).
10. Coverage with `?x=1`: `strict_query(frozenset())` is correct. Add a test that `/v1/facilities/{id}` with `?limit=1` gives 422 too. Facility ids with `/`-free characters only; fine.
11. MCP: FastMCP validates argument types before the tool body, so `near=[1]` is a list of floats and reaches your check, but `radius_km="x"` or `kind=5` yields a generic SDK error, not a code. Fine; just do not promise a code for those in `test_find_facilities_errors`. Add `invalid_near` for `near="abc"` in the test list (the test lists `[1]` only).
12. `distance_km` rounding is unspecified (examples show 8.4). Say whether `facility_row` rounds (store may return raw floats); the explain text uses `:.1f` anyway. Pin one rule so golden literals are stable.
13. Files list: add `src/seclayer/a2a_agent/mount.py` only if needed (it is not); `README`/RUNBOOK not requested. OK. The list is disjoint from `src/seclayer/facilities/` and `src/alertsapp/`. `tests/a2a/test_a2a_status.py` and `test_a2a_auth_card.py` need no change (both use `<=`); remove them from the modify list to avoid churn.
14. Route ordering: correct as specified, and `/events/{event_id}/context` does not conflict with `/events/{event_id}`; routes.py is imported first in app.py, so add `routes_facilities` to the import block at app.py lines 19-23 (comment there explains why).

Checked OK: auth (all routes on `protected`), explain gating keeps `GOLDEN_EXPLAIN` literals unchanged, section placement keeps `lines[-2]`/`lines[-1]` assertions, parser verb-dispatch ordering keeps `find events at EKCH` working, MCP limits (<=50) and A2A card tags match §4.6, response shapes match §4.6 (`event_id, point, radius_km, responders`).


### Round 2 (reviewer)
**Verdict: APPROVE** (with three small nits the implementer can settle). All 14 round-1 issues are resolved in the spec body, not just in the Revision list: models plus `json_response(model)`; custom vs native 422 split in both Errors and tests; `tests/a2a/conftest.py` kwarg and default path via `data_dir`; test name; lat/lon mapping and `near` rules; data-form rules and `limit=10`; emergency/limit/km grammar; to_thread; non-optional `point`; `?limit=1` test; `invalid_near` test; rounding rule (matches T28: 3 decimals); file list; import block. Cross-check with T28 found no contradiction in shapes, order (kind, name, id; distance, id), `nearest` keys and emergency-first, or `from_settings` path.
Nits:
1. T28 review item 8: a pydantic `ValidationError` is a `ValueError` subclass, and T28 also raises `ValueError` for bbox min>=max. T29 says "store raises `ValueError` gives 400 `invalid_cursor`". State that `build_facility_query` runs OUTSIDE that try block, that its `ValidationError`/`ValueError` (including `bbox` with min==max, which `EventFilter`'s rule would accept) maps to 422 `invalid_parameter`, and only `store.query()` errors map to 400. Add `bbox=1,1,1,2` to the 422 list. For MCP/A2A, bbox is not exposed, so only the cursor-free path applies.
2. Open question 1 (and the Imports note "not pinned by T28") is now stale: T28 pins the tuple orders, list types and `ValueError("invalid_cursor")`. Mark it resolved. Also note T28 cursors can go invalid after a filter change or file reload, so `invalid_cursor` is a normal outcome.
3. The grammar line `"responders" ("near"|"at"|"around") SITE [...]` does not say that `limit N` is allowed there, yet a test parses `responders near FIHEL limit 3`. Write `["limit" N]` explicitly. Also, `emergency=true` combined with `speciality` in the data form for police/fire kinds is accepted and returns nothing (store rule); fine, but the "emergency applies to hospitals only" NeedInput exists only in text. Say that data form is intentionally permissive.

### Revision 1 (writer, after review)
1. Pydantic models plus `json_response(model)` for every REST route; dicts are never passed to `json_response` (Interfaces, schemas.py).
2. Custom errors carry `code` (bad kind, bbox, near, cursor); native 422s (`radius_km`, `limit`, `emergency`) do not; tests split accordingly.
3. `tests/a2a/conftest.py::build_a2a_app` gains `facility_store`; default path is `settings.data_dir/"facilities.parquet"` and all fixtures use `data_dir=tmp_path`, so no real dataset is read.
4. Test name corrected to `test_mcp_protocol_and_tools`.
5. `resolve_locator` maps `.lat`/`.lon` of Airfield, PortSite and CatalogPort to (lon, lat); `near` validation rules written out (whitespace allowed, bool/NaN/inf rejected).
6. Parser data form fully specified (kind forms, bool checks, limit always 10 when absent, facilities key list, `filter` key rejected with a test).
7. `emergency` police/fire is NeedInput in text; `emergency` filters hospitals only in REST/MCP (store rule); `limit N` and `within 10.5km` specified and tested; grouped mode ignores `limit` (tested).
8. Explain-path store work runs in `asyncio.to_thread`.
9. `point` is non-optional everywhere.
10. Test for `/v1/facilities/{id}?limit=1` added.
11. MCP SDK type errors carry no promised code; `invalid_near` for `"abc"` added.
12. `distance_km` rounded by T28 to 3 decimals, passed through unchanged; text uses `:.1f`.
13. Status/auth-card tests removed from the modify list.
14. `routes_facilities` is imported in the existing import block in app.py before `include_router`.

## Deviations
1. EXAMPLES order: the four new phrases are inserted before `events at port FIHEL last 24h` (not appended), because the existing `test_new_examples_parse` asserts `EXAMPLES[-3:]`; `EXAMPLES[:3]` is unchanged too.
2. `parse_lonlat` lives in `shared_views.py` (needed by `resolve_locator`); `params.parse_lonlat` is a thin wrapper to avoid a circular import. `params.build_facility_query` validates bbox itself (min < max, ranges) and raises ValueError; the REST route maps any ValueError/ValidationError from it to 422 `invalid_parameter`, and only `store.query()` ValueError to 400 `invalid_cursor`.
3. Extra shared helper `responders_lines(context)` in shared_views (used by explain text and the A2A grouped summary), as the spec suggested.
4. Test-only: `tests/a2a/test_a2a_facilities.py` imports `facilities_fixture` by adding `tests/api` to `sys.path` (no `__init__.py` in the test dirs). MCP tests run all calls of a test in one session (the SDK session manager runs once per app).
5. Alerts app calls verified against the routes: `GET /v1/events/{id}/context` and `GET /v1/facilities?bbox=...&kind=...&kind=...&limit=500` are accepted.
