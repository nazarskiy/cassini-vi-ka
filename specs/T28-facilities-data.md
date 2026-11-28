# T28 Facilities data (+ T28b runtime ring fetch)
Status: approved
Brief: Build an offline OSM (Overpass) dataset of hospitals, police stations and fire stations (all of Czechia plus a 50 km ring around every registry site) into `data/facilities.parquet` + `data/facilities_meta.json`, and a read-only `FacilityStore` the layer uses. T28b adds a best-effort background ring fetch when a site is added at runtime.

Contract: CLAUDE.md §4.6 (Facility record is binding). T29 (REST/MCP/A2A) and T30 (UI) code against the interface in "Interfaces"; keep names and shapes.

## Goal
1. `python -m seclayer.facilities build` downloads (resumably, with mirror rotation and backoff) hospitals, police and fire stations from Overpass, normalises them to `Facility`, deduplicates, joins helipads, writes Parquet atomically.
2. `FacilityStore` loads that file and answers get / query / nearest / coverage queries; thread-safe; reloads when the file's mtime changes; a missing file is an empty store.
3. (T28b) The layer process fetches the ring of a newly added site in a background thread and merges it into the Parquet file.

The layer never calls Overpass on a request path (except the T28b background thread, which is not on a request path).

## Files
T28:
- create: `src/seclayer/facilities/__init__.py` (re-export `Facility`, `FacilityHit`, `FacilityQuery`, `FacilityStore`, `Kind`)
- create: `src/seclayer/facilities/model.py` (Pydantic models)
- create: `src/seclayer/facilities/overpass.py` (client, query builders, raw cache)
- create: `src/seclayer/facilities/normalise.py` (tags -> Facility, rules tables, description, dedupe, helipad join)
- create: `src/seclayer/facilities/build.py` (orchestration: regions, build, merge/write, meta, stats; `main(argv)`)
- create: `src/seclayer/facilities/__main__.py` (as `watchlist/__main__.py`: `sys.exit(main())`)
- create: `src/seclayer/facilities/store.py` (`FacilityStore`)
- create: `src/seclayer/facilities/testing.py`: `write_facilities_parquet(path: Path, facilities: list[Facility]) -> None`, the same writer `build` uses (flattened schema, `region_ids` = `["test"]`, atomic unique tmp + `os.replace`), public so T29/T30 tests can build small fixture stores. `build.py` and `merge_into` call this writer (single implementation, e.g. defined in `store.py` as `_write_parquet` and re-exported here).
- create: `tests/facilities/__init__.py`, `tests/facilities/test_*.py`
- create: `tests/fixtures/facilities/*` (trimmed Overpass JSON; see Tests)
- Nothing else is touched. No edits to `pyproject.toml` (the package list already includes `src/seclayer`; if the wheel config lists subpackages, the implementer reports it as a deviation instead of editing).

T28b (separate task, depends on T28, own implementer; runs independently of T29 because it does NOT edit `api/app.py`):
- create: `src/seclayer/facilities/ring_fetch.py` (`RingFetcher`, `RingFetcherLike` Protocol)
- create: `tests/facilities/test_ring_fetch.py`
- modify: `src/seclayer/api/routes_sites.py` (two call sites, below)
- modify: `src/seclayer/live_runner.py` (create the fetcher unless disabled, set `app.state.ring_fetcher`, append a close hook to `app.state.lifespan_hooks`; the same pattern already used at `live_runner.py:432`)
- create: `tests/api/test_sites_ring_hook.py` (offline, fake fetcher)
- No `config.py` change (the gate is an env var read by `live_runner`, see T28b).

## Interfaces

### model.py
```python
Kind = Literal["hospital", "police", "fire_station"]

class Address(BaseModel):
    street: str | None = None; housenumber: str | None = None
    postcode: str | None = None; city: str | None = None

class FacilitySource(BaseModel):
    name: str = "OpenStreetMap"; license: str = "ODbL"
    osm_id: str                      # "way/123", "node/5", "relation/9"
    retrieved_at: datetime           # UTC; serialised "…Z" via the project's existing UTC helper

class Facility(BaseModel):           # exactly §4.6
    id: str                          # "osm-way-123" == f"osm-{type}-{num}"
    kind: Kind
    name: str                        # never empty; fallback below
    name_en: str | None
    point: tuple[float, float]       # (lon, lat), rounded to 6 decimals
    h3: str                          # res 7, h3.latlng_to_cell(lat, lon, 7)
    country: str | None              # ISO alpha-2 upper-case
    address: Address
    operator: str | None; operator_type: str | None
    phone: str | None; website: str | None; email: str | None
    opening_hours: str | None; wikidata: str | None
    subtype: str                      # vocab per kind (below)
    specialities: list[str] | None    # hospital only; else None
    speciality_source: Literal["osm", "inferred_from_name"] | None
    emergency: bool | None            # hospital only; None = unknown
    beds: int | None                  # hospital only
    helipad: bool | None              # hospital only (False when none found, True when found)
    description: str
    source: FacilitySource

class FacilityHit(BaseModel):
    facility: Facility
    distance_km: float | None = None  # rounded to 3 decimals

class FacilityQuery(BaseModel):
    kinds: list[Kind] | None = None
    country: str | None = None
    bbox: tuple[float, float, float, float] | None = None   # minLon,minLat,maxLon,maxLat
    near: tuple[float, float] | None = None                 # lon, lat
    radius_km: float = Field(25, gt=0, le=100)
    specialities: list[str] | None = None
    emergency: bool | None = None
    q: str | None = None
    limit: int = Field(100, ge=1, le=500)
    cursor: str | None = None
```
Non-hospital facilities have `specialities/speciality_source/emergency/beds/helipad = None` (serialised as JSON null; the keys are present).

### store.py
```python
class FacilityStore:
    def __init__(self, path: Path) -> None
    @classmethod
    def from_settings(cls, settings: Settings) -> "FacilityStore"   # settings.data_dir / "facilities.parquet"
    def reload_if_changed(self) -> None
    def get(self, id: str) -> Facility | None
    def query(self, q: FacilityQuery) -> tuple[list[FacilityHit], str | None]
    def nearest(self, point: tuple[float, float], radius_km: float = 25, per_kind: int = 3,
                kinds: Sequence[Kind] | None = None) -> dict[str, list[FacilityHit]]
    def coverage(self) -> dict
```
Also in `testing.py`: `make_facility(**overrides) -> Facility` (sane defaults: a general hospital in Praha, `id="osm-way-1"`, point (14.42, 50.08), valid h3, `source.retrieved_at` fixed UTC; overrides may change any field incl. `kind`, and `h3` is recomputed from `point` unless given; hospital-only fields are forced to None for other kinds). Added helpers (allowed, not binding for T29): `__len__`, `meta() -> dict` (contents of facilities_meta.json or `{}`), `path` property.

### overpass.py
```python
MIRRORS = ("https://overpass-api.de/api/interpreter",
           "https://overpass.private.coffee/api/interpreter",
           "https://overpass.kumi.systems/api/interpreter")
USER_AGENT = "seclayer-facilities/0.1 (open data build; contact via repository)"   # generic, no personal info

class OverpassError(Exception): ...

class OverpassClient:
    def __init__(self, *, mirrors: Sequence[str] = MIRRORS, transport: Callable[[str, str, float], tuple[int, bytes]] | None = None,
                 sleep: Callable[[float], None] = time.sleep, cache_dir: Path | None = None,
                 timeout_s: float = 180.0, max_attempts: int = 6,
                 backoff: Sequence[float] = (5, 15, 45, 90, 180), jitter: float = 0.2, rng: random.Random | None = None)
    def run(self, ql: str, *, cache_key: str | None = None, refresh: bool = False) -> dict   # parsed JSON
```
`transport(url, ql, timeout_s) -> (status_code, body_bytes)` is the injection point for tests; the default uses `httpx` (already a project dependency; the implementer checks `pyproject.toml` and otherwise uses `urllib.request`) with POST `data={"data": ql}`, header `User-Agent`, and `timeout=timeout_s` (connect 15 s, read `timeout_s`). Transport exceptions (connect/read timeout, reset) count as a failed attempt.

Query builders (pure functions returning QL strings, tested by string equality):
```python
def kind_query_area(area_iso: str, kind: Kind, timeout_s: int = 180) -> str
def kind_query_around(lat: float, lon: float, radius_m: int, kind: Kind, timeout_s: int = 180) -> str
def helipad_query_area(area_iso: str, timeout_s: int = 180) -> str
def helipad_query_around(lat: float, lon: float, radius_m: int, timeout_s: int = 180) -> str
```

### build.py
```python
def main(argv: Sequence[str] | None = None) -> int
def build(data_dir: Path, *, country: str = "CZ", rings: bool = True, ring_km: int = 50, refresh: bool = False,
          registry: SiteRegistry | None = None, client: OverpassClient | None = None,
          now: Callable[[], datetime] = utcnow) -> BuildResult
def fetch_ring(client: OverpassClient, lat: float, lon: float, ring_km: int, *, key: str, refresh: bool = False) -> list[RawElement]   # reused by T28b
def merge_into(path: Path, facilities: list[Facility], region_id: str, now: datetime) -> int   # atomic read-modify-write, see "Build"
```
`BuildResult` is a dataclass `{total: int, counts: dict[str, dict[str,int]], regions: list[dict], skipped_parts: list[str]}`.

## Behaviour

### 1. Overpass queries
All queries use `[out:json][timeout:<N>];` with N = 180 and end with `out tags center;`. One query per (region x kind); never a combined multi-kind query (mirrors time out). Raw responses are cached per part.

Per-kind selectors (identical in area and around forms; `<F>` is the area filter `(area.a)` or `(around:RADIUS,LAT,LON)`):
- hospital:
  `nwr["amenity"="hospital"]<F>;` (also `nwr["healthcare"="hospital"]["amenity"!~"."]<F>;` is NOT included: it double-counts clinics; hospitals tagged only with healthcare=hospital are ignored and listed under Out of scope).
