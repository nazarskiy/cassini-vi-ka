# T19 Site registry, airfield + port catalogs, REST site endpoints
Status: done
Brief: Runtime-editable registry of monitored airfields and ports (`data/sites.json`), bundled catalogs (OurAirports, curated ports), and REST GET/POST/DELETE/catalog for both (CLAUDE.md §4.5, minus `/v1/status`, which is T24).

## Goal
The monitored set must change at runtime without a restart. T19 delivers the storage (`SiteRegistry`), the two catalogs, the REST surface, the app wiring and the proxy allowlist check. It does **not** make the live runner or detectors read the registry (that is T20); it only gives T20 a cheap `revision` and a static `lookup_airfield()`.

## Files
- create: `src/seclayer/sites.py` (registry, catalogs loader, `lookup_airfield`, `search_*`)
- create: `src/seclayer/api/routes_sites.py` (new router, airfields + ports)
- create: `src/seclayer/catalogs/__init__.py` (empty; makes the dir a package so hatch includes it)
- create: `src/seclayer/catalogs/airfields_catalog.csv` (generated, committed)
- create: `src/seclayer/catalogs/ports_catalog.csv` (curated, committed; table below)
- create: `scripts/build_airfield_catalog.py`
- create: `tests/test_sites.py`, `tests/api/test_api_sites.py`, `tests/scripts/test_build_airfield_catalog.py` (offline, tiny CSV fixture)
- modify: `src/seclayer/config.py` (two settings only)
- modify: `src/seclayer/api/app.py` (create registry; import the new routes module before `include_router`)
- modify: `src/seclayer/api/routes.py` **only**: delete the `list_airfields` route (and the now-unused `AirfieldOut` import if nothing else uses it), and change the airfield check in `_baseline_series`. Nothing else in that file.
- modify: `src/seclayer/api/schemas.py`: replace `AirfieldOut` with the new models below (T18 does not touch schemas.py; if `git status` shows it modified by someone else, add the new models at the end of the file and keep `AirfieldOut` as the new shape under the same name).
- modify: `tests/api/test_api_misc.py` (one assertion, see Tests), `tests/devconsole/test_proxy.py` (new cases)
- modify: `pyproject.toml` (package data, see Behaviour 9)
- do NOT touch: `models.py`, `store.py`, `filters.py`, `api/params.py`, `api/routes_subscriptions.py`, `api/mcp_server.py`, `api/shared_views.py`, `a2a_agent/`, `alertsapp/`, `airfields.py` (MONITORED stays as is), detectors, `live_runner.py`.
- `src/devconsole/proxy.py`: expected NO change. `ALLOWLIST["layer"]` already contains `v1(/.*)?` and the route accepts GET/POST/PUT/PATCH/DELETE/HEAD, so all new paths (including `v1/airfields/catalog`) pass. Add tests proving it; only edit the file if a test fails.

## Interfaces

### Config (`Settings`)
```python
max_airfields: Annotated[int, Field(ge=1, le=100)] = 25   # SECLAYER_MAX_AIRFIELDS
max_ports: Annotated[int, Field(ge=1, le=500)] = 50       # SECLAYER_MAX_PORTS
```

### `seclayer/sites.py`
```python
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from seclayer.airfields import Airfield          # existing frozen dataclass, unchanged

Source = Literal["seed", "catalog", "custom"]
DEFAULT_AIRFIELD_RADIUS_NM = 40.0
DEFAULT_PORT_RADIUS_NM = 12.0
AIRFIELD_RADIUS_RANGE = (5.0, 100.0)    # inclusive, nautical miles
PORT_RADIUS_RANGE = (1.0, 60.0)
SITES_VERSION = 1

@dataclass(frozen=True)
class AirfieldSite:
    icao: str; name: str; lat: float; lon: float; h3: str
    radius_nm: float; added_at: datetime; source: Source   # added_at tz-aware UTC
    def as_airfield(self) -> Airfield: ...    # elev_ft from lookup_airfield(icao) else 0

@dataclass(frozen=True)
class PortSite:
    locode: str; name: str; lat: float; lon: float; h3: str
    radius_nm: float; added_at: datetime; source: Source

@dataclass(frozen=True)
class CatalogAirfield:
    icao: str; name: str; country: str; lat: float; lon: float; elev_ft: int; type: str  # large_airport|medium_airport
@dataclass(frozen=True)
class CatalogPort:
    locode: str; name: str; country: str; lat: float; lon: float; radius_nm: float

class SiteRegistryError(Exception): ...
class SiteExists(SiteRegistryError): ...        # -> 409
class SiteNotFound(SiteRegistryError): ...      # -> 404
class CapReached(SiteRegistryError): ...        # -> 422
class SitesFileCorrupt(SiteRegistryError): ...  # -> 503 on writes (see Errors)

def load_airfield_catalog() -> dict[str, CatalogAirfield]   # functools.cache, keyed by ICAO, file order (sorted by icao)
def load_port_catalog() -> dict[str, CatalogPort]            # functools.cache
def lookup_airfield(icao: str) -> Airfield | None
    # case-insensitive, strips. MONITORED first, then the catalog (-> Airfield with h3 res 7,
    # lat/lon rounded to 4 decimals). Registry independent, pure, never raises.
def search_airfields(q: str | None, country: str | None, limit: int = 20) -> list[CatalogAirfield]
def search_ports(q: str | None, country: str | None, limit: int = 20) -> list[CatalogPort]

class SiteRegistry:
    def __init__(self, path: Path, *, max_airfields: int = 25, max_ports: int = 50,
                 now: Callable[[], datetime] = utcnow) -> None: ...   # loads or seeds (Behaviour 2)
    @classmethod
    def from_settings(cls, settings: Settings) -> "SiteRegistry":     # path = settings.data_dir / "sites.json"
    @property
    def revision(self) -> int          # in-memory int, starts at 0 on every process start, +1 per successful add/remove
    def list_airfields(self) -> list[AirfieldSite]   # insertion order
    def list_ports(self) -> list[PortSite]
    def get_airfield(self, icao: str) -> AirfieldSite | None
    def get_port(self, locode: str) -> PortSite | None
    def add_airfield(self, icao: str, *, name: str | None = None, point: tuple[float, float] | None = None,
                     radius_nm: float | None = None) -> AirfieldSite
    def add_port(self, locode: str, *, name: str | None = None, point: tuple[float, float] | None = None,
                 radius_nm: float | None = None) -> PortSite
    def remove_airfield(self, icao: str) -> None     # raises SiteNotFound
    def remove_port(self, locode: str) -> None
```
`point` is `(lon, lat)` everywhere in the public API (GeoJSON order); the dataclasses store `lat`, `lon` separately.