- police: `nwr["amenity"="police"]<F>;`
- fire_station: `nwr["amenity"="fire_station"]<F>;`

Czechia area query (exact text):
```
[out:json][timeout:180];
area["ISO3166-1"="CZ"][admin_level=2]->.a;
(
  nwr["amenity"="hospital"](area.a);
);
out tags center;
```
(`police`/`fire_station` swap the selector line.) The area form uses `[admin_level=2]`; the implementer must keep the `area[...]->.a;` form, not `rel(...)`+map_to_area.

Ring query (exact text; RADIUS = ring_km * 1000):
```
[out:json][timeout:180];
(
  nwr["amenity"="police"](around:50000,50.1008,14.2632);
);
out tags center;
```
Coordinates formatted with `{:.5f}`.

Helipad query: `nwr["aeroway"="helipad"]<F>;` + `out tags center;`, once per region (not per kind), cached as kind `helipad`. Only helipads near hospitals matter, but the region-wide query is cheaper and simpler. Elements with `emergency=landing_site` or `aeroway=helipad` both count; the query includes both: `nwr["aeroway"="helipad"]<F>; nwr["emergency"="landing_site"]<F>;`.

Regions:
- `CZ` area region (id `area:CZ`), 4 parts: hospital, police, fire_station, helipad.
- One ring region per registry site (airfields and ports from `SiteRegistry.list_airfields()/list_ports()`; the registry is read via `SiteRegistry.from_settings(Settings(data_dir=...))` unless one is passed). Ring id `ring:<code>:<ring_km>` (code = ICAO/LOCODE). Each ring has 4 parts (3 kinds + helipad) around the site point `(lat, lon)`.
- Ring rule: one ring per site at the full `ring_km` (50 km); no merging of rings beyond this. Only sites whose centres are within 1 km of an already-planned centre share its ring (region lists `sites: [...]`). Overlap between rings is resolved afterwards by deduplicating on `id` (keep one, `retrieved_at` of the newest). Sites inside Czechia still get rings (cross-border neighbours).
- When `--rings` is on but the registry is empty (no sites.json) the registry seeds itself (existing behaviour); that is acceptable.

Mirrors and backoff (`OverpassClient.run`):
- Attempt `i` (0-based) uses `mirrors[(start + i) % len(mirrors)]`, where `start` is the index of the mirror that last succeeded (initially 0). So every failure rotates to the next mirror.
- Retryable: transport exception, HTTP 429, 500, 502, 503, 504, a 200 whose body is not valid JSON, or a 200 JSON with a non-empty `"remark"` containing "runtime error" / "timed out" / "out of memory", whether or not it has elements (a remark means the answer may be partial). If the attempts are exhausted and the last such response had elements, the client raises `PartialResponse(OverpassError)` carrying the data; `build` may use it for this run (region status `partial`) but it is NEVER cached, so the next run refetches. Non-retryable: other 4xx (400 = bad query) raises `OverpassError` immediately with the response text (first 300 chars).
- Sleeping: keep a counter `n_sleeps` (starts at 0 per `run` call). After a failed attempt, sleep only when the failure was 429 or when a full mirror cycle has just ended (`(i + 1) % len(mirrors) == 0`); the sleep is `backoff[min(n_sleeps, len(backoff)-1)] * (1 + uniform(-jitter, jitter))` and then `n_sleeps += 1`. A 429 sleeps `Retry-After` when it parses as an int (an HTTP-date is ignored), capped at 120 s, and otherwise uses the backoff schedule. No sleep follows the final failed attempt. Mirror cool-down: a mirror that returned 429 or 504 is skipped for 60 s (monotonic clock, injectable) unless all mirrors are cooling. Default transport: `follow_redirects=False`, connect timeout 15 s, read timeout `timeout_s`; a `[maxsize:1073741824]` header is added to every query.
- After `max_attempts` failures raise `OverpassError("all mirrors failed for <cache_key>: <last status/exception>")`.
- The whole build continues past a failed part (logged, recorded in `skipped_parts` and in meta `errors`) and exits with code 2 if any part was skipped; a rerun retries only the missing parts thanks to the cache.

Resumable cache:
- `cache_key` = `<region_id>__<kind>` sanitised to `[A-Za-z0-9_.-]` (`:` -> `_`), file `data/facilities_raw/<cache_key>.json`.
- Only clean 200 responses (valid JSON, no `remark`) are cached; partial/remark responses never are. On success the client writes `{"fetched_at": "<UTC ISO Z>", "mirror": "<url>", "query_sha256": "...", "response": <parsed JSON>}` atomically (unique tmp name with pid + uuid, `fsync`, `os.replace`).
- `run(..., cache_key)` returns the cached `response` without any transport call if the file exists, parses, and `refresh` is false. If the cached `query_sha256` differs from the current query hash, the cache is ignored (query change = refetch). `--refresh` ignores the cache for all parts (and overwrites). A corrupt cache file is treated as missing.
- `fetched_at` of the cache entry becomes `source.retrieved_at` of every facility from that part.

### 2. Normaliser (`normalise.py`)
`RawElement` = dict as in Overpass JSON (`type`, `id`, `lat`/`lon` for nodes, `center: {lat, lon}` for ways/relations, `tags`).

```python
def normalise_element(el: dict, kind: Kind, *, retrieved_at: datetime,
                      helipads: HelipadIndex | None = None) -> Facility | None
def dedupe(facilities: list[Facility]) -> list[Facility]
def describe(f: Facility) -> str            # pure; used by normalise_element
```

General:
- Skip (return None) elements without coordinates, or with `disused`/`abandoned`/`razed` etc. lifecycle prefixes (tags like `disused:amenity` do not match the query, so only the explicit tags `abandoned=yes`, `disused=yes`, `access=private` for police are checked; `access=private` hospitals are kept).
- `id = f"osm-{type}-{id}"`, `source.osm_id = f"{type}/{id}"`.
- `point = (lon, lat)` from `lat/lon` (node) or `center`.
- `name`: `name` -> `official_name` -> `name:en` -> `operator` -> default `"Hospital"/"Police station"/"Fire station"` (+ ` (unnamed)`). Strip and collapse whitespace.
- `name_en` = `name:en`, else `int_name` if ASCII, else None.
- Address: `addr:street` (else `addr:place`), `addr:housenumber`, `addr:postcode`, `addr:city` (else `addr:suburb`/`addr:municipality`/`addr:town`/`addr:village` in that order). Empty strings -> None.
- Contact: `phone` (else `contact:phone`; first value if `;`-separated), `website` (else `contact:website`, `url`), `email` (else `contact:email`), `opening_hours` as is (trimmed, max 200 chars), `wikidata` only if it matches `^Q\d+$`.
- `operator` = `operator` tag. `operator_type` = first non-empty of `operator:type`, `government` tag (-> `government`), mapped through a small alias table: `public|private|government|private_non_profit|religious|community|ngo|military` kept as is; `government_facility-public` and anything starting `government` -> `government`; `state_primary_health_care` -> `public`; unknown values pass through lower-cased, truncated to 40 chars. For CZ police/fire with no operator:type: state police and HZS -> `government`; municipal police -> `government` (municipal body); SDH volunteer -> `community`.
- Country (first match wins): `addr:country` (upper-case, 2 letters); else `is_in:country_code`; else the coarse Czech polygon test (`_in_czechia(lon, lat)`, a ~25-vertex polygon hard-coded in normalise.py; it must classify the 14 test points correctly: Prague, Brno, Ostrava, Cheb, Decin, Znojmo, Český Těšín, Varnsdorf as CZ; Dresden, Wrocław, Vienna, Linz, Bratislava, Nuremberg as not CZ) -> `CZ`; else `None`. There is NO site-country fallback (a German station in an EKCH ring without addr:country has country null, never `DK`). The `fallback_country` parameter is removed; `normalise_element` has no country argument. Consequence: the `country=` filter excludes null-country rows; coverage counts them under `"??"`.
- `h3 = h3.latlng_to_cell(lat, lon, 7)`.

#### Keyword matching (normative; supersedes every "substring" wording in the tables below)
All name/operator keyword tables (hospital subtype, inferred specialities, police, fire) match on tokens, never on raw substrings: normalise text with NFKD accent stripping, lower-case, replace non-alphanumerics with a single space, split into word tokens. A keyword matches when a token EQUALS it or STARTS WITH it (prefix match; written as `\bkeyword` in a regex over the space-joined text). Keywords that must match whole tokens only (listed in code as `exact=True`): `ent`, `orl`, `oci`, `fn`, `ldn`, `sdh`, `hzs`, `polis`, `politi`, `burn`, `spa`, `women`, `dets`, `plic`, `ikem`. Multi-word keywords (e.g. `fakultni nemocnice`, `mestska policie`) match as consecutive tokens. Consequence: `ocni` (oční) matches the token `ocni` but not `nemocnice` (token starts with `nemo`); the old `ocn`/`oci` substring bug cannot occur. Test `Nemocnice Třebíč -> general` and `Nemocnice Na Bulovce -> general`.

Abbreviations and additions (added to the tables): `fn` (exact) and `fakultni` -> `university`; `ldn` (exact) or phrase `lecebna dlouhodobe nemocnych` -> subtype `other` with inferred speciality `long_term_care`; `ikem` (exact) -> `specialised` with inferred specialities `cardiology`, `transplantology` is NOT in the vocabulary so only `cardiology`; speciality keywords added: `revmatolog` -> rheumatology, `endokrinolog`/`diabetolog` -> endocrinology, `gastroenterolog` -> gastroenterology, `respirac` -> pulmonology.

Curated name-override table (CZ only, at most 15 entries, a Python dict in `normalise.py` keyed by accent-stripped lower-case full normalised name, documented as hand-curated knowledge not derived from OSM; applied only when the facility has no `healthcare:speciality` tag, and its specialities are labelled `inferred_from_name`):
- `nemocnice na homolce` -> subtype `specialised`, specialities `[cardiology, neurosurgery]`
- `ikem` and `institut klinicke a experimentalni mediciny` -> `specialised`, `[cardiology]`
- `fn u sv anny v brne` -> `university` (via `fn` rule anyway)
The remaining entries are left to the implementer, limited to well-known Czech specialised centres; each needs a test. Overrides win over keyword rules.

#### Hospital rules
Subtype (first match wins; match on `casefold` + diacritics-stripped (`unicodedata` NFKD) `name + " " + official_name + " " + name:en + " " + operator` ... careful: operator is NOT included, only the three name fields):
| Order | subtype | Keywords (any substring in the normalised, accent-stripped, lower-case text) |
|---|---|---|
| 1 | `psychiatric` | `psychiatr`, `psychiat`, `psychoterap`, `duseven` (duševní), `mental health`, `neuropsychiatr` |
| 2 | `children` | `detsk` (dětská/dětské), `pediatr`, `paediatr`, `children`, `kinder`, `detem`, `dorost` |
| 3 | `rehabilitation` | `rehabilit`, `lecebn` (léčebna; but see exclusion), `lazne` (lázně), `spa `, `sanator`, `rekonvalescen` |
| 4 | `university` | `fakultni` (fakultní), `univerzit`, `university`, `universitats`, `teaching hospital`, `klinik` (only when the text also contains `fakult`/`univerzit`; otherwise skip) |
| 5 | `specialised` | any specialist keyword from the speciality table below (onkolog, kardio, ortoped, očn/oční, kožní, ... ), or `ustav` + (`urolog`, `radiolog`, `transfuz`), or `porodnic`, `gyneko`, `traumatolog`, `popalen`, `stomatolog`, `dialyz`, `hospic` |
| 6 | `general` | `nemocnice`, `hospital`, `krankenhaus`, `szpital`, `sjukhus`, `sairaala`, `haigla`, `poliklinik` (poliklinika counts as general only when `healthcare=hospital`), or `emergency=yes` |
| 7 | `other` | everything else |
Rationale for order: "Fakultní nemocnice v Motole" must be `university` (rule 4) and the children's psychiatric ward name beats both; "Dětská psychiatrická" is `psychiatric` (rule 1). "Fakultní dětská nemocnice" -> `children`. Exclusion for rule 3: `lecebn` alone does not count if the text also contains `nemocnic` and `fakultn`; this is covered by the order (university is rule 4, but rehabilitation is rule 3, so "Fakultní nemocnice ... léčebna" would wrongly be rehabilitation). Pin: rule 3 keywords `lecebn`, `lazne`, `spa ` apply only when no `fakultni`/`univerzit` is present. Test: `Léčebna dlouhodobě nemocných Praha` -> `rehabilitation`; `Fakultní nemocnice Brno` -> `university`.

Also tag-based override before keywords: `healthcare:speciality` containing only `psychiatry`/`child_psychiatry` -> `psychiatric`; only `paediatrics` -> `children`; only `rehabilitation` -> `rehabilitation`. When it lists multiple specialities, use name keywords.

Speciality vocabulary (fixed English list, lower-case, snake_case; the store/API treat these as the allowed values):
```
emergency, trauma, surgery, internal_medicine, cardiology, oncology, paediatrics, neonatology, obstetrics_gynaecology,
orthopaedics, neurology, neurosurgery, psychiatry, ophthalmology, ent, dermatology, urology, nephrology_dialysis,
infectious_diseases, pulmonology, gastroenterology, endocrinology, rheumatology, geriatrics, rehabilitation,
radiology, burns, plastic_surgery, palliative_care, long_term_care, intensive_care, dentistry, other
```
OSM tag mapping (`healthcare:speciality`, split on `;`, strip, lower-case, then alias table; unknown values are dropped; if all dropped -> treated as absent):
`emergency->emergency`; `general`/`general_practice` -> dropped (not informative); `internal|internal_medicine|general_internal` -> `internal_medicine`; `surgery|general_surgery` -> `surgery`; `trauma|traumatology|trauma_surgery` -> `trauma`; `cardiology|cardiac_surgery|cardiovascular` -> `cardiology`; `oncology|clinical_oncology|radiotherapy` -> `oncology`; `paediatrics|pediatrics|child_psychiatry`(-> also `psychiatry`; child_psychiatry maps to `psychiatry` and adds `paediatrics`) ; `neonatology` -> `neonatology`; `gynaecology|gynecology|obstetrics|maternity|midwifery` -> `obstetrics_gynaecology`; `orthopaedics|orthopedics` -> `orthopaedics`; `neurology` -> `neurology`; `neurosurgery` -> `neurosurgery`; `psychiatry|psychology|psychotherapy` -> `psychiatry`; `ophthalmology` -> `ophthalmology`; `otolaryngology|ent|otorhinolaryngology` -> `ent`; `dermatology|dermatovenereology|venereology` -> `dermatology`; `urology` -> `urology`; `nephrology|dialysis|renal` -> `nephrology_dialysis`; `infectious_diseases|infectious` -> `infectious_diseases`; `pulmonology|pneumology|respiratory` -> `pulmonology`; `gastroenterology` -> `gastroenterology`; `endocrinology|diabetology` -> `endocrinology`; `rheumatology` -> `rheumatology`; `geriatrics` -> `geriatrics`; `rehabilitation|physiotherapy|physical_medicine` -> `rehabilitation`; `radiology|diagnostic_radiology|nuclear_medicine` -> `radiology`; `burns` -> `burns`; `plastic_surgery|aesthetic|cosmetic` -> `plastic_surgery`; `palliative|lenitive|hospice` -> `palliative_care`; `long_term_care` -> `long_term_care`; `intensive|intensive_care|icu|anaesthesiology` -> `intensive_care`; `dentistry|oral_surgery|stomatology` -> `dentistry`. Dedupe preserving first occurrence; sorted alphabetically for determinism.

Inferred specialities from name (only when `healthcare:speciality` absent or all-dropped). Keywords are matched on the accent-stripped lower-case concatenation of `name`, `official_name`, `name:en`:
| Keyword substrings | Speciality |
|---|---|
| `onkolog`, `oncolog`, `cancer`, `rakovin` | oncology |
| `kardio`, `cardio`, `srdec` | cardiology |
| `ortoped`, `orthoped` | orthopaedics |
| `traumatolog`, `trauma`, `urazov` | trauma |
| `dets`, `pediatr`, `paediatr`, `children`, `kinder` (dětská, dětské, dětem) | paediatrics |
| `neonatolog`, `novorozen` | neonatology |
| `porodnic`, `gyneko`, `gynaeco`, `gynecolog`, `maternity`, `materska`, `women` | obstetrics_gynaecology |
| `neurolog`, `neurol` | neurology |
| `neurochirurg` | neurosurgery |
| `psychiatr`, `duseven`, `psychoterap` | psychiatry |
| `oci`, `ocni`, `ophthalm`, `oftalm` | ophthalmology |
| `ent `, `usni`, `orl`, `otorhino`, `otolaryng` (uši-nos-krk) | ent |
| `kozni`, `dermat`, `kozne` | dermatology |
| `urolog` | urology |
| `dialyz`, `nefrolog`, `ledvin` | nephrology_dialysis |
| `infekc`, `infectious` | infectious_diseases |
| `plicni`, `pneumolog`, `tuberkul`, `plic` | pulmonology |
| `rehabilit`, `lazne`, `lecebna rehab` | rehabilitation |
| `popalen`, `burn` | burns |
| `plasticke`, `plastic`, `estetick` | plastic_surgery |
| `hospic`, `paliativ` | palliative_care |
| `geriatr`, `dlouhodob` (léčebna dlouhodobě nemocných) | geriatrics / long_term_care respectively (`geriatr`->geriatrics, `dlouhodob`->long_term_care) |
| `stomatolog`, `dental` | dentistry |
| `radiolog`, `nukleaarn`, `nuclear` | radiology |
| `urgent`, `pohotovost`, `emergency department` | emergency |
Matching rule: plain substring after accent-stripping, EXCEPT the short tokens `ent `, `orl`, `oci`, `plic`, `dets` which require a word boundary (`\bent\b`, `\borl\b`, `\boc[ií]\b`/prefix `ocni`, `\bplic`, `\bdets`) to avoid hits inside words. Implementer: implement as a list of `(compiled_regex, speciality)` pairs; tests pin the cases below.
Fallback: no keywords matched -> `specialities = None`, `speciality_source = None`. A general/university hospital with no keywords stays `None` (we do not guess).
`speciality_source`: `"osm"` when from the tag (non-empty after mapping), `"inferred_from_name"` when from keywords, else None. Never mix: tag present means no inference.
`emergency`: `emergency=yes` -> True; `emergency=no` -> False; also `healthcare:speciality` containing `emergency` -> True when the `emergency` tag is absent; else None. (Sample: 59 yes, 26 no, 218 absent -> 218 None.)
`beds`: `int` parse of `beds` (accepts "1 200" -> 1200, "1200;" -> 1200, "approx 300" -> None); must be 1..20000 else None.
`helipad`: True if a helipad element lies within 300 m (haversine) of the hospital point (`HelipadIndex`: h3 res-7 grid_disk(1) prefilter, then haversine). Also True if the hospital itself has `helipad=yes` or `emergency:helipad=yes`. Else False. If no helipad query was available for the region (part skipped) -> None.

#### Police rules (subtype, in order)
1. `police=border_control`, `police=border` tag, or name matches `cizinecka` / `hranicni` / `border` / `grenz` (accent-stripped) -> `border`.
2. operator or name matches (accent-stripped, case-insensitive) `mestska policie`, `obecni policie`, `municipal police`, `stadtpolizei`, `gemeindepolizei` -> `municipal`.
3. operator or name matches `policie ceske republiky`, `policie cr`, `policie czech`, `krajske reditelstvi policie`, `obvodni oddeleni`, `mistni oddeleni`, `policie` combined with `operator:type=government|state`, or name starts with `Policie` -> `state`. Generic EU: operator matching `police nationale|gendarmerie|polizei|politi|poliisi|polis|policja|policia|polizia|carabinieri` with `operator:type` unset -> `state`.
4. otherwise `other`.
Defaults for operator when missing and subtype is `state` in CZ: leave None (do not invent); description handles it.
Exclude (return None): `police=barracks`, `police=training`, `police=car_pound`, `police=checkpoint` (not stations).