### Pydantic models (`api/schemas.py`)
```python
class AirfieldOut(BaseModel):  icao: str; name: str; point: tuple[float, float]; h3: str; radius_nm: float; added_at: UtcDatetime; source: Literal["seed","catalog","custom"]
class PortOut(BaseModel):      locode: str; name: str; point: tuple[float, float]; h3: str; radius_nm: float; added_at: UtcDatetime; source: Literal[...]
class AirfieldCatalogOut(BaseModel): icao: str; name: str; country: str; point: tuple[float, float]
class PortCatalogOut(BaseModel):     locode: str; name: str; country: str; point: tuple[float, float]
class AirfieldCreate(BaseModel):  # extra="forbid"
    icao: str; name: str | None = None; point: tuple[float, float] | None = None; radius_nm: float | None = None
class PortCreate(BaseModel):      # extra="forbid"
    locode: str; name: str | None = None; point: tuple[float, float] | None = None; radius_nm: float | None = None
```
Field validation (pydantic, so violations are native 422s from FastAPI): `icao` matches `^[A-Za-z]{4}$` (stored uppercased); `locode` matches `^[A-Za-z]{2}[A-Za-z0-9]{3}$` (stored uppercased); `name` 1..100 chars after strip, no control characters; `point` lon in [-180,180], lat in [-90,90], finite; `radius_nm`: finite; the range check is done once, in the registry (`add_*` raises `ValueError("invalid_radius")`, route maps to 422), not in the models.

### REST (router `routes_sites.py`, `protected`, prefix `/v1`, auth via the router's `require_api_key`)
Use the `protected` router and `json_response`/`err` already used by routes.py (`from seclayer.api.routes import protected, json_response`; `from seclayer.api.params import err`). Error body = `HTTPException(detail={"code","message"})` as `err()` produces.

| Method | Path | Success | Errors |
|---|---|---|---|
| GET | `/v1/airfields` | 200 `AirfieldOut[]` (registry order) | – |
| GET | `/v1/airfields/catalog?q=&country=&limit=` | 200 `AirfieldCatalogOut[]` | 422 `unknown_parameter`, native 422 on bad `limit` |
| GET | `/v1/airfields/{icao}` | 200 `AirfieldOut` | 404 `airfield_not_found` |
| POST | `/v1/airfields` | 201 `AirfieldOut` | 409 `airfield_exists`; 404 `airfield_not_in_catalog`; 422 `site_cap_reached`, `invalid_radius`, native 422 |
| DELETE | `/v1/airfields/{icao}` | 204, empty body | 404 `airfield_not_found` |
| GET/POST/DELETE | `/v1/ports`, `/v1/ports/catalog`, `/v1/ports/{locode}` | same, with `PortOut`, `PortCatalogOut`, codes `port_not_found`, `port_exists`, `port_not_in_catalog` | same |

**Route order matters:** declare `/airfields/catalog` and `/ports/catalog` BEFORE `/airfields/{icao}` and `/ports/{locode}`.
Query strictness: catalog routes use `strict_query(frozenset({"q","country","limit"}))`; the list routes take no params (`strict_query(frozenset())`).

## Behaviour

1. **Catalog files** are read with `importlib.resources.files("seclayer.catalogs")` (works from a wheel), `csv.DictReader`, utf-8. Loaders are `functools.cache`d; a missing or malformed catalog raises at first use (a bug, not a runtime condition).
   - `airfields_catalog.csv` header: `icao,name,country,lat,lon,elev_ft,type`. Sorted by `icao`. lat/lon rounded to 4 decimals, elev_ft integer.
   - `ports_catalog.csv` header: `locode,name,country,lat,lon,radius_nm`.