#### Fire rules (subtype, in order)
1. Company: `operator`/name matches `hzs podniku`, `hasicsky zachranny sbor podniku`, `podnikovy hasicsky`, `company fire`, `werkfeuerwehr`, `industrial`, or `operator:type=private|company` together with a fire keyword -> `company`.
2. Volunteer: name/operator matches `sdh`, `sbor dobrovolnych hasicu`, `hasicska zbrojnice`, `dobrovoln`, `volunteer`, `freiwillige feuerwehr`, `ochotnicza`, `ochotnicka` -> `volunteer`.
3. Professional: `hasicsky zachranny sbor` (also `hzs` as a word) not preceded by `podniku`, `berufsfeuerwehr`, `fire and rescue`, `paloasema` with `operator:type=government|public`, or `fire_station:type=professional`, `fire_station:type=career` -> `professional`.
4. otherwise `other`.
Rules are evaluated in this order so `HZS podniku Škoda` -> `company`, not professional. Note: "Hasičská zbrojnice" alone (the building name) is volunteer; with operator "HZS Praha" -> professional? Pin: the operator is checked first; if operator matches rule 3 and not rule 1, subtype is `professional`; else name-based as above.

#### Description (deterministic English, generated in `describe(f)`)
Format: `"<Subtype label> <noun> in <place> (<name>)." + optional sentence 2.` Max ~240 chars; sentence 2 omitted when empty.
- `<place>` = `address.city` or else `"<lat:.3f>, <lon:.3f>"`. If `name_en` exists, use it in the parentheses; else `name`.
- Hospital: label by subtype: general -> "General hospital", university -> "University hospital", psychiatric -> "Psychiatric hospital", children -> "Children's hospital", rehabilitation -> "Rehabilitation hospital", specialised -> "Specialised hospital", other -> "Hospital". Sentence 2 is built from parts joined with `"; "`:
  - `emergency` True -> "Emergency department"; False -> "No emergency department"; None -> omitted.
  - `helipad` True -> "helipad on site"; else omitted.
  - `beds` -> "N beds".
  - specialities: source `osm` -> "Specialities: a, b, c" (human labels = underscore -> space, `ent` -> "ENT"; max 4 then ", +N more"); source `inferred_from_name` -> "Specialities (inferred from name): a, b"; none -> omitted.
  Result example: `"University hospital in Praha 5 (Fakultní nemocnice v Motole). Emergency department; helipad on site; Specialities (inferred from name): paediatrics."` Capitalisation: the first part keeps its capital, later parts lower-case start (as the example: "Emergency department; helipad on site; ...").
- Police: label `state` -> "State police station", `municipal` -> "Municipal police station", `border` -> "Border police station", `other` -> "Police station". Sentence 2: `"Operated by <operator>."` when operator is set; plus ` Open: <opening_hours>.` if present and shorter than 60 chars.
- Fire: `professional` -> "Professional fire station", `volunteer` -> "Volunteer fire station", `company` -> "Company fire station", `other` -> "Fire station". Sentence 2 as for police.
The sentence structure is identical for every record of a given kind; tests pin exact strings.

#### Dedupe (`dedupe`)
Input is the union over all parts/regions, per kind:
1. Exact id duplicates: keep one (newest `retrieved_at`).
2. Same facility as node + way/relation: for a node whose tags are minimal (the node has the same normalised name, case/diacritics-insensitive, as a way/relation of the same kind within 150 m) drop the node, keep the way/relation (preference order relation > way > node; ties by more non-null fields, then lower id).
3. Same normalised name (accent-stripped, lower-case, collapsed whitespace, stripped of punctuation) within 150 m of each other of the same kind, regardless of element type: keep the one with more non-null fields (then preference order above).
4. Never merge when the names differ (two distinct hospitals on one campus stay). Unnamed facilities (fallback names) are deduplicated by id only.
Implementation: group by kind then by (h3 res-7 `grid_disk(1)`) bucket for pre-filter, haversine for the check; O(n log n)-ish is fine, total n is about 5-8k.

### 3. Build CLI and outputs

`python -m seclayer.facilities build [--data-dir PATH] [--country CZ] [--rings/--no-rings] [--ring-km 50] [--refresh] [--log-level INFO]`
- `--data-dir` default `Settings().data_dir`.
- `--country` ISO code for the area region (default `CZ`; only `CZ` is exercised in tests; any 2-letter code is passed to the area query; the polygon test in the normaliser applies only to CZ).
- `--rings` default on. `--no-rings` builds only the area.
- Steps: (1) plan regions; (2) for each part call `OverpassClient.run` with cache key; (3) normalise each element (per kind, using the helipad index of that region); (4) dedupe over everything; (5) write `facilities.parquet` atomically (tmp file in the same dir named `facilities.parquet.<pid>.<uuid>.tmp`, `fsync`, then `os.replace`; the tmp file is removed if the writer raises, leaving the old file intact; same for meta and raw cache files; write order is parquet first, then meta); (6) write `facilities_meta.json` atomically; (7) print one line per region (counts) and a total.
- Exit codes: 0 ok; 2 some parts skipped (data still written from what succeeded, and previous Parquet content for failed regions is NOT dropped: the new write merges: facilities of regions that failed in this run are carried over from the existing file if present, matched by `region_ids` column below); 1 on usage or fatal error; the file is never written empty over a non-empty one (if the new result has 0 facilities and the old file has > 0, keep the old one and exit 1).
- `python -m seclayer.facilities stats [--data-dir PATH]`: prints `retrieved_at`, per-region counts, and a kind x country table, plus parts that errored; exit 0, exit 1 if no file.

Parquet schema (Polars, one row per facility): the Facility fields flattened:
`id, kind, name, name_en, lon, lat, h3, country, addr_street, addr_housenumber, addr_postcode, addr_city, operator, operator_type, phone, website, email, opening_hours, wikidata, subtype, specialities (List(Utf8)), speciality_source, emergency (Boolean), beds (Int32), helipad (Boolean), description, source_osm_id, source_retrieved_at (Datetime[us, UTC]), region_ids (List(Utf8))`.
`region_ids` is store-internal (which regions provided the row; used by merges); it is not part of `Facility`. Sorted by `id`. Compression `zstd`. File metadata is not relied upon.

`facilities_meta.json` (UTC "Z" times, `indent=2`, sort keys not required):
```json
{
  "schema": 1,
  "built_at": "2026-11-28T18:00:00Z",
  "retrieved_at": "2026-11-28T17:40:00Z",      // max source_retrieved_at
  "ring_km": 50,
  "regions": [
    {"id": "area:CZ", "kind": "area", "country": "CZ", "status": "ok", "fetched_at": "...Z",
     "counts": {"hospital": 303, "police": 0, "fire_station": 0}},
    {"id": "ring:EKCH:50", "kind": "ring", "sites": ["EKCH"], "centre": [12.6561, 55.6181], "radius_km": 50,
     "status": "ok|partial|failed", "fetched_at": "...Z", "counts": {...}, "error": null}
  ],
  "counts": {"hospital": {"CZ": 301, "DK": 30}, "police": {...}, "fire_station": {...}},
  "total": 1234,
  "errors": [{"part": "ring_EKCH_50__police", "error": "all mirrors failed ...", "at": "...Z"}],
  "last_error": null,
  "sources": [{"name": "OpenStreetMap", "license": "ODbL", "url": "https://www.openstreetmap.org/copyright"}]
}
```
`counts` are after dedupe and are counted per facility `country` (None counted under `"??"`). `store.coverage()` returns `{"retrieved_at", "regions": [<id/kind/status/counts/fetched_at only>], "counts": {...}, "total"}` counts, total and retrieved_at come ONLY from the Parquet and regions only from meta (the two files may briefly disagree; parquet is written first, meta second); when meta is missing, regions is `[]`. On an empty store it returns exactly `{"retrieved_at": None, "regions": [], "counts": {}, "total": 0}`.