2. **Seed and load** (`SiteRegistry.__init__`), under the lock:
   - File absent -> seed: the 7 `MONITORED` airfields in dict order (`radius_nm` 40, `source "seed"`, `added_at` = now) plus the 8 seed ports in the order FIHEL, FIVUO, FIKTK, FIHMN, FISKV, EETLL, EEMUG, EESLM (from the ports catalog, `radius_nm` from the catalog, `source "seed"`); write the file; `revision = 0`. The data dir is created if missing (`mkdir(parents=True, exist_ok=True)`).
   - File present and valid -> load it. Validation uses Pydantic models `SitesFile{version: Literal[1], airfields: list[AirfieldRec], ports: list[PortRec]}` with `extra="forbid"`. `airfields` and `ports` are both required (an empty list is fine). Record required keys: airfield `icao,name,lat,lon,h3,radius_nm,added_at,source`; port the same with `locode`. Checks: `icao` `^[A-Z]{4}$` / `locode` `^[A-Z]{2}[A-Z0-9]{3}$` (uppercase exactly); `name` 1..100 chars; lat in [-90,90], lon in [-180,180], finite; `h3` is a valid H3 cell (`h3.is_valid_cell`) of resolution 7; `radius_nm` finite and inside the range of that kind (the constants below); `source` in seed|catalog|custom; `added_at` ISO 8601 and timezone-aware (converted to UTC; naive = invalid); no duplicate ids within a list. h3 is NOT required to equal the cell of lat/lon. A site count above the cap is tolerated on load (caps are enforced on add only).
   - File present but invalid (bad JSON, wrong `version`, a record failing validation, duplicates): **do not overwrite it and do not seed**. Copy it to `sites.json.corrupt` (overwriting a previous copy), log an ERROR with the reason, and start in **degraded read-only mode**: the registry serves the seed set in memory (same as a fresh seed) so reads and the live runner keep working, `self.corrupt = True`, and every `add_*`/`remove_*` raises `SitesFileCorrupt` until the operator fixes or deletes the file and restarts. Rationale: silently replacing a hand-edited file would lose the operator's data.
   - `version` greater than 1 is treated as corrupt (unknown future format). 

3. **Persistence** (every successful mutation, inside the lock): serialise the full state to `sites.json.tmp` (same dir), `flush` + `os.fsync`, copy the previous `sites.json` to `sites.json.bak` (`shutil.copy2`, if it exists), then `os.replace(tmp, path)`; only after the replace succeeds, swap in the new in-memory state and THEN bump `revision` (last step). If anything in the write raises, remove `sites.json.tmp` (ignore errors), leave state and revision unchanged, and propagate the exception (route -> 500). One `threading.Lock` guards all reads of lists and all mutations; list methods return fresh `list` copies of the immutable site records.

4. **Revision:** `revision` is a plain int read without the lock. T20 caches `revision` and re-reads `list_*` only when it changed. Readers must read `revision` BEFORE calling `list_*`: because the bump is the last step, a reader that sees revision N then lists sees at least the state of N, and at worst re-reads once more later. It is per-process, not persisted.

5. **add_airfield(icao, name, point, radius_nm)**, under the lock, in this order:
   1. `corrupt` -> `SitesFileCorrupt`.
   2. Normalise `icao` (strip, upper). Already present -> `SiteExists`.
   3. Resolve the record: if `point is None`: look up `icao` in the airfield catalog first, then in `MONITORED` (a seed airfield that was removed can be re-added); neither -> `SiteNotFound("airfield_not_in_catalog")`. `name` defaults to the catalog name, `source = "catalog"`. If `point` is given: custom; `name` is required (else `ValueError` -> 422 `name_required`); `source = "custom"`, even if the icao is in the catalog (the caller overrides the position). A catalog/MONITORED hit with `name` or `radius_nm` supplied but no `point` is still `source "catalog"` with those fields overridden.
   4. `radius_nm` default 40.0; range check as stated in the Interfaces (registry only).
   5. Cap: `len(airfields) >= max_airfields` -> `CapReached` (check AFTER 404/409 so those win; the order of precedence is 409, 404, 422-name/radius, 422-cap).
   6. `h3 = h3.latlng_to_cell(lat, lon, 7)`; lat/lon rounded to 4 decimals; `added_at = now()`; persist; return.
   `add_port` is identical with the port catalog, `DEFAULT_PORT_RADIUS_NM`/catalog `radius_nm` as default, and `PORT_RADIUS_RANGE`. For a catalog port with no `radius_nm` in the request use the catalog row's `radius_nm`.
   Removing a seed airfield is allowed.

6. **remove_*:** not present -> `SiteNotFound`; else persist without it, bump revision. Events, evidence and data are untouched.

7. **`lookup_airfield(icao)`** (for T20): MONITORED then catalog, never the registry. Catalog hit -> `Airfield(icao, name, round(lat,4), round(lon,4), elev_ft, h3 res 7)`. Returns `None` for unknown. T20 uses it to turn registry records (incl. custom ones, via `AirfieldSite.as_airfield()` which falls back to `elev_ft=0`) into `Airfield` objects. T19 itself calls it only in `_baseline_series`.