### 4. FacilityStore behaviour
- Loads the Parquet into an immutable snapshot object (Polars DataFrame plus precomputed numpy arrays for lon/lat/name_key) behind a `threading.RLock`; `reload_if_changed()` compares `st_mtime_ns` + `st_size` to the loaded values and swaps the snapshot atomically (readers keep using the old snapshot object they grabbed). Called by T29 at the start of each request; it must cost one `stat`.
- Missing / unreadable / corrupt file -> empty store (log warning once per mtime); never raises. Missing columns are tolerated (null).
- `get(id)` -> `Facility` or None (dict index id -> row index).
- `name_key` = accent-stripped lower-case `name + " " + name_en + " " + address.city`.
- `query(q)`:
  1. Filter by `kinds`, `country` (upper-cased), `bbox` (lon/lat range), `emergency` (only rows with `emergency == value`; null rows excluded), `specialities` (OR semantics: facility's list intersects the requested; non-hospital rows excluded), `q` (every whitespace-separated token of the accent-stripped lower-case `q` must be a substring of `name_key`).
  2. If `near` is given: first prefilter by a lon/lat box around the point (`dlat = r/111.195`, `dlon = r/(111.195*cos(lat))`), then haversine, keep `d <= radius_km`, sort by `(distance, id)`. `distance_km` rounded to 3 decimals. Invalid combination: `near` + `bbox` is allowed (both applied).
  3. Without `near`: deterministic order by kind order (`hospital`, `police`, `fire_station`), then accent-stripped lower-case `name`, then `id`; `distance_km=None`. (So a capped bbox view does not lose all hospitals behind fire stations.) `kinds` filtering is applied in step 1, always before `limit`/cursor paging. With `near`, the order stays `(distance, id)`.
  3b. Argument shapes: `near=(lon, lat)`, `bbox=(minLon, minLat, maxLon, maxLat)`; `kinds` and `specialities` are lists.
  4. Pagination: `limit` + opaque cursor = urlsafe base64 of JSON `{"o": <offset>, "f": <fingerprint>}`; fingerprint = first 8 hex chars of sha256 of the canonical filter (excluding limit/cursor) (filter parameters only, NOT mtime or retrieved_at: a merge during a page walk does not invalidate the cursor; offset paging over a changed file is accepted). A cursor with a mismatching fingerprint or malformed content raises `ValueError("invalid_cursor")` (T29 maps it to 400). `next_cursor` is None on the last page.
- `nearest(point, radius_km=25, per_kind=3, kinds=None)`: for every kind in `kinds` (default all three) return the key with a list (possibly empty) of up to `per_kind` hits within the radius, sorted by distance; for `hospital` sort key is `(emergency is not True, distance, id)` (emergency=True first, False/None after). Keys always present. Hits carry distance_km.
- Thread safety: no mutable state is shared after the snapshot is built; `reload_if_changed` serialises on the lock.
- Performance: with 8k rows, `query(near=...)` < 20 ms (not unit-tested for time).

## T28b: runtime ring fetch

Where the hook goes:
- `src/seclayer/api/routes_sites.py`: `add_airfield` and `add_port`, immediately after `_add(...)` returned the site (i.e. after the 201 decision is made and the registry persisted), call `_schedule_ring(request, code, lat, lon)` which does `fetcher = getattr(request.app.state, "ring_fetcher", None); if fetcher: fetcher.schedule(code=..., lat=site.lat, lon=site.lon)`. Wrapped in `try/except Exception: log.exception(...)`; it can never change the response. No call on DELETE (facilities of a removed site are kept; they are just map data).
- Gate and wiring (decision): the fetcher is OFF unless explicitly installed. `routes_sites.py` only looks at `request.app.state.ring_fetcher` (absent or None = nothing happens, no thread). `live_runner` (the production entry point, same process that owns the registry and `data/`) creates `RingFetcher(settings.data_dir)` and sets `app.state.ring_fetcher` unless env `SECLAYER_FACILITIES_RING_FETCH` equals `"0"`, and appends a close hook to `app.state.lifespan_hooks`. `api/app.py`, `config.py` and `create_app` are untouched (T29 owns `app.py`). Existing `live_runner` tests must stay offline: the implementer makes `LiveRunner` take an optional `ring_fetcher` constructor argument (default: built from env as above); existing tests that construct `LiveRunner` pass `ring_fetcher=None` through a small helper or set the env to `0` with `monkeypatch` inside the touched test modules only if they would otherwise POST sites (the implementer lists any such edit under Deviations). The T28b tests never rely on env: they inject fakes.
- `RingFetcherLike` (Protocol, defined in `ring_fetch.py`): `def schedule(self, *, code: str, lat: float, lon: float) -> bool` and `def close(self, timeout: float = 3.0) -> None`.

`RingFetcher`:
```python
class RingFetcher:
    def __init__(self, data_dir: Path, *, ring_km: int = 50, client_factory: Callable[[], OverpassClient] | None = None,
                 now: Callable[[], datetime] = utcnow, start_thread: bool = True)
    def schedule(self, *, code: str, lat: float, lon: float) -> bool   # False if already pending/in progress
    def close(self, timeout: float = 3.0) -> None
    @property
    def pending(self) -> list[str]
```
- `schedule` returns immediately (it only enqueues into a `queue.Queue` and lazily starts ONE daemon worker thread named `seclayer-facilities-ring`). A site code already queued or running is not enqueued twice.
- Worker: for each job: (1) skip when `meta.regions` already has an `ok` ring covering the point within 0.5 x ring_km of the same centre (the site was in the build); (2) `fetch_ring(...)` for its 4 parts with the shared cache (`data/facilities_raw/`), (3) normalise + dedupe against the existing file, (4) `merge_into` under a process-wide `threading.Lock` (module-level `_WRITE_LOCK`): read the current Parquet, drop rows whose `region_ids` is exactly `[ring:<code>:<km>]` (re-fetch replaces), union with new rows (by `id`; shared ids get the extra region id appended), write via the same unique-tmp atomic writer, update meta (regions list entry, counts, total, `retrieved_at`).
- Failure policy: any exception (all mirrors failed, parse error) is logged with `log.warning`, and written to meta: region entry `status: "failed"`, `error: "<msg 300 chars>"`, and `last_error: {"region": id, "error": msg, "at": ...}`; the existing Parquet is untouched. No automatic infinite retry: the client's own backoff applies, and the job is retried at most once more after 10 minutes (single delayed re-enqueue using `threading.Timer`, cancelled in `close`). A later `build` run fixes it.
- Backpressure: queue max 25; beyond that `schedule` returns False and logs.
- Shutdown: `close()` sets the stop event, cancels timers, joins the worker with timeout; a running Overpass call is not interruptible but the worker is a daemon thread and the client checks the stop event between attempts and during backoff sleeps (the `sleep` callable used is `stop_event.wait`).
- A `FacilityStore.reload_if_changed()` in T29 picks the merged file up on the next request.
- Concurrency with the CLI `build`: the CLI is a separate process; it uses the same atomic replace but no cross-process lock. Documented limit: do not run `build` while the layer is adding sites (a merge could be lost; `build` rewrites from its own results plus carry-over, so the next ring fetch repairs it).

Tests for T28b (offline, fake client/transport, `start_thread=False` plus calling `run_pending()` synchronously, or joining the worker):
- `test_schedule_returns_immediately_and_dedupes_pending`
- `test_merge_adds_ring_rows_and_updates_meta`, `test_live_runner_installs_fetcher_unless_env_0` (fake, no network)
- `test_refetch_replaces_ring_rows_and_keeps_other_regions`
- `test_failure_sets_meta_last_error_and_keeps_parquet`
- `test_skip_when_ring_already_covered`
- `test_hook_calls_fetcher_after_201_and_never_changes_response` (fake fetcher that raises; POST still 201)
- `test_no_hook_when_fetcher_absent` (no `ring_fetcher` on app.state: POST still 201 and no thread named `seclayer-facilities-ring` exists)
- `test_close_stops_worker`

## Data examples
Input (Overpass element, from the real sample shape):
```json
{"type":"node","id":296788406,"lat":50.0980038,"lon":14.3940382,"tags":{"amenity":"hospital","healthcare":"hospital","name":"Ústav leteckého zdravotnictví Praha","name:en":"Institute of Aviation Medicine","addr:city":"Praha 6","addr:street":"Generála Píky","addr:housenumber":"229/1","addr:postcode":"16000","website":"https://www.ulc.cz/"}}
```
Output (`Facility`, abridged): `id "osm-node-296788406"`, `kind "hospital"`, `name_en "Institute of Aviation Medicine"`, `country "CZ"` (polygon), `subtype "other"` (no keyword: "zdravotnictvi" is not a hospital keyword), `specialities None`, `speciality_source None`, `emergency None`, `helipad False`, `description "Hospital in Praha 6 (Institute of Aviation Medicine)."`.

Second example: `{"type":"way","id":123,"center":{"lat":50.0755,"lon":14.3280},"tags":{"amenity":"hospital","name":"Fakultní nemocnice v Motole","name:en":"Motol University Hospital","emergency":"yes","beds":"2 200","addr:city":"Praha 5"}}` + a helipad node 120 m away -> `subtype "university"`, `emergency True`, `beds 2200`, `helipad True`, description `"University hospital in Praha 5 (Motol University Hospital). Emergency department; helipad on site; 2200 beds."`.

## Errors and edge cases
- Overpass 200 with `"remark": "runtime error: Query timed out"` and `elements: []` -> retried; with elements present it is accepted (partial) and flagged `status: "partial"` in meta.
- 200 with empty `elements` and no remark -> accepted (an empty region is valid, e.g. a sea port ring with no police).
- HTML error pages with status 200 -> JSON parse failure -> retry.
- Elements missing `tags` -> skipped. Elements with `lat/lon` of `0,0`, or outside Europe-ish bounds (`lat` not in 30..72, `lon` not in -25..45) -> skipped with a debug log.
- Non-UTF8/odd whitespace, very long names (cap 200 chars), `name` containing `;` kept as is.
- `FacilityQuery` validation errors are Pydantic `ValidationError` (T29 maps to 422). `bbox` with min >= max -> pydantic `ValidationError` from the `FacilityQuery` validator (not from `query()`).
- `nearest` with `radius_km` <= 0 or > 100 -> `ValueError`.
- Parquet written by a newer schema with extra columns is read with extra columns ignored.
- Time handling: all datetimes UTC; `retrieved_at` of facilities from cache is the cache `fetched_at`.
- Limits to put in docstrings and meta `sources`: ODbL attribution required downstream; OSM completeness varies; facilities outside Czechia without `addr:country` have country null.

## Tests
All offline; `tests/facilities/` must not touch the network (a `conftest.py` in that directory (allowed, under `tests/facilities/**`) monkeypatches `httpx`/`socket.create_connection` to raise, and every `OverpassClient` in tests gets an injected fake `transport` and `sleep`).

Fixtures in `tests/fixtures/facilities/` (the implementer trims the real sample in `/private/tmp/claude-501/-Users-roman-Projects-cassini-vi-ka/a7b0a441-87bd-4fdf-b374-49614d2fbe6c/scratchpad/cz_hosp.json` to ~25 elements; the scratchpad path is for building the fixture only and no test reads it):
- `cz_hospitals_sample.json`: ~25 real elements covering: nodes/ways/relations, with and without `healthcare:speciality`, `emergency` yes/no/absent, `operator:type`, `beds`, `name:en`, a university hospital, a psychiatric one, a children's one, an LDN/léčebna one.
- `cz_police_sample.json`, `cz_fire_sample.json`, `helipads_sample.json`: hand-written (~8 elements each) in Overpass JSON shape with real-looking Czech names: "Policie České republiky, Obvodní oddělení Praha 6", "Městská policie Brno", "Cizinecká policie Cheb", "Hasičský záchranný sbor hl. m. Prahy, stanice Řepy", "SDH Líbeznice", "Sbor dobrovolných hasičů Hrušky", "HZS podniku Škoda Auto", "Hasičská zbrojnice Jinonice" (operator "HZS Praha").
- `overpass_timeout_remark.json`, `overpass_ok_small.json` for client tests.

Test files and named cases:
- `test_overpass_queries.py`
  - `test_area_query_exact_text_hospital_cz`, `test_around_query_exact_text_police`, `test_helipad_queries_include_landing_site`, `test_all_queries_end_with_out_tags_center`.
- `test_overpass_client.py` (fake transport records calls; fake `sleep` records delays)
  - `test_success_first_mirror_no_sleep`
  - `test_502_rotates_to_next_mirror_without_sleep` (mirror order asserted: m0, m1, m2)
  - `test_full_cycle_failure_then_backoff_sleep_schedule` (3 failures then 4th attempt on m0 after exactly `backoff[0]` +/- jitter; jitter rng seeded)
  - `test_429_sleeps_and_honours_retry_after`
  - `test_400_raises_immediately_no_retry`
  - `test_non_json_200_is_retried`, `test_runtime_error_remark_with_empty_elements_is_retried`, `test_runtime_error_remark_with_elements_is_accepted`
  - `test_all_attempts_fail_raises_overpass_error_with_last_status`
  - `test_user_agent_header_generic` (transport sees UA containing "seclayer-facilities" and no `@`, no personal data)
  - `test_timeout_exception_counts_as_failure`
  - `test_sticky_mirror_after_success` (next call starts at last successful mirror)
- `test_overpass_cache.py`
  - `test_cache_written_atomically_and_reused_without_transport_call`
  - `test_cache_ignored_when_query_hash_changes`, `test_refresh_bypasses_cache`, `test_corrupt_cache_treated_missing`
  - `test_resume_after_partial_build` (first run: 2 of 4 parts fail -> exit 2, skipped_parts listed; second run with a working transport calls only the 2 missing parts)
- `test_normalise_common.py`
  - `test_id_and_source_from_node_way_relation`, `test_point_from_center_for_way`, `test_h3_res7`, `test_name_fallbacks`, `test_address_fallbacks`, `test_contact_fallbacks_and_semicolon_phone`, `test_wikidata_must_match_Q_pattern`, `test_country_from_addr_country`, `test_country_cz_polygon_points` (the 14 points above), `test_country_null_outside_cz_without_addr_country`, `test_skip_without_coordinates`, `test_skip_police_barracks_and_car_pound`, `test_operator_type_aliases`.
- `test_normalise_hospital.py`
  - subtype: `Fakultní nemocnice v Motole -> university`, `Psychiatrická nemocnice Bohnice -> psychiatric`, `Dětská nemocnice -> children`, `Fakultní dětská nemocnice -> children`, `Léčebna dlouhodobě nemocných Praha -> rehabilitation` (and speciality long_term_care inferred), `Rehabilitační ústav Kladruby -> rehabilitation`, `Nemocnice Na Bulovce -> general`, `Onkologické centrum -> specialised`, `Fakultní nemocnice Brno with "léčebna" in official_name -> university`, tag override (`healthcare:speciality=psychiatry` only -> psychiatric even when name says "Nemocnice").
  - speciality from OSM: `plastic_surgery;estetická_medicína` -> `["plastic_surgery"]` source `osm`; the long 12-value string maps and sorts deterministically; all-unknown values -> treated as absent and inference runs; `cardiology;psychology;internal` -> `[cardiology, internal_medicine, psychiatry]`.
  - speciality inferred: `Onkologie`, `Kardiocentrum`, `Ortopedická klinika`, `Oční klinika`, `Dětská` -> paediatrics, word-boundary cases (`Ostrovská nemocnice` must NOT infer ent from "ent"/"orl"), no keywords -> `None/None`; tag present blocks inference.
  - `emergency` yes/no/absent; `emergency` inferred from speciality tag; `beds` parsing cases ("2 200", "1200;", "approx 300", "0", "99999").
  - helipad: `test_helipad_within_300m_true`, `test_helipad_at_400m_false`, `test_helipad_none_when_part_missing`, `test_helipad_tag_on_hospital_itself`.
- `test_normalise_police_fire.py`
  - police: PČR obvodní oddělení -> state; `Policie ČR` operator -> state; Městská policie Brno -> municipal; Obecní policie -> municipal; Cizinecká policie Cheb -> border; `police=border_control` -> border; unknown operator -> other; `Polizei`-style generic -> state.
  - fire: HZS Prahy -> professional; `HZS podniku Škoda Auto` -> company (not professional); `SDH Líbeznice` -> volunteer; `Sbor dobrovolných hasičů Hrušky` -> volunteer; `Hasičská zbrojnice Jinonice` with operator `HZS Praha` -> professional; no signals -> other; hospital-only fields are None on police/fire.
- `test_description.py`: exact strings for the two data examples, a hospital with 6 specialities (`+2 more`), `No emergency department`, children's label, police municipal with operator, fire volunteer without operator, missing city fallback to coordinates, `name_en` preferred in parentheses, idempotence (same input twice -> same string), max length <= 260.
- `test_dedupe.py`: `node_inside_way_same_name_prefers_way`, `relation_beats_way_beats_node`, `same_name_149m_merged_151m_kept`, `different_names_same_spot_kept`, `unnamed_never_merged_except_same_id`, `exact_id_duplicates_across_regions_keep_newest_retrieved_at`, `kinds_do_not_cross_merge`, `accent_and_case_insensitive_name_match`.
- `test_build.py` (fake client returning fixture JSON per query text; `tmp_path` data dir; small in-memory `SiteRegistry` with 2 sites):
  - `test_build_area_only_writes_parquet_and_meta`, `test_parquet_schema_columns_and_types`, `test_rows_sorted_by_id`, `test_build_with_rings_dedupes_overlapping_regions`, `test_sites_within_1km_share_ring_but_20km_apart_get_two_rings`, `test_failed_part_exit_code_2_and_carry_over_of_previous_rows`, `test_empty_result_does_not_overwrite_existing_file`, `test_atomic_write_leaves_no_tmp_on_success`, `test_writer_exception_leaves_old_file_intact_and_no_tmp`, `test_meta_contents` (regions, counts per country, total, errors), `test_cli_stats_output`, `test_cli_stats_no_file_exit_1`, `test_no_rings_flag`, `test_refresh_flag_refetches`.
- `test_store.py` (builds a Parquet from ~30 hand-made `Facility` objects via the same writer used by `build`):
  - `test_missing_file_is_empty_store_and_never_raises`, `test_corrupt_file_is_empty_store`, `test_get_known_and_unknown_id`, `test_query_filter_kinds_country_bbox`, `test_query_emergency_true_false_and_null_excluded`, `test_query_speciality_or_semantics_excludes_non_hospitals`, `test_query_q_accent_insensitive_tokens` (`q="detska motol"` finds "Dětská nemocnice v Motole"), `test_query_near_sorted_by_distance_with_distance_km`, `test_query_near_radius_cutoff`, `test_query_near_distance_matches_haversine_within_1m` (known pair, e.g. Prague–Brno about 184.5 km +/- 1), `test_query_without_near_sorted_by_kind_name_id_and_distance_none`, `test_capped_bbox_view_keeps_hospitals_first`, `test_kinds_filter_applied_before_limit`, `test_write_facilities_parquet_helper_roundtrip_and_atomic`, `test_pagination_cursor_walks_all_items_without_dupes`, `test_cursor_invalid_raises_value_error`, `test_cursor_rejected_after_filter_change`, `test_limit_bounds_validation`, `test_nearest_has_all_kind_keys_even_when_empty`, `test_nearest_hospital_emergency_first_then_distance` (a nearer emergency=False hospital comes after a farther emergency=True one), `test_nearest_per_kind_cap_and_kinds_subset`, `test_reload_if_changed_picks_up_new_file` (rewrite file, bump mtime via `os.utime`, count changes), `test_reload_noop_when_unchanged` (no re-read: monkeypatch the loader and count calls), `test_reload_when_file_deleted_becomes_empty`, `test_concurrent_reads_during_reload` (8 threads x 200 queries while another thread rewrites; no exceptions), `test_coverage_counts_and_regions_from_meta`, `test_coverage_without_meta` (counts/total/retrieved_at still come from the parquet, regions `[]`), `test_coverage_empty_store_exact_shape` (== `{"retrieved_at": None, "regions": [], "counts": {}, "total": 0}`), `test_make_facility_defaults_and_overrides`, `test_roundtrip_facility_fields_exact` (write -> read gives equal `Facility` incl. `specialities=None`, `source.retrieved_at` tz-aware UTC).
- `test_model.py`: bbox with min >= max raises a pydantic `ValidationError` raised inside a model validator on `FacilityQuery` (so callers construct the query first; the only `ValueError("invalid_cursor")` comes from `FacilityStore.query`, and `ValidationError` is distinguishable by type for T29); `FacilityQuery` bounds (radius > 100 and limit > 500 rejected, bbox ordering), `Facility.model_dump(mode="json")` has all §4.6 keys, hospital-only keys present as null for police.

Command: `uv run pytest tests/facilities -q` (offline) and the full suite must still pass.

## Out of scope
- REST/MCP/A2A exposure, event context, explain text (T29); UI (T30).
- Hospitals tagged only `healthcare=hospital` without `amenity=hospital`; clinics, doctors, pharmacies, ambulance stations, `emergency=*` objects other than helipads.
- Live availability, capacity, official registries (UZIS), geocoding, routing/ETA.
- Countries other than CZ beyond the ring areas; Overpass diff updates; scheduled rebuilds (a rebuild is a manual command).
- Cross-process locking between `build` and the running layer.
- Fuzzy name matching beyond the substring rules above.

## Review
**Verdict: CHANGES.** The interface matches §4.6 and what T29/T30 consume: field names, `(lon, lat)` order, `ValueError("invalid_cursor")`, ordering kind→name→id without `near`, and `nearest` with all kind keys and emergency hospitals first. Two items below are blocking because they make the data wrong or leave the spec inconsistent; the rest is tightening.

Real-data check on the 303 CZ hospitals (throwaway script in the scratchpad, rules applied as written):
- Spec as written: `specialised` = 162, `other` = 75, `general` = 8. This is wrong, see B1.
- With the B1 fix (word-boundary on "oční"): `general` 163, `other` 76 (37 are unnamed or non-hospital objects), `rehabilitation` 20, `psychiatric` 15, `university` 13, `children` 10, `specialised` 6. So 64 of 303 (21%) get a subtype other than general/other.
- Specialities: 31 from OSM tag (matches the contract's "31 of 303"), 38 inferred from name (12.6% of the 272 untagged), the rest null. Emergency: 59 yes, 26 no, 218 null (matches the spec).
- Spot checks: "Fakultní Nemocnice Motol a Homolka" = university; "Psychiatrická nemocnice Bohnice" = psychiatric (OSM tag); "Thomayerova nemocnice" = general (both the way and the relation; dedupe will merge them). "Nemocnice Na Homolce" is not in this sample under that name. Misses: "FN u sv. Anny" (the abbreviation) = other, "IKEM" = other, "Revmatologický ústav" = other, and "LDN" alone = other.

**Blocking**
1. Subtype rule 5 and the inference table list "očn/oční". After accent stripping this is `ocn`/`ocni`, which is a substring of "nemocnice", so every hospital becomes `specialised` (162 of 303). Pin `\bocni` and `\boci\b` word-boundary regexes in rule 5 as well, and add a test: `Nemocnice Třebíč -> general`. Also add the abbreviations `fn` (word boundary) to `university`, and consider `ldn` to `rehabilitation`.
2. Internal contradictions the implementer cannot resolve:
   - (a) Backoff. `backoff[min(i, ...)]` indexed by attempt gives 45 s at i=2, but the test `test_full_cycle_failure_then_backoff_sleep_schedule` expects `backoff[0]` after the first full mirror cycle. Index by the number of sleeps taken so far instead. Also state that no sleep follows the final failed attempt.
   - (b) T28b gating. `Settings.facilities_ring_fetch: bool = True` conflicts with "unset env means off". Pick one. Suggested: the setting defaults to False; `live_runner` passes the fetcher explicitly unless `SECLAYER_FACILITIES_RING_FETCH=0`. Existing `live_runner` tests must also stay offline (they would start a real thread on POST), so require a `--no-ring-fetch` or env opt-out in those tests.
   - (c) The T28b "Where the hook goes" paragraph contains unresolved drafting ("Not allowed (other files)?"). Rewrite it as a clean decision.
   - (d) `src/seclayer/live_runner.py` is required by that paragraph but missing from the T28b allowed-files list.
   - (e) `RingFetcherLike` is undefined.
3. Partial responses are cached permanently. A 200 with a "runtime error" remark plus some elements is accepted and written to `facilities_raw/`, so a rerun never retries it and the region is silently incomplete. Either do not cache partial responses (mark the part `partial` and refetch next run), or store `"partial": true` in the cache entry and treat it as a miss unless `--accept-partial`.
4. Ring merge rule vs the contract. A site within 25 km of an existing centre shares that ring, but the contract promises 50 km around every site, and the merged site then only has 25 to 50 km of guaranteed coverage. Lower the merge threshold to about 5 km (same airfield and port pair, e.g. EKCH and a nearby port) or enlarge the merged ring. As written, the test "EKCH + a site 20 km away -> 1 ring" locks in the gap.

**Non-blocking, should fix**
5. Atomic writes. The fixed temp name `facilities.parquet.tmp` collides when the CLI and the T28b worker write at once. Use a unique name (`tempfile.NamedTemporaryFile(dir=...)` or a pid/uuid suffix) and `fsync` before `os.replace`. Do the same for `facilities_meta.json`, and for the raw cache files (state it). `test_atomic_write_leaves_no_tmp_on_success` should also cover a writer exception that leaves the old file intact.
6. Parquet and meta are two files, so a store can see a new parquet with old meta. Say that `coverage()` takes counts only from the parquet and uses meta only for region status, and that the write order is parquet first, then meta.
7. Cursor fingerprint includes the snapshot mtime. A T28b merge during a client's page walk then yields a 400 `invalid_cursor`. Either fingerprint the filter only (offset paging on a changed file is acceptable) or document that T29/T30 must restart on `invalid_cursor`.
8. `FacilityQuery` bbox min>=max: "ValueError" in Errors vs "Pydantic ValidationError" elsewhere. A pydantic `ValidationError` is a `ValueError` subclass, so T29's mapping of `ValueError` to 400 `invalid_cursor` could swallow it. State that the model validator raises a pydantic `ValidationError` and that T29 builds the query before calling `query()`, so only cursor errors come from `query()`.
9. T29 open question 2 asks for `make_facility(...)`; T28 ships only `write_facilities_parquet`. `Facility` has about 25 fields with no defaults, so every T29/T30 fixture would be verbose. Add `testing.make_facility(**overrides) -> Facility` with sane defaults. Also give `coverage()` on an empty store an exact shape: `{"retrieved_at": None, "regions": [], "counts": {}, "total": 0}`, as T29 states.
10. Country fallback. Labelling a German or Swedish station in an EKCH ring as `DK` is a wrong value where the contract allows null. Prefer `None` when the element is outside the site's own country (no polygon beyond CZ, so: `None` unless `addr:country` is set), or at least keep the fallback only when the element is within about 20 km of the site. The `country=` filter in T29/T30 would otherwise return foreign stations.
11. Token matching on short substrings, without word boundaries: `sdh`, `hzs`, `industrial`, `polis`, `politi`, `burn`, `women`, `spa ` (note the trailing space is lost when the text ends with "spa"). Require `\b` for the short tokens and list them in the tests.
12. Speciality vocabulary includes `rheumatology`, `endocrinology`, `gastroenterology` and `geriatrics`, but the inference table has no keywords for the first three. Add `revmatolog`, `endokrinolog|diabetolog`, `gastroenterolog`, and `respirac` (pulmonology), or drop them from the vocabulary.
13. Overpass client:
    - `Retry-After` may be an HTTP date, not only seconds; ignore it if it is not an int.
    - Add a mirror cool-down: after a 429 or 504 from a mirror, skip it for a short while.
    - Check `/api/status` slots is not needed. Optional.
    - Add `[maxsize:...]` if the CZ fire query is large.
    - State that the default transport sets `follow_redirects=False` and uses connect timeout 15 s.

**T28b scope**
14. Edits to `api/app.py` collide with T29, which also changes `create_app` (the `facility_store` kwarg). Say T28b runs after T29 merges, or avoid editing `app.py`: the layer already supports `app.state.lifespan_hooks`, so `live_runner` can create the fetcher, set `app.state.ring_fetcher`, and append a close hook, which removes `app.py` from the allowed files.
15. The hook needs the site country. `AirfieldSite` and `PortSite` have no country field. Say to resolve it with `seclayer.sites.lookup_airfield` and the port catalog (`load_port_catalog`), or pass `None` for custom sites.
16. Test `test_no_hook_when_fetcher_absent` should also assert that no thread named `seclayer-facilities-ring` exists, and the T28b tests must run with the fetcher off by default through a fake injection, not through env (otherwise a developer's env enables real network).

**Nits**
17. `FacilityHit.distance_km` has a leftover comment "rounded to 0.1 km? NO". Clean it.
18. Dedupe rule 4 is garbled (it contains both "are NOT merged" and "exactness"); reword to "unnamed facilities are deduped by id only".
19. `utcnow` is `seclayer.models.utcnow`; the "Z" serialiser `_to_iso_z` is private. Name the exact helpers (or use a small public wrapper in `facilities/model.py`).
20. Hospital rule 6: "poliklinika counts as general only when healthcare=hospital" is untestable at keyword level; give a test. Rule 4's clause about `klinik` is redundant with the earlier `fakult`/`univerzit` match.

### Round 2 (re-review of Revision 1)
**Verdict: CHANGES (minor, one-line fixes; no blocking design issue left).** Review items 1-20 are resolved in the spec body, except the leftovers below.

Re-run on the 303 real hospitals with token/prefix matching, the exact-token list, `fn`, and the override table (throwaway script, scratchpad `rev2.py`): general 163, other 72, university 16, rehabilitation 19, psychiatric 15, children 10, specialised 8 (2.6%, under the 10% bar). Of the 8 `test_real_czech_names` expectations, 7 hold on the real names: Motol/Homolka university, Bohnice psychiatric, Thomayerova general, "FN u sv. Anny" university, IKEM specialised, LDN other, Revmatologický ústav specialised. The 8th, "Nemocnice Na Homolce", is NOT in the 303-row sample (nor is "Nemocnice Na Bulovce"), so those expectations hold only through the override table and a hand-built element, not the trimmed fixture. `Nemocnice Třebíč` gives general. Side effect: "FN u sv. Anny - Doléčovací a rehabilitační oddělení" is now university, not rehabilitation (acceptable).

Remaining issues:
1. Mirror list (overpass.py) does not mention `https://maps.mail.ru/osm/tools/overpass/api/interpreter`, which answered the CZ police query in 49 s. Add it first in `MIRRORS`; keep the other three after it. The client tests that assert mirror order (m0, m1, m2) need the fixed length of 4 or an injected `mirrors=`.
2. Stale text that contradicts the normative "Keyword matching" section: the inference table header "Keyword substrings", and the "Matching rule: plain substring ... EXCEPT" paragraph (line ~281). Replace the paragraph with a pointer to the token rule. Also the rule 3 text still says `spa ` with a trailing space and the rule 5 row still says "očn/oční"; write `spa` (exact) and `ocni`.
3. `test_real_czech_names`: say that the Homolce and Bulovce cases use hand-built elements (they are not in the fixture), and that the `specialised < 10%` count test runs over the real-name fixture (only about 25 elements trimmed, so the statistic is weak). A cheap alternative is to run it on the full 303 only locally, not in CI, with a skip when the scratchpad file is absent.
4. (nit) The `ikem` override is keyed by the full normalised name, while `ikem` is also an exact keyword; say which wins (the spec says overrides win, so this is only documentation).

Checks that pass: allowed-files list is strict (T28 only `src/seclayer/facilities/**`, `tests/facilities/**`, `tests/fixtures/facilities/**`; the pyproject caveat is handled). Tests are offline with an injected transport and sleep and a network-blocking conftest. The store builds an immutable snapshot, so concurrent reads are safe, and a failed part cannot destroy existing data (carry-over by `region_ids` and the never-write-empty rule). `httpx` is already a dependency. The CLI pattern matches `watchlist/__main__.py`.

## Revision 1 (after review; the Review text above is kept as written)
Note: the original table bodies were edited in place only where they contradicted these decisions; where a table still reads "substring", the "Keyword matching" subsection governs.
1. Review 1 (oční vs nemocnice) and 11 (short tokens): token/prefix matching rule, exact-token list, abbreviations (FN, IKEM, LDN), curated override table (Nemocnice Na Homolce, IKEM), `Nemocnice Třebíč -> general` test. Fixture test `test_real_czech_names` uses the reviewer's names: "Fakultní Nemocnice Motol a Homolka" -> university; "Psychiatrická nemocnice Bohnice" -> psychiatric; "Thomayerova nemocnice" -> general; "FN u sv. Anny" -> university; "IKEM" -> specialised/cardiology; "Nemocnice Na Homolce" -> specialised/[cardiology, neurosurgery]; "LDN" -> other/long_term_care; "Revmatologický ústav" -> specialised/rheumatology; plus a count test over the trimmed fixture that `specialised` stays below 10% of hospitals.
2. Review 2 (contradictions): (a) backoff indexed by `n_sleeps`, no sleep after final failure; (b)-(e) T28b gate is off unless `live_runner` installs the fetcher (env `SECLAYER_FACILITIES_RING_FETCH=0` disables), the config setting is dropped, `api/app.py` is not edited, `live_runner.py` is in the allowed files, `RingFetcherLike` Protocol defined, drafting leftovers removed.
3. Review 3: remark/partial responses are never cached; surfaced as `PartialResponse` and region status `partial`. Test `test_partial_response_not_cached_and_refetched_next_run`.
4. Review 4: no 25 km merging; one 50 km ring per site; sites within 1 km share a ring; test renamed.
5. Review 5: unique tmp names + fsync + cleanup on writer exception, also for meta and raw cache.
6. Review 6: coverage counts from parquet only; write order parquet then meta.
7. Review 7: cursor fingerprint is filter-only.
8. Review 8: bbox error is a pydantic `ValidationError` from the model validator; `query()` raises only `ValueError("invalid_cursor")`.
9. Review 9: `testing.make_facility` added; empty coverage shape pinned.
10. Review 10: no site-country fallback; country is null outside CZ without `addr:country`; the site-country hook need in T28b is gone.
12. Review 12: keywords added for rheumatology, endocrinology, gastroenterology, pulmonology (`respirac`).
13. Review 13: Retry-After only as int, mirror cool-down (60 s after 429/504), `follow_redirects=False`, connect timeout 15 s, `[maxsize:1073741824]`.
14-16. T28b avoids `app.py`; no country argument; absent-fetcher test asserts no `seclayer-facilities-ring` thread; T28b tests inject fakes, not env.
17-19. Nits fixed: stale comment removed, dedupe rule 4 reworded, time helpers: use `seclayer.models.utcnow` and a public `to_iso_z(dt)` helper defined in `facilities/model.py`.
20. Rule 6 poliklinika: `Poliklinika X` with `healthcare=hospital` -> general, without it -> other (test `test_poliklinika_needs_healthcare_hospital_tag`); rule 4 `klinik` clause removed (redundant).


### Orchestrator decision (after Round 2)
Approved. The Round 2 items are binding for the implementer:
1. `MIRRORS` order: `https://maps.mail.ru/osm/tools/overpass/api/interpreter` first (it answered a full CZ police query in 49 s on 28 Nov while the others returned 502/504), then overpass-api.de, overpass.private.coffee, overpass.kumi.systems. Update the mirror-order tests.
2. Token/prefix matching (the "Keyword matching" subsection) wins over any leftover "plain substring" wording, `spa ` or "očn/oční" in the tables.
3. `test_real_czech_names`: "Nemocnice Na Homolce", "Nemocnice Na Bulovce" and "Nemocnice Třebíč" use hand-built elements; the rest come from the trimmed real fixture. Drop the `specialised < 10%` fixture count test; instead add a `stats` CLI printout of the subtype distribution.
4. The override table wins over exact keywords (e.g. `ikem`).

## Deviations
(filled in by the implementer)

### T28 part 2 (overpass, normalise, build; implementer)
- Transport may return `(status, body, headers)`; the 2-tuple of the spec still works. Headers are only used for `Retry-After` (the 2-tuple contract has no way to carry it). `OverpassClient` also takes `monotonic` and `now` for tests and has `run_with_meta(...) -> (response, fetched_at_iso)` (used by build for `source.retrieved_at`).
- The ring query formats coordinates with `{:.5f}` as the text says (the example showing `50.1008` is just shorter); tests pin 5 decimals.
- Spec conflict on LDN: the abbreviation paragraph says phrase "léčebna dlouhodobě nemocných" -> `other`, but the pinned test says `rehabilitation`. Implemented: the exact token `ldn` -> `other` (+ `long_term_care`), the full phrase -> `rehabilitation` (+ `long_term_care` inferred).
- Hospital `specialised` uses every inference keyword except emergency/geriatrics/long_term_care (+ `transfuz`, `porodnic` etc.). On the 303 real hospitals this gives specialised 17 (Round 2 estimated 8; the extra ones are real obstetric, plastic-surgery, nuclear-medicine, hospice units).
- Police state keywords added after checking 1132 real CZ elements: `pcr` (exact), `policejni stanice`, `obvodni sluzebna`, `dopravni inspektorat`, `dalnicni oddeleni|policie`, `obvodni reditelstvi`, `statni policie`; municipal gains `mestske policie` and exact `mp`; border uses prefix `cizinec`.
- Dedupe tie-break follows rule 3 (more non-null fields first, then relation > way > node, then id). `dedupe_groups` additionally returns the merged members so build can union `region_ids`.
- `fetch_ring(...)` returns raw elements copied with `_kind` and `_fetched_at` and raises `OverpassError` if any part fails. T28b should prefer `build.fetch_parts` + `normalise_parts` (per-part status, partial handling). `merge_into` also dedupes the union and holds `build._WRITE_LOCK` (an RLock); meta is NOT touched by `merge_into` (`build.write_meta` is public).
- `build` CLI has an extra `--kinds a,b` option (smoke runs; rows of other kinds are carried over). Carry-over is per (region, kind) of failed parts, not per whole region. `build()` raises `BuildEmptyError` (CLI exit 1) when the result is empty and the old file is not. `stats` also prints the subtype distribution per kind.
- Atomic byte writer for cache/meta is `overpass.atomic_write_bytes`; the Parquet writer is `store.write_parquet` (per-row `region_ids`).
- Tests: `tests/facilities/test_overpass_cache.py::test_resume_after_partial_build` imports helpers from `test_build.py` (relative import).

### T28 part 1 (model, store, testing)
- numpy is not a project dependency (and `pyproject.toml` is not editable), so the store snapshot is plain Python (tuples of row dicts, precomputed `name_key`/speciality frozensets/sort order) instead of numpy arrays. `near` queries prefilter by lon/lat box then haversine per row (fine for ~8k rows).
- Public helpers in `store.py` for `build`/`merge_into`: `write_parquet(path, facilities, region_ids=None)` (alias `_write_parquet`), `write_frame(path, df)` (atomic unique-tmp + fsync + replace), `facilities_frame`, `row_to_facility`, `SCHEMA`, `haversine_km`, `strip_accents`. `testing.write_facilities_parquet` calls `write_parquet` (region_ids `["test"]`). `model.py` also exports `KINDS` and `to_iso_z`; `FacilityStore` adds `meta()`, `path`, `__len__`.
- `Facility` optional fields (and `address`) have `None`/empty defaults so the normaliser can omit them (spec lists none); required: id, kind, name, point, h3, subtype, description, source. `FacilitySource.retrieved_at` uses the project's `UtcDatetime`.
- Cursor fingerprint ignores `radius_km` when `near` is absent. `nearest` fetches via `query(limit=500)` per kind and then applies the hospital emergency-first sort.

### T28b (implementer)
- Installed through `ring_fetch.ring_fetch_extension(settings, environ=None)` (an API extension, added in `live_runner.main`), not a `LiveRunner` constructor argument: existing `LiveRunner` tests never see it, so no test edits were needed. `SECLAYER_FACILITIES_RING_FETCH=0` sets `app.state.ring_fetcher = None`. The close hook is appended to `app.state.lifespan_hooks`.
- Uses `build.fetch_parts` + `normalise_parts` (not `fetch_ring`). Any part not `ok` (failed or partial) makes the whole job fail: the parquet is untouched, meta gets a `failed` region entry (only if no `ok` entry exists) plus `last_error` and an `errors` item; one retry via `threading.Timer` after 600 s (`retry_delay_s`); a retry that fails is not retried again.
- `merge_into` and the meta update run together under `build._WRITE_LOCK`; meta counts/total/`retrieved_at` are recomputed from the merged file. The default client uses `sleep=stop.wait`, so `close()` cuts backoff sleeps short, but the client does not check the stop event between attempts (a running request is not interruptible; the thread is a daemon).
- `schedule` of an already pending code returns True (dedupe); False only when stopped or the queue (25) is full. Extra test files: queue backpressure, one-retry limit and the env parametrisation live in `tests/facilities/test_ring_fetch.py`.