8. **Catalog search:** `q` stripped; if empty/None, no text filter. Match = case-insensitive: `icao.startswith(q)` OR `q in name.casefold()` (ports: `locode.startswith(q)` OR name substring). `country` = ISO2, case-insensitive exact match (invalid values simply match nothing). Ranking: code-prefix matches first, then name-substring-only matches; each group stable in catalog (code) order; then truncated to `limit`. `limit` default 20, `Query(20, ge=1, le=100)`. Catalog search does not hide already monitored sites. `point` in results is `[lon, lat]`.

9. **REST glue** (`routes_sites.py`):
   - Path params normalised with `.strip().upper()` before use (case-insensitive: `/v1/airfields/ekch`).
   - POST: parse body as `AirfieldCreate`/`PortCreate` (extra fields -> 422). Map exceptions: `SiteExists` -> `err(409, "airfield_exists"|"port_exists", ...)`; `SiteNotFound` from add -> `err(404, "airfield_not_in_catalog"|"port_not_in_catalog", "... not in the catalog; pass name and point to add a custom one")`; `CapReached` -> `err(422, "site_cap_reached", "at most N airfields can be monitored")`; `ValueError` from the registry -> `err(422, <code>, msg)` where code is `invalid_radius` or `name_required`; `SitesFileCorrupt` -> `err(503, "sites_file_corrupt", ...)`.
   - POST returns `201` with the stored site as `AirfieldOut`, plus header `Location: /v1/airfields/<ICAO>`.
   - DELETE returns `Response(status_code=204)`; a missing site is 404 `airfield_not_found`/`port_not_found`.
   - `request.app.state.site_registry` is the registry; routes are sync `def` (the registry is thread-safe; blocking file IO is brief).
   - Catalog items for the response: `AirfieldCatalogOut(icao, name, country, point=(lon, lat))`.

10. **App wiring** (`create_app`): add the keyword parameter `site_registry: SiteRegistry | None = None`; `app.state.site_registry = site_registry or SiteRegistry.from_settings(settings)` right after `event_store` (so T20's live runner can create one registry and share it with the app). Add a test `test_create_app_uses_injected_registry`; add `import seclayer.api.routes_sites  # noqa: F401` next to the existing `routes_subscriptions` import (BEFORE `include_router`, same reason as the comment there). The `GET /v1/airfields` that lives in `routes.py` is deleted; the new one replaces it (same path, now registry-backed).

11. **Baselines airfield check** (`routes._baseline_series`): replace `if icao not in MONITORED` with `if lookup_airfield(icao) is None` (accepts any MONITORED or catalog airfield, independent of whether it is currently in the registry, so the history of a removed airfield stays queryable). Message stays `unknown airfield: {icao}`, code `airfield_not_found`. Remove the `MONITORED` import from routes.py only if unused afterwards.

12. **`scripts/build_airfield_catalog.py`:** `python scripts/build_airfield_catalog.py [--src PATH_OR_URL] [--out src/seclayer/catalogs/airfields_catalog.csv]`. Default src `https://davidmegginson.github.io/ourairports-data/airports.csv` (about 12.8 MB; download with `httpx`, 60 s timeout; a local path is read directly, used by the test). Keep rows where all hold:
    - `iso_country` in `EU27 ∪ {IS, LI, NO, GB, CH}` (= AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH);
    - `type` in (`large_airport`, `medium_airport`);
    - `icao_code` (NOT `ident`) matches `^[A-Z]{4}$`: this drops military bases and strips that have only an `ident`.
    Output columns `icao` (= `icao_code`), `name` (verbatim), `country` (= `iso_country`), `lat` (`latitude_deg` 4 dp), `lon`, `elev_ft` (`int(float(elevation_ft))`, 0 if empty), `type`. Sorted by `icao`; `csv` module with `lineterminator="\n"`, utf-8, quoting minimal. Deterministic (same input -> identical bytes). Prints the row count. The implementer runs it once and commits the CSV. **Verified against the live file on 28 Nov 2026:** columns are `id,ident,type,name,latitude_deg,longitude_deg,elevation_ft,continent,iso_country,iso_region,municipality,scheduled_service,icao_code,iata_code,gps_code,local_code,home_link,wikipedia_link,keywords`; the filter above yields **754 rows** (230 large, 524 medium; 754 unique ICAOs; 0 with empty elevation); all 7 current MONITORED airfields are in it (EKCH, ENGM, EDDM, EBBR, EBLG, EYVI, LKPR) plus EFHK and EETN. Test expects 700 <= rows <= 900 (the upstream file changes), not the exact number.

13. **Ports catalog** (`ports_catalog.csv`): exactly these 17 rows, in this order. Coordinates are the approximate harbour centre (±0.01° tolerance in tests). FIPOR, FINLI, FIHMN were checked against Nominatim/OSM on 28 Nov; the rest are from memory, so the implementer must sanity-check each against OSM/Nominatim or UN/LOCODE and fix any that is more than 0.02° off or sits on land far from the water. `radius_nm` 12 for all.

    | locode | name | country | lat | lon |
    |---|---|---|---|---|
    | FIHEL | Helsinki | FI | 60.1675 | 24.9650 |
    | FIVUO | Vuosaari (Helsinki) | FI | 60.2100 | 25.1900 |
    | FIKTK | Kotka | FI | 60.4600 | 26.9500 |
    | FIHMN | Hamina | FI | 60.5400 | 27.1600 |
    | FISKV | Sköldvik (Porvoo) | FI | 60.3000 | 25.5500 |
    | FITKU | Turku | FI | 60.4350 | 22.2200 |
    | FINLI | Naantali | FI | 60.4600 | 22.0500 |
    | FIHKO | Hanko | FI | 59.8200 | 22.9700 |
    | FIRAU | Rauma | FI | 61.1300 | 21.4600 |
    | FIPOR | Pori (Tahkoluoto) | FI | 61.6300 | 21.4200 |
    | FIOUL | Oulu | FI | 65.0100 | 25.4000 |
    | FIMHQ | Mariehamn | FI | 60.1000 | 19.9300 |
    | EETLL | Tallinn | EE | 59.4470 | 24.7700 |
    | EEMUG | Muuga (Tallinn) | EE | 59.5000 | 24.9600 |
    | EEPLA | Paldiski | EE | 59.3300 | 24.0500 |
    | EESLM | Sillamäe | EE | 59.4000 | 27.7600 |
    | SESTO | Stockholm | SE | 59.3400 | 18.1000 |

    Seed ports = FIHEL, FIVUO, FIKTK, FIHMN, FISKV, EETLL, EEMUG, EESLM.

14. **Packaging:** the catalogs live in a real package `seclayer/catalogs/`, which the existing `packages = ["src/seclayer", ...]` entry already includes along with non-Python files (hatch includes all files under a listed package dir). Add no force-include; instead add a test that asserts `importlib.resources.files("seclayer.catalogs") / "airfields_catalog.csv"` is a file, and in the implementer's report confirm with `uv build --wheel` + `unzip -l dist/*.whl | grep catalog` that both CSVs are in the wheel (delete `dist/` afterwards). If they are not, add `"src/seclayer/catalogs" = "seclayer/catalogs"` to `[tool.hatch.build.targets.wheel.force-include]` (same style as the devconsole line).

## Data examples
`data/sites.json` after first start (abbreviated; `version` is the format version):
```json
{
  "version": 1,
  "airfields": [
    {"icao": "EKCH", "name": "Copenhagen Kastrup Airport", "lat": 55.6179, "lon": 12.656,
     "h3": "871f05818ffffff", "radius_nm": 40.0, "added_at": "2026-11-28T14:02:11Z", "source": "seed"}
  ],
  "ports": [
    {"locode": "FIHEL", "name": "Helsinki", "lat": 60.1675, "lon": 24.965,
     "h3": "<h3 res 7 of the point>", "radius_nm": 12.0, "added_at": "2026-11-28T14:02:11Z", "source": "seed"}
  ]
}
```
(Real file: 7 airfields, 8 ports.) Written with `json.dumps(..., indent=2, ensure_ascii=False)` plus trailing newline; `added_at` in `...Z` form.

POST a catalog airfield:
```
POST /v1/airfields   {"icao": "efhk"}
-> 201  Location: /v1/airfields/EFHK
{"icao":"EFHK","name":"Helsinki Vantaa Airport","point":[24.9633,60.3184],"h3":"<res7>",
 "radius_nm":40.0,"added_at":"2026-11-28T14:10:00Z","source":"catalog"}
```
(lat/lon come from the generated CSV, 4 dp; the values above are illustrative.)

POST a custom port:
```
POST /v1/ports   {"locode":"FIKOK","name":"Kokkola","point":[23.0,63.85],"radius_nm":10}
-> 201 {"locode":"FIKOK","name":"Kokkola","point":[23.0,63.85],"h3":"...","radius_nm":10.0,"added_at":"...Z","source":"custom"}
POST /v1/ports   {"locode":"FIHEL"}                -> 409 {"detail":{"code":"port_exists","message":"..."}}
POST /v1/ports   {"locode":"NOOSL"}                -> 404 {"detail":{"code":"port_not_in_catalog",...}}
POST /v1/airfields {"icao":"EFHK","radius_nm":500} -> 422 {"detail":{"code":"invalid_radius",...}}
DELETE /v1/airfields/ekch                          -> 204
GET /v1/airfields/catalog?q=hel&country=fi&limit=3 -> [{"icao":"EFHK","name":"Helsinki Vantaa Airport","country":"FI","point":[24.9633,60.3184]}, ...]
```
(`q=hel` matches icao prefix "HEL" (none) or name substring "hel": Helsinki, etc.)

## Errors and edge cases
- Auth: all new routes 401 `invalid_api_key` without/with a wrong key, 503 when no server key (same dependency as every `/v1` route). Catalog and `{id}` routes included.
- Unknown query parameters on `GET` list/catalog -> 422 `unknown_parameter`.
- `POST` with an invalid `icao` (`"EK"`, `"12AB"`), invalid locode, `point` out of range, empty name, extra fields, non-JSON -> native FastAPI 422.
- Custom POST without `name` -> 422 `name_required`. Custom POST for an existing site -> 409 (checked before anything else, including when the cap is full).
- Adding the 26th airfield / 51st port -> 422 `site_cap_reached`; DELETE one then POST works. Caps are read from Settings (tests override with `SECLAYER_MAX_AIRFIELDS=8`).
- Corrupt `sites.json`: server starts (degraded, seed in memory), GET works, POST/DELETE -> 503 `sites_file_corrupt`, file untouched, `sites.json.corrupt` written.
- Concurrency: two threads adding different airfields at once both succeed and both persist (lock); same airfield -> exactly one 201, one 409.
- `GET /v1/airfields/{icao}` for a catalog airfield that is not monitored -> 404 (it is not in the registry).
- DELETE does not remove events/data; there is no cascade.
- `ValueError` from the registry is only for `invalid_radius` / `name_required`; do not catch bare `ValueError` around other code.

## Tests
`tests/test_sites.py` (use `tmp_path`, injected `now`):
- `test_seed_on_first_start`: no file -> 7 airfields (EKCH..LKPR order, source seed, radius 40) and 8 ports (listed order, radius 12); file exists, `version == 1`; `revision == 0`.
- `test_persistence_round_trip`: add EFHK + port FIKOK custom, new `SiteRegistry(path)` -> same lists, `added_at` equal, no re-seed; `revision == 0` in the new instance.
- `test_revision_bumps_on_add_and_remove_only`: add -> 1, failed add (duplicate) -> unchanged, remove -> 2, failed remove -> 2.
- `test_cap_airfields_and_ports`: `max_airfields=8` -> one add ok, next `CapReached`; remove then add ok; ports with `max_ports=9`.
- `test_duplicate_is_409_even_when_cap_full` and error precedence (`SiteExists` > `SiteNotFound` > ValueError > `CapReached`).
- `test_add_airfield_catalog_vs_custom`: catalog source/name/point; custom needs name+point; radius bounds 5 and 100 accepted, 4.9 and 100.1 rejected; ports 1 and 60 accepted, 0.9 and 60.1 rejected; re-adding a removed seed airfield (EKCH, no point) works with source "catalog".
- `test_h3_is_res7_and_matches_point`.
- `test_remove_unknown_raises`; `test_remove_seed_allowed`.
- `test_atomic_write_keeps_bak`: second mutation creates `sites.json.bak` with the previous content; no `sites.json.tmp` left behind; a monkeypatched `os.replace` raising leaves memory, revision and file unchanged.
- `test_corrupt_file`: garbage JSON -> `.corrupt` copy exists, original bytes unchanged, `corrupt is True`, lists return the seed set, `add_airfield` raises `SitesFileCorrupt`; same for `"version": 2` and for a record missing `h3`.
- `test_thread_safety`: 8 threads add 8 distinct catalog airfields (cap 25) -> all present in memory and in a reloaded file.
- `test_airfield_catalog_loading_and_search`: 700 <= len <= 900; contains EKCH, EFHK, EETN; every `icao` matches `^[A-Z]{4}$`; `country` in the allowed set; lat 27..80, lon -32..45 (Canaries, Iceland, Svalbard within); `search_airfields("EF")` returns code-prefix matches first (the leading run all start with EF) followed by name-only matches, and a name-only match never precedes a prefix match; `search_airfields("helsinki")` contains EFHK; case-insensitive; `country="fi"` only FI; `limit` honoured; `q` no hit -> `[]`.
- `test_port_catalog`: 17 rows, the exact locodes from Behaviour 13, all radius 12, coordinates inside 59.0..65.5 lat and 18.0..28.0 lon, locodes unique, `search_ports("tal")` -> prefix matches first (none start with TAL), so EETLL (name "Tallinn") appears; `search_ports(country="EE")` -> 4 ports.
- `test_lookup_airfield`: `"ekch"` -> the MONITORED object (`is`), EFHK -> `Airfield` with res-7 h3, `"ZZZZ"` -> `None`, works with an empty registry (registry independent).
- `test_catalog_resource_in_package`: `importlib.resources.files("seclayer.catalogs")` has both CSVs.
- `test_settings_caps_env`: `SECLAYER_MAX_AIRFIELDS=7` -> `Settings().max_airfields == 7`; defaults 25 / 50; 0 is invalid.

`tests/api/test_api_sites.py` (use the existing `client` / `anon` fixtures and the `clean_env` autouse; `data_dir` is the tmp dir):
- `test_get_airfields_registry_backed`: 7 items, first item equals `{"icao":"EKCH","name":"Copenhagen Kastrup Airport","point":[12.656,55.6179],"h3":"871f05818ffffff","radius_nm":40.0,"added_at":<str ending Z>,"source":"seed"}` (compare keys, check `added_at` separately); `GET /v1/ports` -> 8 items with `locode` first FIHEL.
- `test_get_one_case_insensitive_and_404`.
- `test_post_catalog_airfield_201_location_and_persisted` (then GET list has 8 and `data/sites.json` contains EFHK), `test_post_custom_airfield`, `test_post_airfield_409`, `test_post_airfield_404_not_in_catalog_without_point`, `test_post_airfield_cap_422` (`SECLAYER_MAX_AIRFIELDS=7`, so the first add is already 422), `test_post_invalid_radius_422`, `test_post_validation_422` (parametrized: bad icao, extra field, point out of range, custom without name).
- same set for ports: `test_ports_post_catalog_custom_409_404_cap_radius`.
- `test_delete_204_then_404_and_list_shrinks`; delete is case-insensitive; events untouched (seed an event for EKCH, delete EKCH, `GET /v1/events` still returns it).
- `test_airfield_catalog_search`: `q=ef`, `country=fi`, `limit=2` -> 2 items, shape `{icao,name,country,point}`; `limit=0` and `limit=101` -> 422; `bogus=1` -> 422 `unknown_parameter`; `/v1/airfields/catalog` is not swallowed by `/{icao}` (status 200, list).
- `test_ports_catalog_search` (`q=hel` -> FIHEL; `country=ee`).
- `test_auth_matrix_sites`: parametrize all 12 routes/methods (GET list, GET catalog, GET one, POST, DELETE for both kinds) with no key / wrong key -> 401 `invalid_api_key`; with the key never 401.
- `test_baselines_accepts_catalog_airfield`: `airfield=EFHK` (not in the registry) with the stub baseline source -> 200; `airfield=XXXX` -> 404 `airfield_not_found` (the existing parametrized test keeps passing).
- `test_openapi_lists_site_paths`.
- `test_corrupt_sites_file_503_on_write`: pre-create garbage `data/sites.json` before `create_app` -> GET 200, POST 503.

Existing tests to update (`tests/api/test_api_misc.py`):
- `test_airfields_and_health`: the exact-dict assertion `items[0] == {icao,name,point,h3}` fails because of the 3 new keys. Replace by `{k: items[0][k] for k in ("icao","name","point","h3")} == {...same four...}` and add `assert items[0]["radius_nm"] == 40.0 and items[0]["source"] == "seed" and items[0]["added_at"].endswith("Z")`. The `[i["icao"] for i in items] == list(MONITORED)` and `len == 7` assertions stay valid. Add `"/v1/airfields/catalog"`, `"/v1/ports"` to `PROTECTED`.
- `tests/test_airfields.py` is untouched and must still pass (MONITORED unchanged).

`tests/devconsole/test_proxy.py` additions:
- `test_proxy_allows_site_paths` (parametrized via the existing pattern of `test_proxy_allows_listed_paths`): `path_allowed("layer", p)` is true for `v1/airfields`, `v1/airfields/catalog`, `v1/airfields/EKCH`, `v1/ports`, `v1/ports/catalog`, `v1/ports/FIHEL`; and a proxied `POST`/`DELETE` to `proxy/layer/v1/airfields` and `proxy/layer/v1/airfields/EFHK` reaches the (fake) upstream with the same method, body and the injected key. Reuse that file's fixtures; do not change `proxy.py` unless this fails.

`tests/scripts/test_build_airfield_catalog.py` (`tests/scripts` has no `__init__.py`; do not add one; load the script with `importlib.util.spec_from_file_location` or `runpy.run_path`, as the sibling tests there do, check first):
- builds from a 10-row fixture CSV written in the test (rows: EU large with icao_code; EU medium; EU with empty icao_code but 4-letter ident (dropped); EU small_airport (dropped); US large (dropped); a CH one (kept); a GB one (kept); an elevation-empty row (elev 0); a name with a comma (quoted correctly)). Asserts kept set, sort order, columns, 4 dp rounding, and byte-identical output on a second run.

Full suite command: `uv run pytest -q` (expected: all previous tests plus the new ones pass).

## Out of scope
- Live runner / detector use of the registry, `Airfield` refactor, per-site radius in polling (T20).
- `GET /v1/status` and MCP `get_status` (T24); MCP/A2A/alerts-app changes; the monitoring board UI.
- Authorisation levels (one shared API key), audit log, undo, rename/PATCH of a site (remove and re-add).
- Port baselines, AIS ingest (T21/T22).
- Updating the catalog at runtime or downloading it on start.

## Review
CHANGES
1. BLOCKING, packaging: `.gitignore` has `data/`, which matches `src/seclayer/catalogs/` at any depth. The CSVs would not be committed and hatch (which honours .gitignore) would leave them out of the wheel; the Behaviour 14 wheel check would fail. Fix: rename the package to `src/seclayer/catalogs/` (update Files, `importlib.resources.files("seclayer.catalogs")`, tests, Behaviour 14) rather than editing .gitignore.
2. Test bug, `test_port_catalog`: lon bound 19.0..28.0 excludes SESTO (lon 18.10). Use 18.0..28.0.
3. Test bug, `test_airfield_catalog_loading_and_search`: `search_airfields("EF")` also matches names containing "ef" (e.g. Kefalonia), so "all start with EF" fails. Likewise `search_ports("tal")` matches EEMUG ("Muuga (Tallinn)") and FINLI ("Naantali"), not only EETLL. Fix the assertions (e.g. EETLL in result and results ordered by code; for "EF" assert EFHK in result and that icao-prefix matches are a subset), or rank icao/locode-prefix matches first and say so in Behaviour 8.
4. Test bug, same test: lat 34..72 fails for ENSB Longyearbyen (78.2N), Canary Islands ES (27.9N) and Madeira (32.7N); the comment "Canaries within" contradicts it. Use lat 27..80, lon -32..45 (Azores -31.2 is fine).
5. `sites.json` record validation is not fully specified ("every record valid"). Add: top-level `airfields` and `ports` lists required; per record required keys, `icao`/`locode` regexes and uppercase, lat/lon finite and in range, `h3` passes `h3.is_valid_cell` at res 7, `radius_nm` finite and inside the kind's range, `source` in the enum, `added_at` parses as tz-aware ISO (`Z` accepted), `name` non-empty str; unknown extra keys ignored. Otherwise the corrupt-file tests (e.g. "missing h3") cannot be implemented unambiguously. Also say that `h3` on load is trusted or recomputed (recommend: validate only).
6. Failed write must delete `sites.json.tmp` (try/finally), else the Tests line "no `sites.json.tmp` left behind" fails in the monkeypatched `os.replace` case. State it in Behaviour 3. Also state the order: swap in-memory lists first, then `revision += 1` last, and tell T20 to read `revision` BEFORE `list_*` (otherwise it can cache a stale list under a new revision).
7. Interface for T20: the live runner is built before `create_app` (`live_runner.main`), so it cannot reach `app.state.site_registry` at construction. Add an optional `site_registry: SiteRegistry | None = None` parameter to `create_app` (app.py is already in the file list) so the runner can create one registry and share the same instance with the REST routes; otherwise there are two registries over one file and the runner never sees REST edits.
8. Add a test that `create_app(...)` with the default `data_dir` does not write outside `tmp_path` (existing tests call `create_app` with `tmp_path`, so it is fine; just confirm `tests/api/test_api_mcp.py:66` and a2a fixtures use tmp dirs, since `create_app` now writes `sites.json`).

Nits (non-blocking)
- Port coords to fix against OSM: FIPOR Tahkoluoto is about 61.63N 21.38E (table has 21.43, 0.05 off); FINLI about 60.47N 22.03E; FIHMN about 60.55N 27.17E. Others spot-checked fine (Helsinki, Muuga, Sillamae, Tallinn, Paldiski, Kotka, Vuosaari, Stockholm).
- Radius is "validated in the route" in Interfaces but raised as `ValueError` by the registry in Behaviour 5/9; pick the registry only.
- `tests/scripts` has no `__init__.py`; use `importlib.util.spec_from_file_location` like `test_pitch_chart.py`.
- File overlap with T18: none found (T19 does not touch T18's files; `schemas.py` and `routes.py` are not in T18's list). Note T18 said to touch `api/params.py`, which T19 only imports (`err`, `strict_query`).
- Route order, auth (same `protected` router), h3 res 7 with `(lat, lon)` and 4 dp matching airfields.py, case handling, existing exact-shape assert update: all fine.

### Round 2
APPROVE
All 8 round-1 issues are resolved (catalogs package rename with no leftover `seclayer.data` references, bounds and search assertions fixed, SitesFile validation, tmp cleanup and revision-last, `create_app(site_registry=...)`). Nits for the implementer:
- Files list says `pyproject.toml (package data, see Behaviour 9)`; it should say Behaviour 14 (and is likely a no-op).
- Behaviour 10: use `site_registry if site_registry is not None else SiteRegistry.from_settings(settings)` instead of `or`.
- My round-1 text above was altered by the blanket rename (issue 1 now reads "matches `src/seclayer/catalogs/`"); ignore, the original wording was `src/seclayer/data/`.

## Deviations
- Ports: FIRAU moved to 61.1300/21.4400 (Nominatim 61.1316/21.4354) and EESLM to 59.4100/27.7400 (Nominatim 59.4103/27.7384); all others kept (within 0.02 of Nominatim, or a different harbour of the same town: FIHEL South Harbour, FISKV vs Kilpilahti inland centre).
- `pyproject.toml` not changed (Behaviour 14: no-op). Wheel check done on a trimmed copy (`packages = ["src/seclayer"]`): both CSVs and `catalogs/__init__.py` are in the wheel. `uv build --wheel` on the repo itself fails for a pre-existing reason unrelated to T19: `devconsole/static/*` is added twice (listed package plus the `src/devconsole/static` force-include line).
- `tests/api/test_api_sites.py` defines `API_KEY` locally instead of `from conftest import API_KEY` (two `conftest` modules collide when `tests/api` and `tests/devconsole` run in one session).
- Extra tests beyond the list: invalid sites.json variants (naive time, radius, duplicates, missing `ports`), empty lists accepted, same-airfield concurrency, `as_airfield` elevation fallback.
- `added_at` is written with microseconds when present (`...T14:19:39.410683Z`).
