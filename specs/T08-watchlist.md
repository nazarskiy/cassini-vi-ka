# T08 Watchlist (OpenSanctions aircraft) and `watchlist_flight` detector
Status: done
Brief: Build `data/watchlist.parquet` from the OpenSanctions Airplane entities (resolving registration to ICAO24 through the tar1090-db aircraft database), and a detector that emits `watchlist_flight` events (CLAUDE.md §4.2) when a listed aircraft appears in European airspace in live or historical state vectors. Includes a labelled synthetic replay for demos.

Facts marked **[verified]** were checked with real HTTP requests on 27 Nov 2026 (23:10-23:20 UTC) with a generic User-Agent, and by running a throwaway Python reference of the build algorithm on the downloaded files. **[docs]** = read in documentation, not exercised. **[unverified]** = memory or assumption. Signatures below were checked against the committed code in `src/seclayer/` (`models.py`, `store.py`, `filters.py`, `evidence/store.py`, `ingest/schema.py`, `ingest/writer.py`).

## Goal
1. `python -m seclayer.watchlist build` produces `data/watchlist.parquet` plus a sidecar `data/watchlist.meta.json` with licences and provenance. `watchlist_hexes()` exposes the hex list for T07's polling.
2. `seclayer.detectors.watchlist_flight` finds sightings of listed aircraft in the European region in state vectors (live T03 or historical T02, same `STATE_SCHEMA`) and emits `Event`s of type `watchlist_flight`: one event per (aircraft, contiguous sighting; a gap of more than 2 h starts a new one).
3. Dedupe across runs uses a store guard only (events use T01's normal `new_event_id(detected_at)`); the guard runs **before** any evidence file is written.
4. A synthetic replay (`replay` subcommand) injects a clearly labelled event for demo rehearsal.

### The matching problem (what was investigated)
Live data (T03) carries `registration` (`r`), historical heatmap data (T02) carries only `icao24` hex plus callsign. OpenSanctions has no `icao24` field. The join therefore needs a registration to hex table.

**OpenSanctions Airplane entities [verified]**
- Index `https://data.opensanctions.org/datasets/latest/sanctions/index.json` answers `307` to `.../artifacts/sanctions/<version>/index.json`; version at my check `20261127194704-myu`. It lists `entities.ftm.json` (383,681,201 bytes, JSON lines). Streaming it and keeping lines containing `"schema":"Airplane"` took 5.6 s and gave **342 entities** (182,303 bytes). No key needed.
- Licence **CC BY-NC 4.0** (non-commercial; attribution) [docs]. The index JSON has `license: null`, so the licence string is a constant taken from the dataset page.
- All 342 come from `us_ofac_sdn` / `us_trade_csl`. Programs: US-IRAN 111, US-RUSHAR 90, US-TERR 58, US-VEN 55, US-NK 16, US-BRUS 5, US-CYB 3, US-NON-PROLIF 2, US-NARCO 1, US-UKRRUS-REL 1. Entity ids are a mix of `NK-…` and `ofac-<n>`.
- Properties: `name` (a **list**), `model`, `programId`, `sourceUrl` (OFAC page) on all 342; `serialNumber` 326; `buildDate` 245; `registrationNumber` 169; `country` 5 (lowercase ISO-2, e.g. `ru`, `im`). **`name` can hold several tail numbers**: M-VITO has `name = ["RA-02791", "M-VITO"]` and `registrationNumber = ["140AE7"]` (a hex). Ten entities have a non-tail `name` (e.g. `"MSN 550"`) and carry the tail in `registrationNumber`. All 342 yield at least one registration candidate with the rules in Behaviour A3.
- Only 8 `registrationNumber` values are bare 6-hex strings (M-SAAN 424B32, VP-CSP 400065, M-VITO 140AE7, EP-PUS 7342B3, RF-82041 154079, RF-86898 155372, RF-78757 1533A5, RF-82011 15405B). Cross-checked against tar1090-db: 140AE7 is RA-02791, 7342B3 is EP-PUS, 15405B is RA-82011. They are real ICAO24 values.
- No owner/operator property exists; `operator` comes from the aircraft DB when it has an owner (US registrations in practice).

**Aircraft database, registration to hex [verified]**
- Chosen: **tar1090-db** `aircraft.csv.gz`, `https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz` (HTTP 200, no auth). **8,872,824 bytes gz**, 648,372 lines, 596,284 with a registration, last commit 2026-11-23T04:01:16Z. It is the database behind readsb/tar1090, so adsb.lol's `r`/`t` fields very likely come from the same source [unverified for adsb.lol].
- Format: semicolon separated, no header, 8 fields on every line (last always empty): `icao24;registration;type_code;flags;description;year;owner;`. Example: `15405B;RA-82011;A124;10;ANTONOV An-124 Ruslan;;;`. `flags` is ignored.
- **Licence: unstated.** GitHub API `license: null`, no LICENSE file on `master` (404), README only credits Mictronics. Record `"unstated (Mictronics / tar1090-db)"` in the sidecar and in `provenance.sources`; list it under limits. We use it as an internal lookup and publish only derived hex values; the file is not redistributed.
- Alternative checked: ADS-B Exchange `https://downloads.adsbexchange.com/downloads/basic-ac-db.json.gz` (HTTP 200, 15.6 MB, 648,553 rows). It resolves exactly the same 189 registrations; terms unknown; not used.
- 1,212 DB registrations map to more than one hex; **none of the watchlist registrations does**. The code still handles it (one row per hex).

**Match rate [verified, reference script on the real files]**
| Step | Entities with at least one hex |
|---|---|
| exact normalized registration in tar1090-db | 189 of 342 (55%) |
| + RA to RF / RF to RA prefix swap, same digits (`tar1090-db-alias`) | 196 (57%) |
| + 5 OpenSanctions hex values the DB does not know | **201 (59%)** |

Russia programmes (US-RUSHAR + US-UKRRUS-REL, 91 entities): 79 resolved (87%). Unresolved are mostly Iran (68 EP-) and Venezuela (28 YV) airframes plus 12 Russian ones (e.g. RA-76738, RA-78776, RA-85360).

**Honest live coverage (decision: T07 polls the adsb.fi hex endpoint, not T08).** Live detection by hex covers **about 59% of the list (201 of 342 entities)**. The 141 entities without a hex (`reg_only` rows) can only be matched if a point/area query happens to return them with their registration; the hex endpoint never returns them, and an area poll is not planned. The pitch must say "about 200 sanctioned aircraft are watchable live", not 342. Historical (T02) matching is hex-only, so the same 59%.

**Live probe [verified]:** `GET https://opendata.adsb.fi/api/v2/hex/<comma-separated hex list>` answered HTTP 200 with 60 hex per request (the `v3/hex` form returned HTTP 400 for a 1,315-character list; reason not investigated). 0 of the 189 DB-resolved hexes were airborne at 23:15 UTC on 27 Nov 2026. A real hit is rare: the live demo needs the synthetic replay, and the backtest scan over T02 history reports honestly if there is no hit.

## Files
- create: `src/seclayer/regions.py` (European region constants, `in_region`, `region_mask`)
- create: `src/seclayer/watchlist/__init__.py` (re-exports `build_watchlist`, `load_watchlist`, `watchlist_hexes`, `watchlist_path`, `WATCHLIST_SCHEMA`, `normalize_registration`)
- create: `src/seclayer/watchlist/__main__.py` (calls `build.main`)
- create: `src/seclayer/watchlist/build.py` (schema, sources, build, write/load, CLI `main`; one file on purpose)
- create: `src/seclayer/detectors/watchlist_flight.py` (sightings, guard, event builder, runner, replay, CLI)
- create: `src/seclayer/detectors/__init__.py` only if it does not exist yet (keep it empty)
- create: `tests/detectors/test_watchlist_regions.py`, `tests/detectors/test_watchlist_build.py`, `tests/detectors/test_watchlist_flight.py` (no `__init__.py`; `tests/detectors/` may already exist from T04/T05)
- create: `tests/fixtures/watchlist/opensanctions_airplanes_sample.jsonl`, `tests/fixtures/watchlist/aircraft_db_sample.csv`
- modify: none. Do **not** touch `pyproject.toml` or `uv.lock` (`httpx`, `polars`, `h3`, `python-ulid` are already dependencies).

Scope cuts versus the first draft (reviewer item 6): no fetch cache machinery (`--offline`, `--refresh`, `--cache-dir`, cache-age logic, index-failure fallback, `.tmp` for the DB download), no separate `schema/sources` modules, no `WatchlistMeta` class (plain JSON dict), no 59-point region test, no deterministic ids. If the implementation still runs over 2 h, defer in this order: (1) `related` filling (E3), (2) re-registration and alias summary hints, (3) the `type_code` and `operator` columns, (4) the `source_url` column.

Imports from other tasks (all exist in the repo):
- `seclayer.models`: `Event, EventType, EvidenceKind, Evidence, Source, Provenance, TimeInfo, Location, Subject, new_event_id, utcnow` (pydantic models take **keyword** arguments only).
- `seclayer.store`: `EventStore(events_dir: Path)`, `MAX_LIMIT`, `EventPage.items`; `seclayer.filters.EventFilter(type=…, icao24=…)`.
- `seclayer.evidence`: `EvidenceStore(root: Path)` with `put_json(obj, *, kind, source, captured_at, evidence_id="ev1", ext="json")` and `put_track_geojson(states, *, source, captured_at, evidence_id="ev1", ...)`.
- `seclayer.ingest.schema`: `STATE_SCHEMA, conform`; `seclayer.ingest.writer.scan_states(data_dir, start, end)` (imported lazily inside the `scan` CLI only).
- `seclayer.config.get_settings()` for the default data dir.
- **Store construction:** `EventStore.from_settings()` and `EvidenceStore.from_settings()` ignore `--data-dir`. The CLI and `run_detection` callers build `EventStore(data_dir / "events")` and `EvidenceStore(data_dir / "evidence")` from the chosen data dir.

## Interfaces

### `seclayer/regions.py`
```python
Polygon = list[tuple[float, float]]                  # (lon, lat) vertices, implicit closing edge
BBox4 = tuple[float, float, float, float]            # (min_lon, min_lat, max_lon, max_lat)
EUROPE_POLYGON: Polygon      # approximate EU27 + EEA + UK + CH monitoring region, see Behaviour C
EUROPE_BOXES: list[BBox4]    # Cyprus, Iceland, Svalbard (added)
EUROPE_EXCLUDE: list[BBox4]  # Kaliningrad (cut out)
def point_in_polygon(lon: float, lat: float, poly: Polygon) -> bool: ...   # even-odd ray casting
def in_region(lon: float, lat: float) -> bool: ...
def region_mask(lons: Sequence[float], lats: Sequence[float]) -> list[bool]: ...
```

### `seclayer/watchlist/build.py`
```python
OPENSANCTIONS_INDEX_URL = "https://data.opensanctions.org/datasets/latest/sanctions/index.json"
OPENSANCTIONS_LICENSE   = "CC-BY-NC-4.0"
AIRCRAFT_DB_URL         = "https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz"
AIRCRAFT_DB_LICENSE     = "unstated (Mictronics / tar1090-db)"
USER_AGENT              = "seclayer-watchlist/0.1"       # generic, no personal data
MIN_ENTITIES            = 100                            # fewer parsed airplanes means the upstream format changed

WATCHLIST_SCHEMA: dict[str, pl.DataType] = {
    "entity_id": pl.String,            # OpenSanctions id, e.g. "ofac-47176" or "NK-7wnZ…"
    "registration_norm": pl.String,    # A-Z0-9 only, e.g. "RF82011"; never null
    "registration_raw": pl.String,     # as written in the source, e.g. "RF-82011" (display)
    "icao24": pl.String,               # lowercase 6-hex or null
    "icao24_source": pl.String,        # "tar1090-db" | "tar1090-db-alias" | "opensanctions" | null (null iff icao24 null)
    "name": pl.String,                 # first value of the entity `name` list
    "operator": pl.String,             # tar1090-db owner if non-empty (not CANCELLED/NOT ASSIGNED), else null
    "model": pl.String,                # OpenSanctions `model`, free text
    "type_code": pl.String,            # ICAO type designator from tar1090-db, else null
    "programs": pl.List(pl.String),    # e.g. ["US-RUSHAR"]
    "countries": pl.List(pl.String),   # uppercase ISO-2 from `country`, usually []
    "ru_registration": pl.Boolean,     # registration_norm starts with RA or RF
    "source_url": pl.String,           # first `sourceUrl` (OFAC page) or null
    "retrieved_at": pl.Datetime("us", "UTC"),   # when the OpenSanctions entities were fetched
}
# brief columns map 1:1; registration_raw, icao24_source, model, type_code, ru_registration are additions.

class WatchlistError(RuntimeError): ...        # download failure, missing input, malformed DB, or fewer than MIN_ENTITIES

def normalize_registration(value: str | None) -> str | None:
    """strip, uppercase, drop every char not in A-Z0-9. 'ra-82011' -> 'RA82011'; ' N 123 ab ' -> 'N123AB'; '' / None -> None."""
def registration_alias(reg_norm: str) -> str | None:
    """'RA82011' <-> 'RF82011' (same digits, other Russian prefix). Only for RA/RF followed by at least 4 characters; else None."""

@dataclass(frozen=True)
class DbRecord:
    icao24: str; registration: str; type_code: str | None; owner: str | None
@dataclass
class AircraftDb:
    by_reg: dict[str, list[DbRecord]]   # key normalize_registration(registration); records sorted by icao24
    by_hex: dict[str, DbRecord]

def parse_airplane_lines(lines: Iterable[str]) -> tuple[list[dict[str, Any]], int]:
    """Keep lines whose JSON schema == "Airplane" (cheap substring test '"schema":"Airplane"' first). Blank lines skipped;
    a line that passes the substring test but is invalid JSON is skipped and counted. Returns (entities, n_malformed)."""
def load_aircraft_db(path: Path) -> AircraftDb:
    """.csv or .csv.gz by suffix, ';' separated, no header. Lines with < 7 fields or an icao24 not matching ^[0-9a-f]{6}$ (after lowercase)
    are skipped. Rows with an empty registration go to by_hex only."""
def fetch_inputs(client: httpx.Client, cache_dir: Path) -> tuple[Path, Path, str, datetime]:
    """Downloads once into cache_dir and reuses existing files: <cache_dir>/airplanes.jsonl (+ airplanes.version, written from the index
    `version`; the index is fetched with redirects followed and its `resources` entry named 'entities.ftm.json' is streamed via
    client.stream('GET', url).iter_lines() through parse_airplane_lines) and <cache_dir>/aircraft.csv.gz. Returns
    (entities_path, db_path, opensanctions_version, retrieved_at = mtime of airplanes.jsonl, UTC). WatchlistError on any non-200 or transport error."""

def build_watchlist(entities: Sequence[Mapping[str, Any]], db: AircraftDb, *, retrieved_at: datetime,
                    min_entities: int = MIN_ENTITIES) -> pl.DataFrame:
    """Pure. Exactly WATCHLIST_SCHEMA, unique on (entity_id, registration_norm, icao24), sorted by those (nulls last).
    Raises WatchlistError if len(entities) < min_entities."""
def write_watchlist(df: pl.DataFrame, meta: dict[str, Any], data_dir: Path) -> Path:
    """data_dir/watchlist.parquet (zstd) then data_dir/watchlist.meta.json (plain dict, indent=2), each written to '<name>.tmp' and os.replace'd."""
def load_watchlist(data_dir: Path | None = None) -> pl.DataFrame:
    """Default dir = get_settings().data_dir. Casts to WATCHLIST_SCHEMA. FileNotFoundError with 'run: python -m seclayer.watchlist build' if missing."""
def watchlist_path(data_dir: Path) -> Path: ...        # data_dir / "watchlist.parquet"
def watchlist_hexes(df: pl.DataFrame | None = None, data_dir: Path | None = None) -> list[str]:
    """Sorted unique non-null icao24 values (lowercase). df given: use it; else load_watchlist(data_dir) (default dir from Settings).
    Real data: 201 entities, so about 200 hexes. T07 chunks it (about 60 per adsb.fi request)."""
def main(argv: Sequence[str] | None = None) -> int
```
Sidecar `watchlist.meta.json` keys: `built_at`, `opensanctions_version`, `opensanctions_url`, `opensanctions_license`, `aircraft_db_url`, `aircraft_db_sha256`, `aircraft_db_license`, `entities`, `rows`, `entities_with_icao24`.

CLI:
```
python -m seclayer.watchlist build [--data-dir PATH] [--entities-file PATH] [--aircraft-db-file PATH] [--min-entities INT] [--log-level LEVEL]
```
`--data-dir` default `get_settings().data_dir`; cache dir is `<data-dir>/cache/watchlist/`. `--entities-file` (an airplanes extract or the full `entities.ftm.json`) and `--aircraft-db-file` skip the matching download. Exit codes: 0 ok; 2 bad arguments; 3 `WatchlistError` from sources; 4 sanity failure (fewer than `--min-entities`). On non-zero exit the existing watchlist files stay. Success line: `watchlist: 342 entities, 343 rows, 201 with icao24 -> <path>` (numbers from the real run).

### `seclayer/detectors/watchlist_flight.py`
```python
DETECTOR_NAME, DETECTOR_VERSION = "watchlist_flight", "0.1"        # provenance.detector == "watchlist_flight@0.1"
SYNTHETIC_RUN_PREFIX, SYNTHETIC_SOURCE, SYNTHETIC_SUMMARY_PREFIX = "synthetic-", "synthetic-replay", "SYNTHETIC: "
SOURCE_LICENSES: dict[str, str] = {"adsb.lol": "ODbL-1.0", "adsb.lol-history": "ODbL-1.0", "synthetic-replay": "synthetic",
    "adsb.fi": "adsb.fi open data terms (non-commercial, attribution to adsb.fi)"}   # unknown source names get "unstated"

class MatchBasis(StrEnum):
    hex_and_reg = "hex_and_reg"; hex_only = "hex_only"; reg_only = "reg_only"
    hex_reregistered = "hex_reregistered"; reg_hex_conflict = "reg_hex_conflict"

PROGRAM_WEIGHT = {"US-RUSHAR": 0.80, "US-UKRRUS-REL": 0.80, "US-TERR": 0.75, "US-NON-PROLIF": 0.75, "US-NK": 0.75,
                  "US-IRAN": 0.70, "US-CYB": 0.70, "US-BRUS": 0.65, "US-VEN": 0.60, "US-NARCO": 0.60}
DEFAULT_PROGRAM_WEIGHT = 0.60
BASIS_CONFIDENCE = {MatchBasis.hex_and_reg: 0.90, MatchBasis.hex_only: 0.80, MatchBasis.reg_only: 0.75,
                    MatchBasis.hex_reregistered: 0.70, MatchBasis.reg_hex_conflict: 0.40}

@dataclass(frozen=True)
class DetectorConfig:
    gap: timedelta = timedelta(hours=2)        # a gap strictly greater than this starts a new sighting; also the guard window
    min_samples: int = 1                       # in-region samples required (T07 live should pass 2)
    few_samples_threshold: int = 3
    few_samples_penalty: float = 0.15
    opensanctions_hex_penalty: float = 0.10    # hex-based bases when icao24_source == "opensanctions"
    alias_hex_penalty: float = 0.10            # hex-based bases when icao24_source == "tar1090-db-alias"
    airborne_bonus: float = 0.10
    long_sighting_bonus: float = 0.05
    long_sighting: timedelta = timedelta(minutes=30)
    confidence_floor: float = 0.30
    confidence_cap: float = 0.95

@dataclass(frozen=True)
class Sighting:
    entity_id: str
    icao24: str
    basis: MatchBasis
    wl: Mapping[str, Any]            # the chosen watchlist row as a dict (WATCHLIST_SCHEMA keys)
    start: datetime                  # min t, aware UTC
    end: datetime                    # max t
    n: int                           # in-region samples after de-duplication
    n_airborne: int                  # samples with on_ground == False
    rows: pl.DataFrame               # the in-region sample rows, sorted by t (STATE columns that exist)

class EvidenceWriter(Protocol):      # satisfied by seclayer.evidence.EvidenceStore
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime,
                 evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...
    def put_track_geojson(self, states: pl.DataFrame, *, source: str, captured_at: datetime,
                          evidence_id: str = "ev1", max_points: int = ..., max_tracks: int = ...) -> Evidence: ...

def find_sightings(states: pl.LazyFrame | pl.DataFrame, watchlist: pl.DataFrame, config: DetectorConfig = DetectorConfig()) -> list[Sighting]:
    """Steps B1-B5. No I/O besides collecting `states`. Sorted by (start, icao24, entity_id)."""

def suppress_continuations(sightings: Sequence[Sighting], store: EventStore, gap: timedelta = timedelta(hours=2)) -> tuple[list[Sighting], int]:
    """The store guard (Behaviour D). Returns (kept, number_dropped)."""

def build_event(sighting: Sighting, *, run_id: str, detected_at: datetime | None = None, evidence: EvidenceWriter | None = None,
                watchlist_meta: Mapping[str, Any] | None = None, config: DetectorConfig = DetectorConfig(),
                synthetic: bool | None = None) -> Event:
    """Steps B6-B10. Writes evidence (if a writer is given) and builds the Event with id = new_event_id(detected_at).
    synthetic=None derives it as run_id.startswith(SYNTHETIC_RUN_PREFIX). detected_at default utcnow()."""

def detect_watchlist_flights(states, watchlist, *, run_id: str, detected_at: datetime | None = None, config: DetectorConfig = DetectorConfig(),
                             evidence: EvidenceWriter | None = None, watchlist_meta: Mapping[str, Any] | None = None) -> list[Event]:
    """find_sightings + build_event for every sighting. NO guard, no store: for backtests and unit tests."""

@dataclass
class RunReport:
    candidates: int; suppressed_by_guard: int; inserted: int; events: list[Event]

def run_detection(states, watchlist, store: EventStore, *, run_id: str, evidence: EvidenceWriter | None = None,
                  detected_at: datetime | None = None, config: DetectorConfig = DetectorConfig(),
                  watchlist_meta: Mapping[str, Any] | None = None, max_related: int = 5, bypass_guard: bool = False) -> RunReport:
    """find_sightings -> suppress_continuations (skipped if bypass_guard) -> build_event ONLY for kept sightings (evidence is written here)
    -> fill `related` -> store.append. Single process only."""

def synthetic_replay_states(now: datetime, *, icao24: str = "15405b", registration: str | None = "RA-82011",
                            type_code: str | None = "A124", n: int = 20) -> pl.DataFrame:
    """In memory, never written to data/states. n samples 15 s apart, the last at `now`, a straight track crossing the Vilnius area
    from (25.00E, 54.40N) to (25.50E, 54.80N), alt_baro_ft 31000, gs_kt 430, on_ground False, callsign null, source "synthetic-replay".
    Passed through conform(); `t` is Datetime ms UTC."""

def main(argv: Sequence[str] | None = None) -> int
```

Detector CLI (two subcommands):
```
python -m seclayer.detectors.watchlist_flight scan   --start ISO --end ISO | --states-glob GLOB  [--data-dir PATH] [--run-id TEXT] [--no-evidence] [--dry-run]
python -m seclayer.detectors.watchlist_flight replay [--data-dir PATH] [--hex HEX] [--allow-repeat]
```
- `scan`: states from `scan_states(data_dir, start, end)` (T03) or from `--states-glob` (any Parquet glob, `conform()` applied). Default `--run-id` `backtest-<UTC %Y%m%dT%H%M%S>`. `detected_at = utcnow()` (the real run time, T01 note for backtests). `--dry-run` prints `event.model_dump_json()` lines and builds no stores and writes no evidence. Prints `candidates=… suppressed=… inserted=…`.
- `replay`: loads the watchlist (`--hex` default `15405b`; must be a hex in the watchlist, else exit 3 with a message). Registration for the replay is `RA-82011` for the default hex, otherwise the watchlist row's `registration_raw`. `now = utcnow()`; `run_id = f"synthetic-{now:%Y%m%dT%H%M%S}"`; states from `synthetic_replay_states(now, icao24=hex, registration=…, type_code=wl.type_code)`; calls `run_detection(..., bypass_guard=allow_repeat)`. Without `--allow-repeat` a second replay within 2 h is suppressed by the guard (`inserted=0`), which is the normal behaviour; with the flag each rehearsal inserts a new event.
- Exit codes: 0 ok (also with zero events); 2 bad arguments; 3 watchlist missing or hex not in the watchlist.
- **Single writer:** `scan` and `replay` append to the same event store as the live runner. Contract §4.1 says one layer process owns writes; `EventStore` is flock-safe for the append itself, but the query-then-append guard is not atomic, so do not run `scan`/`replay` while the live runner is running (rehearse before, or stop the runner).

## Behaviour

### A. Watchlist build
1. **Inputs.** `--entities-file` / `--aircraft-db-file` if given, else `fetch_inputs` (downloads once into `<data-dir>/cache/watchlist/`, reuses existing files; delete the folder to refresh). `httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)`. Expected cost [verified]: about 6 s for the 384 MB stream and 8.9 MB for the DB on a fast line, so **run the build before the event** and keep `data/`.
2. **Entity fields.** `names = [n.strip().upper() for n in properties.name]`; `reg_values = properties.registrationNumber or []`; `programs = sorted(set(programId))`; `countries = sorted({c.upper() for c in country})`; `source_url`, `model` = first values.
3. **Candidates and hex hints.** A `registrationNumber` value matching `^[0-9A-Fa-f]{6}$` (no hyphen) is a **hex hint** (`value.lower()`); every other `registrationNumber` value is a registration candidate. Each `name` value matching a tail pattern is also a candidate: `^[A-Z0-9]{1,2}-[A-Z0-9]{1,5}$` (e.g. `RA-82011`, `EP-ICE`), `^[A-Z]{1,2}\d{3,5}$` (`YV3033`), `^N\d{1,5}[A-Z]{0,2}$`. Names such as `MSN 550` match none and are ignored. `registration_raw` is the stripped uppercase original; `registration_norm = normalize_registration(raw)`; duplicates by norm collapse. An entity with no candidate is skipped with a WARNING (0 today [verified]). Known harmless junk: a type-like `name` such as `AN-124` matches the first pattern and would add a row with a null hex that no live registration matches; accepted.
4. **Hex resolution per registration.** `recs = db.by_reg.get(reg_norm, [])` (source `tar1090-db`); if empty and `registration_alias(reg_norm)` exists, `recs = db.by_reg.get(alias, [])` with source **`tar1090-db-alias`** (RA and RF are different registers and the same digits can in principle be different airframes, so alias hex is treated as weaker, see B6). One row per record; if none, one row with `icao24 = null`. `type_code`, `operator` come from that record.
5. **Hex hints.** For each hint not already among the entity's rows: attach it (source `opensanctions`) to the entity's primary row (the row of the first tail-like `name`, else the first row) if that row's `icao24` is null; otherwise add a new row with the primary registration. A hint equal to an existing hex adds nothing.
6. **Alias inheritance.** If an entity has exactly one distinct non-null hex, every row of it with a null hex inherits that hex and its `icao24_source` (M-VITO and RA-02791 both get `140ae7`).
7. `ru_registration = registration_norm.startswith(("RA", "RF"))`. De-duplicate on `(entity_id, registration_norm, icao24)` and sort.
8. Expected on the 27 Nov 2026 data [verified with the reference script, before alias inheritance]: 343 rows from 342 entities, **201 entities with at least one hex** (189 exact DB + 7 `tar1090-db-alias` + 5 `opensanctions`), 79 of 91 Russia-programme entities with a hex. Numbers go into the log and sidecar; tests use the small fixtures.
9. Write parquet and sidecar via `write_watchlist` (licences, versions, DB URL and sha256 of the `.gz`).

### B. Sightings and events
Input columns used: `icao24, t, lat, lon` (required; missing one raises `ValueError("states missing required column: …")`), and optional `registration, callsign, type_code, on_ground, alt_baro_ft, gs_kt, source` (a missing column is all-null / `on_ground = False` / `source = "unknown"`). Naive `t` raises `ValueError`.

**find_sightings**
1. **Prefilter (lazy).** `reg_norm = registration.str.to_uppercase().str.replace_all("[^A-Z0-9]", "")` (empty to null). Keep rows where `icao24 ∈ watchlist hexes` or `reg_norm ∈ watchlist registration_norm`; then `collect()`. The frame is now tiny.
2. **Region filter.** Drop rows with null lat/lon, then keep rows with `region_mask(lon, lat)`. This runs before segmentation: a track that leaves and re-enters within the gap is one sighting, and the track evidence holds only in-region samples.
3. **Match.** Restrict the watchlist to rows whose `icao24` or `registration_norm` occurs in the filtered states, then `states.join(wl_small, how="cross")` (both frames are tiny). Per pair: `hex_eq = (wl_icao24 == icao24).fill_null(False)`, `reg_eq = (wl_registration_norm == reg_norm).fill_null(False)`; keep pairs with `hex_eq | reg_eq`. Basis:
   | hex_eq | reg_eq | condition | basis |
   |---|---|---|---|
   | yes | yes | | `hex_and_reg` |
   | yes | no | `reg_norm` is null | `hex_only` |
   | yes | no | `reg_norm` non-null (differs) | `hex_reregistered` |
   | no | yes | `wl_icao24` is null | `reg_only` |
   | no | yes | `wl_icao24` non-null (differs from the state hex) | `reg_hex_conflict` |

   Key = `(entity_id, state icao24)`. Per key, the basis and watchlist row are those with the highest `BASIS_CONFIDENCE` over all pairs (ties: first row after sorting by `registration_norm`, `icao24`). A hex shared by two entities (none in the data [verified]) gives two keys.
4. **De-duplicate and segment.** Per key: sort by `t`; `unique(subset=["icao24","t"], keep="first", maintain_order=True)` (the detector may get frames that did not pass `scan_states`, and duplicates from two sources would inflate `n`); `new = (t - t.shift(1)) > config.gap` (strictly greater: exactly 2 h stays one sighting); `sighting = new.cum_sum()`. Per sighting: `start = min(t)`, `end = max(t)`, `n`, `n_airborne = count(on_ground == False)`, `rows`. Drop sightings with `n < config.min_samples`.
5. Return `Sighting`s sorted by `(start, icao24, entity_id)`.

**build_event** (called for every sighting by `detect_watchlist_flights`, only for kept ones by `run_detection`)
6. **Score** (0-1, severity, heuristic and not calibrated): `max(PROGRAM_WEIGHT.get(p, DEFAULT_PROGRAM_WEIGHT) for p in programs)`, `+ airborne_bonus` if `n_airborne >= 1`, `+ long_sighting_bonus` if `end - start >= long_sighting`, clamp to `[0, 1]`, round to 3 decimals. **Confidence** (0-1, identity certainty, independent of score): `BASIS_CONFIDENCE[basis]`; `- few_samples_penalty` if `n < few_samples_threshold`; for the hex-based bases (`hex_and_reg`, `hex_only`, `hex_reregistered`): `- opensanctions_hex_penalty` if `wl.icao24_source == "opensanctions"`, or `- alias_hex_penalty` if `"tar1090-db-alias"` (one of them, never both); clamp to `[confidence_floor, confidence_cap]`; round to 3 decimals. Rationale: the live `r` field is itself looked up from the hex in the same DB family [unverified], so `hex_and_reg` is only modestly stronger than `hex_only` and is not independent confirmation; `reg_hex_conflict` may be a re-used registration or a wrong DB row.
7. **Event fields.**
   - `id = new_event_id(detected_at)` (T01's normal convention; random ULID, never deterministic). `time = TimeInfo(start=…, end=…, detected_at=…)`. `location = Location.from_point(lon, lat)` of the first in-region sample (lon, lat order). `baseline = None`. `related = []` (filled by `run_detection`).
   - `subject = Subject(kind=SubjectKind.aircraft, icao24=…, registration=…, callsign=…, type_code=…, operator=wl.operator)`: `registration` = most frequent non-null state registration, else `wl.registration_raw`; `callsign` = last non-null state callsign; `type_code` = most frequent non-null state value, else `wl.type_code`; `airfield = None`.
   - `summary`: `"{label} ({type}; {programs}) on the sanctions watchlist seen in European airspace: {n} position(s) over {duration}, first near {lat:.2f}N {lon:.2f}E; matched by {basis_text}{hints}"`. `label = subject.registration or icao24`; `type = subject.type_code or wl.model or "aircraft"`; `programs = "/".join(wl.programs)`; `duration` like `50 min`, `2 h 10 min`, `< 1 min`; `basis_text` = `ICAO24 and registration | ICAO24 only | registration only | ICAO24 (registration differs) | registration (ICAO24 differs)`. If every sample is on the ground: "seen on the ground in Europe". Hints, each prefixed `; `, in order: `re-registered: listed as {wl.registration_raw}, now {state registration}` (basis `hex_reregistered`; hint only, no extra event); `hex inferred via RA/RF alias` (`icao24_source == "tar1090-db-alias"`); `Russian-registered` (`wl.ru_registration` or `normalize_registration(subject.registration).startswith(("RA","RF"))`); `hex taken from the sanctions record, not verified` (`icao24_source == "opensanctions"`). **Synthetic:** when synthetic, the text above is prefixed with `"SYNTHETIC: "` **before** truncation. Truncation: if longer than 500 characters, cut so that the final length is 500 and ends with `…` (the prefix is at the start, so it is never cut).
8. **Evidence** (only when a writer is given; track first, as in T09's convention):
   1. `ev1` track: `evidence.put_track_geojson(sighting.rows, source=main_source, captured_at=detected_at, evidence_id="ev1")`. `EmptyTrackError` cannot occur (rows have valid positions); if it does, log a WARNING and omit.
   2. `ev2` watchlist hit: `evidence.put_json(payload, kind=EvidenceKind.watchlist_hit, source="synthetic-replay" if synthetic else "opensanctions", captured_at=detected_at, evidence_id="ev2")`.
   `main_source` = most frequent `source` among `sighting.rows` (`"synthetic-replay"` for replays). Payload: `{"basis", "entity_id", "icao24", "icao24_source", "match": {"samples", "samples_airborne", "state_registration", "first_seen", "last_seen"}, "name", "programs", "registration_norm", "registration_raw", "source_url"}` plus `"versions": {"opensanctions", "aircraft_db_sha256"}` and `"licenses": {"opensanctions", "aircraft_db"}` when `watchlist_meta` is given, plus `"synthetic": true` when synthetic.
9. **Provenance** `Provenance(detector="watchlist_flight@0.1", run_id=run_id, sources=[…])`: one `Source(name=<state source>, license=SOURCE_LICENSES.get(name, "unstated"), retrieved_at=detected_at)` per distinct `source` in the sighting rows; `Source(name="opensanctions", license="CC-BY-NC-4.0", retrieved_at=meta retrieved_at or detected_at)`; `Source(name="tar1090-db", license=AIRCRAFT_DB_LICENSE, retrieved_at=meta built_at or detected_at)` when `icao24_source` is `tar1090-db` or `tar1090-db-alias`. De-duplicated by name. All `Source(...)` calls use keywords.

### C. European region
`in_region(lon, lat)` is true iff the point is in `EUROPE_POLYGON` (even-odd ray casting) or in a box of `EUROPE_BOXES` (inclusive), and in no box of `EUROPE_EXCLUDE`. **Approximate monitoring region, not sovereign EU airspace; accepted for the demo.**
```python
EUROPE_POLYGON = [(-10.7,36.0),(-5.0,36.0),(-1.0,36.3),(3.0,38.2),(7.0,38.3),(10.0,38.3),(12.0,36.4),(12.0,35.3),(15.5,35.4),
 (19.0,36.0),(23.0,34.6),(26.5,34.6),(28.5,35.8),(26.0,40.3),(26.4,41.0),(26.6,41.8),(28.1,41.95),(28.4,43.4),(29.0,44.2),
 (29.8,44.8),(29.8,45.4),(28.2,45.5),(27.6,47.0),(26.6,48.2),(24.2,47.9),(22.9,48.4),(22.5,49.05),(22.7,49.1),(24.1,50.5),
 (23.6,51.5),(23.6,52.0),(23.9,52.8),(23.5,53.9),(24.5,53.95),(25.5,54.2),(25.75,54.55),(26.2,55.0),(26.6,55.7),(27.2,56.0),
 (28.2,56.1),(27.9,57.5),(27.5,58.2),(28.0,59.4),(28.5,60.6),(30.0,61.6),(31.6,62.9),(29.9,64.5),(30.0,65.2),(29.3,66.0),
 (29.1,67.2),(30.0,67.7),(29.3,68.8),(28.9,69.1),(30.8,69.8),(31.3,70.2),(31.3,71.5),(-10.7,71.5)]
EUROPE_BOXES   = [(32.2, 34.5, 34.7, 35.8),      # Cyprus
                  (-25.0, 63.0, -13.0, 67.0),    # Iceland
                  (10.0, 76.0, 34.0, 81.0)]      # Svalbard
EUROPE_EXCLUDE = [(19.6, 54.3, 22.9, 55.3)]      # Kaliningrad oblast
```
I ran this polygon against about 59 hand-picked points while writing the spec: cities such as Copenhagen, Munich, Vilnius, Warsaw, Bucharest, Athens, Valletta, London, Tromso were inside; Moscow, Minsk, Kyiv, Istanbul, Algiers, Tunis, Kaliningrad were outside. Limits (the tests only assert six points):
- The accuracy is about ±50 km at land borders and not meaningful in the eastern Aegean (Turkish coastal airspace near Izmir is partly inside, and **Rhodes town at 28.23E 36.43N is outside** while Rhodes airport at 28.09E is inside).
- The Kaliningrad cut-out box also removes real Polish land (e.g. Braniewo, 19.83E 54.38N) and Lithuanian land (e.g. Pagegiai, 21.9E 55.14N).
- It includes the Baltic, North Sea, Norwegian Sea and part of the western Mediterranean, and it excludes Madeira, the Azores, the Canaries and French overseas departments.
- A country-polygon version is a later improvement.

### D. Dedupe across runs: the store guard (no deterministic ids)
`suppress_continuations(sightings, store, gap)`: for each distinct `icao24` among the sightings, call once
`existing = store.query(EventFilter(type=[EventType.watchlist_flight], icao24=[icao24]), limit=MAX_LIMIT).items`
and drop a sighting `c` if some `x` in `existing` satisfies `x.time.start - gap <= c.end and c.start <= x.time.end + gap` (inclusive; the same 2 h boundary as segmentation). The comparison is done in Python, independent of the `since`/`until` semantics. It matches on `icao24` only because events carry no entity id (no hex is shared by two entities [verified]). Returns `(kept, n_dropped)`.

Consequences, stated on purpose:
- (a) **No update path.** The stored event is the first-detection snapshot: `end` is stale and the track evidence may hold a single point when the aircraft was first seen (live: first poll gives `n = 1`, confidence minus 0.15). T07 should use `min_samples = 2` for live runs.
- (b) **Known limit:** if an aircraft stays for hours and then re-enters less than 2 h after its true end but more than 2 h after the stored (stale) `end`, a second event is emitted.
- (c) `run_detection` must be single-process: the guard is query-then-append and T01's flock protects only the append. Do not run it concurrently with another writer.
- (d) Re-running a backtest over the same data gives different ids (random ULIDs) but is idempotent by the guard (second run inserts 0). Evidence is written only for kept sightings, so re-runs and repeated live polls leave no orphan files (content-addressed files from a kept sighting are shared by sha256 anyway).

### E. `run_detection`
1. `sightings = find_sightings(states, watchlist, config)`.
2. `kept, dropped = (sightings, 0) if bypass_guard else suppress_continuations(sightings, store, config.gap)`.
3. `events = [build_event(s, ...) for s in kept]` with one shared `detected_at` (default `utcnow()` evaluated once) and `evidence` as given. **Evidence is written only here, for kept sightings.**
4. `related`: for each event, `store.query(EventFilter(type=[watchlist_flight], icao24=[event.subject.icao24]), limit=max_related).items` (newest first; the event is not stored yet, so its own id cannot appear); `event = event.model_copy(update={"related": [x.id for x in prior]})`.
5. `inserted = store.append(events)`; return `RunReport(candidates=len(sightings), suppressed_by_guard=dropped, inserted=inserted, events=events)`.
`run_detection` is the only function that touches the event store; `find_sightings` and `build_event` are testable without one.

## Data examples

**Watchlist rows** (from the real build, abridged, [verified] values):
| entity_id | registration_norm | registration_raw | icao24 | icao24_source | type_code | programs | ru_registration |
|---|---|---|---|---|---|---|---|
| ofac-47176 | RF82011 | RF-82011 | 15405b | tar1090-db-alias | A124 | [US-RUSHAR] | true |
| ofac-43162 | RF82041 | RF-82041 | 154079 | opensanctions | null | [US-RUSHAR] | true |
| ofac-43136 | RA76686 | RA-76686 | 152b8e | tar1090-db | IL76 | [US-RUSHAR] | true |
| NK-EW9zM3zYEaJ7d7vSfaQY6a | RA02791 | RA-02791 | 140ae7 | tar1090-db | H25B | [US-CYB] | true |
| NK-EW9zM3zYEaJ7d7vSfaQY6a | MVITO | M-VITO | 140ae7 | tar1090-db (inherited) | H25B | [US-CYB] | false |
| (a YV- entity) | YV3033 | YV3033 | null | null | null | [US-VEN] | false |

**Detector example (illustrative, synthetic input; not a real sighting).** A `scan` over recorded live rows: 202 samples (15 s) for `icao24 = 15405b`, state `registration = "RA-82011"`, `type_code = "A124"`, all airborne, 2026-11-28T09:12:40Z to 10:03:10Z, first sample 54.5120N 25.1204E (inside the region), run at 10:03:25Z. The watchlist row is `RF82011 / 15405b` (`tar1090-db-alias`). State registration `RA82011` differs from `RF82011` while the hex matches, so basis `hex_reregistered`: confidence 0.70 - 0.10 (alias) = **0.60**; no few-samples penalty. Score: 0.80 + 0.10 (airborne) + 0.05 (50.5 min >= 30 min) = 0.95. The id is `new_event_id(detected_at)`, so its ULID timestamp is the detection time 10:03:25Z (the file lands in `dt=2026-11-28`). `event.model_dump(mode="json")`, with placeholder evidence hashes that T09 would compute:
```json
{
  "id": "evt_01M8GSR3E8GJDE537A1GV2HVPD",
  "type": "watchlist_flight",
  "domain": "air",
  "time": {"start": "2026-11-28T09:12:40Z", "end": "2026-11-28T10:03:10Z", "detected_at": "2026-11-28T10:03:25Z"},
  "location": {"h3": "871f402a6ffffff", "point": [25.1204, 54.512], "geometry": null},
  "subject": {"kind": "aircraft", "icao24": "15405b", "registration": "RA-82011", "callsign": null,
              "type_code": "A124", "operator": null, "airfield": null},
  "score": 0.95,
  "confidence": 0.6,
  "baseline": null,
  "summary": "RA-82011 (A124; US-RUSHAR) on the sanctions watchlist seen in European airspace: 202 positions over 50 min, first near 54.51N 25.12E; matched by ICAO24 (registration differs); re-registered: listed as RF-82011, now RA-82011; hex inferred via RA/RF alias; Russian-registered",
  "evidence": [
    {"id": "ev1", "kind": "track",
     "uri": "evidence:sha256/7817bb812e82168bd48fe1ea6783078d42be37e8db9bdaafdac5c45804aca64f.geojson",
     "sha256": "7817bb812e82168bd48fe1ea6783078d42be37e8db9bdaafdac5c45804aca64f",
     "source": "adsb.lol", "captured_at": "2026-11-28T10:03:25Z"},
    {"id": "ev2", "kind": "watchlist_hit",
     "uri": "evidence:sha256/509bcf065e86b5932aa2aaa378974bb1bb987b01f328d47db2e88a0d93b1c4bf.json",
     "sha256": "509bcf065e86b5932aa2aaa378974bb1bb987b01f328d47db2e88a0d93b1c4bf",
     "source": "opensanctions", "captured_at": "2026-11-28T10:03:25Z"}
  ],
  "provenance": {"detector": "watchlist_flight@0.1", "run_id": "backtest-20261128T100325",
                 "sources": [{"name": "adsb.lol", "license": "ODbL-1.0", "retrieved_at": "2026-11-28T10:03:25Z"},
                             {"name": "opensanctions", "license": "CC-BY-NC-4.0", "retrieved_at": "2026-11-27T19:47:04Z"},
                             {"name": "tar1090-db", "license": "unstated (Mictronics / tar1090-db)", "retrieved_at": "2026-11-27T23:30:00Z"}]},
  "related": []
}
```
`h3 = 871f402a6ffffff` is `h3.latlng_to_cell(54.5120, 25.1204, 7)` [verified]. The ULID was produced by python-ulid for 2026-11-28T10:03:25Z (random part arbitrary). A historical (T02) run of the same aircraft has `registration = null`: basis `hex_only`, confidence 0.80 - 0.10 = 0.70, `subject.registration = "RF-82011"`, no re-registration hint.

**Synthetic replay example.** `python -m seclayer.detectors.watchlist_flight replay` at 2026-11-28T14:00:00Z yields one event with `run_id = "synthetic-20261128T140000"`, summary beginning `"SYNTHETIC: RA-82011 (A124; US-RUSHAR) on the sanctions watchlist seen in European airspace: 20 positions over 4 min, …"`, evidence sources `synthetic-replay` (track) and `synthetic-replay` (watchlist_hit), and `provenance.sources` containing `{"name": "synthetic-replay", "license": "synthetic", …}` besides `opensanctions` and `tar1090-db`. Basis `hex_reregistered`, confidence 0.60 (n = 20, alias penalty). No file is written under `data/states`. A second `replay` within 2 h without `--allow-repeat` prints `inserted=0`.

## Errors and edge cases
- Empty states, no listed aircraft, or an empty watchlist: `[]`. Missing required state column or naive `t`/`detected_at`: `ValueError`.
- Watchlist file missing: CLI exit 3 with the build hint; `load_watchlist` raises `FileNotFoundError`.
- Pseudo registrations (`TWR`; T03 nulls them) never match.
- Ground vehicles and parked aircraft in the region: kept; the summary says "on the ground" when no sample is airborne; no airborne bonus.
- A single stray or first-poll sample yields an event with confidence minus 0.15 and a one-point track that is never updated (consequence D(a)); live callers pass `min_samples=2`.
- A registration mapping to several hex values gives one row per hex (none today). A re-used registration is `reg_hex_conflict` (confidence 0.40, still emitted; the alerts app can filter with `min_confidence`).
- MLAT / TIS-B ghost positions are not filtered (`pos_type` ignored), a reason confidence never exceeds 0.95.
- Partial failure: a crash between evidence writes and `append` leaves orphan evidence files (harmless, content-addressed).
- OpenSanctions format change or truncated download: fewer than `MIN_ENTITIES` airplanes raises `WatchlistError` (exit 4) and the old watchlist stays. DB download problems: exit 3.
- Staleness: the list rarely changes (342 entities; sample `last_change` Jan 2026). Rebuild before the event; `retrieved_at` shows the age.
- **Limits to state in the pitch:** about 59% of the list (201 of 342) is watchable by hex, live and historical; the other 141 are registration-only and not reachable via the hex endpoint; OpenSanctions is CC BY-NC (no commercial use); the tar1090-db licence is unstated; adsb.fi is non-commercial; adsb.lol is ODbL (share-alike on a derived database); the region is approximate (Rhodes town and Braniewo notes above); alias-derived hexes are inferred.

## Tests
Command: `uv run pytest tests/detectors/test_watchlist_regions.py tests/detectors/test_watchlist_build.py tests/detectors/test_watchlist_flight.py`. No network (the build CLI smoke test passes local files); stores use `tmp_path`. About 21 tests. No `__init__.py` in `tests/detectors/`.

Fixtures: `tests/fixtures/watchlist/opensanctions_airplanes_sample.jsonl` (hand-built in the real record format, 7 airplanes plus one Company line plus one malformed line containing `"schema":"Airplane"`): E1 `names=["RF-82011"]`, `registrationNumber=["15405B"]`, US-RUSHAR; E2 `names=["RA-76686"]`, US-RUSHAR; E3 `names=["RA-02791","M-VITO"]`, `registrationNumber=["140AE7"]`, `country=["ru"]`, US-CYB; E4 `names=["YV3033"]`, `registrationNumber=["YV3033"]`, US-VEN; E5 `names=["MSN 550"]`, `registrationNumber=["2-WGLP"]`, US-IRAN; E6 `names=["M-SAAN"]`, `registrationNumber=["424B32"]`, US-CYB; E7 `names=["ZZ-AAA"]`, US-NK. `tests/fixtures/watchlist/aircraft_db_sample.csv`: `15405B;RA-82011;A124;10;ANTONOV An-124 Ruslan;;;`, `152B8E;RA-76686;IL76;00;ILYUSHIN Il-76/82;;;`, `140AE7;RA-02791;H25B;00;HAWKER BEECHCRAFT Hawker 750/850;;;`, `ABC123;ZZ-AAA;B738;00;TEST ONE;;ACME AIR;`, `ABC124;ZZ-AAA;B738;00;TEST TWO;;;`, `000001;;;10;;;Miscode - VARIOUS;`, one short garbage line. Detector tests build the watchlist with `build_watchlist(..., min_entities=1)` and states with a helper `make_states(rows)` through `conform`. Points: `VILNIUS = (25.2858, 54.6341)`, `MOSCOW = (37.62, 55.75)`.

`tests/detectors/test_watchlist_regions.py`
- `test_in_region_six_points`: Vilnius, Copenhagen (12.65, 55.62), Munich (11.79, 48.35) True; Moscow (37.62, 55.75), Kaliningrad (20.6, 54.9), Istanbul (28.8, 41.26) False.
- `test_region_mask_matches_in_region`: `region_mask` equals element-wise `in_region` for 50 fixed points; empty input gives `[]`.

`tests/detectors/test_watchlist_build.py`
- `test_normalise_and_alias`: `"ra-82011"` to `"RA82011"`, `" N 123 ab "` to `"N123AB"`, `""`/`None` to `None`; `RA82011` and `RF82011` alias each other, `EPICE` and `RA1` give `None`.
- `test_parse_and_db_load`: `parse_airplane_lines` returns 7 entities and `n_malformed == 1` (Company line skipped); `load_aircraft_db` gives the same result for the `.csv` and a gzipped copy, skips the garbage line, `000001` only in `by_hex`, `ZZAAA` maps to two records.
- `test_hex_resolution_hint_alias_inheritance`: E1 row `RF82011` has `icao24 == "15405b"`, `icao24_source == "tar1090-db-alias"`, `type_code == "A124"`, and exactly one row (hint equals DB hex adds none); E3 gives rows `RA02791` and `MVITO`, both `140ae7`, `countries == ["RU"]`; E6 `MSAAN` gets `424b32` with source `opensanctions`; E5 uses `2WGLP` from `registrationNumber` (no `MSN550`); `ru_registration` True for `RF82011`, False for `YV3033`.
- `test_unresolved_and_multi_hex`: E4 `YV3033` has `icao24` and `icao24_source` null; E7 `ZZAAA` yields two rows (`abc123`, `abc124`), `operator == "ACME AIR"` only on the first, and no inheritance (two hexes).
- `test_write_load_roundtrip_hexes_and_guard`: `write_watchlist` then `load_watchlist` equals the frame, `df.schema == WATCHLIST_SCHEMA`, unique and sorted; the sidecar has `opensanctions_license == "CC-BY-NC-4.0"` and the DB licence; no `*.tmp` left; `watchlist_hexes(df)` is sorted, unique, lowercase, non-null and equals `watchlist_hexes(data_dir=tmp)`; `build_watchlist` with default `min_entities` on the 7-entity fixture raises `WatchlistError`.
- `test_cli_build_smoke`: `main(["build", "--entities-file", F, "--aircraft-db-file", G, "--data-dir", tmp, "--min-entities", "1"])` returns 0 and creates both files; the same call without `--min-entities` returns 4 and leaves nothing new.

`tests/detectors/test_watchlist_flight.py`
- `test_basis_hex_and_reg_and_reg_only`: hex `152b8e` + registration `RA-76686` (5 samples at Vilnius): one event, confidence 0.90, `type == watchlist_flight`, `subject.kind == aircraft`; state `registration="YV3033"`, `icao24="0a0a0a"` (watchlist hex null): confidence 0.75 and `subject.icao24 == "0a0a0a"`.
- `test_basis_hex_only_historical`: registration column all null, hex `152b8e`: confidence 0.80, `subject.registration == "RA-76686"` (from the watchlist), `type_code == "IL76"`.
- `test_hex_reregistered_alias_and_conflict`: hex `15405b` with state registration `RA-82011`: basis `hex_reregistered`, confidence `0.70 - 0.10 = 0.60`, summary contains `re-registered: listed as RF-82011, now RA-82011`, `hex inferred via RA/RF alias` and `Russian-registered`, `subject.registration == "RA-82011"`; registration `RA-76686` with hex `ffffff`: `reg_hex_conflict`, confidence 0.40.
- `test_confidence_penalties_floor_cap`: E6 hex `424b32`, 5 samples: 0.80 - 0.10 = 0.70 and summary contains `hex taken from the sanctions record`; hex-only single sample: 0.65; `reg_hex_conflict` with one sample: clamped to 0.30; `DetectorConfig(confidence_cap=0.85)` with a `hex_and_reg` match: 0.85.
- `test_outside_region_and_reenter`: all samples at Moscow gives `[]`; samples Vilnius, then Moscow 20 min later, then Vilnius 40 min later: one event with `n == 2`, `time.end` = the last Vilnius sample, and a recording fake writer received only in-region rows.
- `test_gap_boundary`: two in-region bursts exactly 2 h apart give one event; 2 h 0 min 1 s apart give two; duplicate `(icao24, t)` rows (two sources) do not inflate `n`.
- `test_score_rules`: US-RUSHAR airborne 5 min = 0.90; airborne 60 min = 0.95; all `on_ground` = 0.80 (summary contains `on the ground`); US-VEN airborne = 0.70; a multi-programme entity takes the max; never above 1.
- `test_event_validates_baseline_none_and_provenance`: `Event.model_validate(e.model_dump())` passes; JSON has exactly the §4.2 top-level keys; `baseline is None`; `id` matches `new_event_id` format and its ULID time equals `detected_at`; `provenance.detector == "watchlist_flight@0.1"`; sources contain `adsb.lol` (ODbL-1.0), `opensanctions` (CC-BY-NC-4.0) and `tar1090-db` (unstated licence) without duplicates; unknown source `foo` gets `"unstated"`; `location.h3` equals `h3.latlng_to_cell(lat, lon, 7)` of the first sample; `1 <= len(summary) <= 500`, and a 60-long-programmes watchlist row keeps it at 500 with an ending `…`.
- `test_evidence_via_fake_writer`: a recording fake writer returns valid `Evidence`; ids `["ev1", "ev2"]`, kinds `[track, watchlist_hit]`; the `watchlist_hit` payload has keys `basis, entity_id, icao24, match, name, programs, registration_norm, source_url`; with `evidence=None` the list is empty.
- `test_guard_parametrised`: against an `EventStore(tmp_path)` holding an event for `15405b` over 09:00-10:00: (i) the same sighting again, `run_detection` gives `suppressed_by_guard == 1`, `inserted == 0` (ids of the two candidate sets differ); (ii) an overlapping window 09:30-10:30 is suppressed; (iii) a sighting starting exactly 2 h after the stored `end` is suppressed, 2 h 1 s after is inserted; (iv) a different icao24 is inserted. First `run_detection` on an empty store inserts 1.
- `test_guard_runs_before_evidence`: with a recording fake writer, a guard-suppressed sighting causes zero `put_*` calls; a kept sighting causes exactly two.
- `test_related_filled_from_store`: an older event for the same icao24 in the store; a new sighting 5 h later is inserted with `related == [older.id]`, at most `max_related` ids, newest first.
- `test_replay_labels_and_store`: `synthetic_replay_states(now)` has 20 rows, last `t == now`, `source == "synthetic-replay"`, all in region; running the replay path (`main(["replay", "--data-dir", tmp])` with the watchlist built from the fixtures plus an entry for `15405b`) inserts one event whose `provenance.run_id` starts with `synthetic-`, summary starts with `SYNTHETIC: `, `provenance.sources` contains `synthetic-replay` with license `synthetic`, evidence source `synthetic-replay`; nothing is written under `data/states`; a long summary still starts with `SYNTHETIC: `.
- `test_replay_repeat_flag`: a second `replay` without the flag reports `inserted=0`; with `--allow-repeat` it inserts a second event; `--hex` not in the watchlist returns exit 3.

## Out of scope
- A hand-curated list of Russia-linked airframes, the EU 833/2014 annex, national bans, or flagging every RA-/RF- registration. (A hex-block rule using Russia's ICAO24 allocation 140000-15FFFF [unverified] would work on T02 data without the DB.)
- Deriving ICAO24 from US N-numbers algorithmically (the DB has them).
- Updating an existing event when a sighting grows, or a "departed" event.
- Live polling of the hex endpoint, scheduling, webhooks, REST/MCP exposure of the watchlist (T07/T11/T12). T08 only provides `watchlist_hexes()`.
- Precise airspace boundaries; serial-number or model fuzzy matching; Sentinel image chips for this event type.
- Fetch caching, offline modes and refresh flags (see scope cuts).
- Changing the Contract or `pyproject.toml`.

## Decided (from the first review round; no longer open)
- Event ids use `new_event_id(detected_at)`; no deterministic ids; dedupe by the store guard only (Behaviour D).
- `baseline = None` for `watchlist_flight` (T01 already implements it).
- Demo: backtest scan over T02 history plus the synthetic replay CLI, labelled `synthetic-` / `SYNTHETIC: `.
- T07 does the adsb.fi hex polling using `watchlist_hexes()`; adsb.fi terms are non-commercial.
- The tar1090-db licence is unstated; recorded in provenance and limits.
- The approximate region is accepted.
- `event granularity`: one event per aircraft per sighting; the alerts app de-duplicates by `icao24` if an aircraft shuttles daily.

## Open questions
1. Whether to defer the `related` filling and re-registration hints if time runs short (the defer order is in Files).
2. Confirm that the replay may use `15405b` (RA-82011 / An-124, a real airframe on the OFAC list) as the demo aircraft; the output is labelled synthetic, but the name appears on screen. An alternative is a fictional hex added only in the fixture watchlist.

## Review
Verdict: CHANGES

Reviewed against the brief, the orchestrator decisions 1-8, CLAUDE.md §4 and the committed code (`models.py`, `store.py`, `filters.py`, `testing.py`, `evidence/`, `ingest/schema.py`, `ingest/writer.py`). The research is strong (the match-rate numbers, the matching bases, and the score and confidence tables are explicit and coherent). The spec is not implementable as written because of items 1-5, and it is far over the 2 h budget (item 6). Ranked by severity:

1. **[blocker] Deterministic ids contradict orchestrator decision 1.** Remove `deterministic_event_id`, Behaviour D, the "Deviation" bullet in B7, Open question 1, and the tests `test_deterministic_id_valid_and_stable`. Use `new_event_id(detected_at)` (from `seclayer.models`) for every event. Dedupe comes only from the store guard. Define the guard precisely, in this form: before `append`, for each candidate call `store.query(EventFilter(type=[EventType.watchlist_flight], icao24=[c.subject.icao24]), limit=MAX_LIMIT)` and drop the candidate if some existing event `x` satisfies `x.time.start - gap <= c.time.end and c.time.start <= x.time.end + gap` (gap = 2 h, inclusive, the same boundary as segmentation, where exactly 2 h stays one sighting). The existing `suppress_continuations` is already close; keep it. State these consequences: (a) no update path, so the stored event is the first-detection snapshot (a stale `end`, and a track that may hold a single point when the aircraft is first seen); (b) if the aircraft stays for hours and then re-enters less than 2 h after its true end but more than 2 h after the stored `end`, a second event is emitted (known limit, say so); (c) `run_detection` must be single-process for the query-then-append race (T01's flock protects only the append). Fix the Data example: the id's ULID timestamp is `detected_at` (10:03:25Z), not the sighting start, and drop the "partition dt=" remark about the sighting start. Rework `test_rerun_is_idempotent` to say "second run `inserted == 0` and `suppressed_by_guard == 1`, ids differ between the two candidate sets".

2. **[high] Evidence is written before the guard, so every live poll leaks files.** In B8 the evidence is written inside `detect_watchlist_flights`, and the guard runs afterwards. T07 will call `run_detection` every ~15 s. Each poll re-detects the ongoing sighting, writes a new track GeoJSON (a growing track has a new sha256 every time), and then the guard drops the event. That orphans one file per poll per aircraft. Restructure: split into `find_sightings(states, watchlist, config) -> list[Sighting]` (a frozen dataclass: key, window, basis, wl row, in-region rows), the guard (which needs only icao24 and the window), and `build_event(sighting, *, run_id, detected_at, evidence, watchlist_meta, ...) -> Event`. `detect_watchlist_flights` = find + build with no guard (backtests and tests). `run_detection` = find, guard, build (writing evidence only for kept sightings), related, append. Add a test: with a recording fake writer, a guard-suppressed sighting causes zero `put_*` calls.

3. **[high] Missing: `watchlist_hexes() -> list[str]` (decision 4).** Add to `seclayer/watchlist/` (re-exported in `__init__`): `watchlist_hexes(df: pl.DataFrame | None = None, data_dir: Path | None = None) -> list[str]` returning a sorted, unique list of the non-null `icao24` values (lowercase). With no arguments it loads the default `watchlist.parquet` through `Settings`. Also fix the honesty problem it exposes: line 36 says "about 59% of the list is detectable there, all of it live", and "all 342 still match on registration in live data". Under decision 4 T07 polls the hex endpoint only, so the 41% of rows without a hex (`reg_only`) can never be seen live, because the hex endpoint never returns them. State: live (hex polling) coverage = about 59%; `reg_only` is only reachable if T07 also polls by area, which is not planned. Add this to the limits and tell the pitch not to claim 342.

4. **[high] Synthetic replay fixture and CLI are not specified (decision 3).** Open question 3 only recommends them. Specify:
   - Fixture `src/seclayer/detectors/fixtures/watchlist_replay.json` or a builder function `synthetic_replay_states(now: datetime) -> pl.DataFrame` (preferred, no file): about 20 samples at 15 s for hex `15405b` (an entity actually in the built list), `registration="RA-82011"`, `type_code="A124"`, crossing the Vilnius region, `source="synthetic-replay"`, timestamps shifted so the last sample is `now`. The fixture must not be written to `data/states` (that would pollute T03 states and the backtest).
   - CLI `python -m seclayer.detectors.watchlist_flight replay [--data-dir PATH] [--hex HEX] [--allow-repeat]`.
   - Constraints: `provenance.run_id` starts with `synthetic-` (for example `synthetic-<UTC %Y%m%dT%H%M%S>`); the summary starts with `"SYNTHETIC: "` and the prefix is applied before the 500-char truncation, so it cannot be cut off; `provenance.sources` contains `Source(name="synthetic-replay", license="synthetic")`; evidence `source="synthetic-replay"`. Add a `synthetic: bool = False` argument to `build_event` (or derive it from `run_id.startswith("synthetic-")` and document that).
   - `--allow-repeat`: the guard would suppress the second injection within 2 h, which breaks repeat demo rehearsals. Specify that `replay` bypasses the guard when this flag is set (or picks another hex).
   - Tests: summary contains `SYNTHETIC`, run_id prefix, the event lands in the store, the second replay without the flag gives `inserted == 0`.

5. **[medium] Interface and typing errors against the real code.**
   - `Source("opensanctions", ...)` positional (B9) fails: pydantic `_Base` models take keywords only. Use `Source(name=..., license=..., retrieved_at=...)`.
   - The `run_detection` / CLI paths must build `EventStore(data_dir / "events")` and `EvidenceStore(data_dir / "evidence")` from `--data-dir`. State this (the constructors take the directory, not the data dir; `from_settings` ignores `--data-dir`).
   - B7 says the state registration "starts with RA-/RF-". The normalised value has no hyphen; use `reg_norm.startswith(("RA","RF"))`.
   - Step B3 compares `wl.icao24 == s.icao24` where `wl.icao24` may be null; say the comparison is null-safe (`fill_null(False)`) and describe the join (a cross join on the tiny post-prefilter frame is fine, or two keyed joins). "Join both ways" is ambiguous.
   - The cumulative-sum name should be `cum_sum` (Polars). Minor.
   - Add `.unique(subset=["icao24","t"])` before segmentation. The detector accepts raw frames that did not go through `scan_states`, and duplicates from two sources inflate `n` and the confidence.
   - `EvidenceWriter` Protocol and `put_json`/`put_track_geojson` kwargs match T09 (checked). `Location.from_point(lon, lat)`, `EventFilter(type=, icao24=)`, `MAX_LIMIT`, `EventPage.items` and `utcnow` all exist as used.

6. **[high] Scope far over 2 h; tests far over 15-20.** Files: 11 source/test files plus 2 fixtures, 4 CLIs/flags sets, about 60 tests (6 region, 21 build, 6 CLI, 28 detector). Required cuts (list them in the spec):
   - Drop the fetch cache machinery: `--offline`, `--refresh`, `--cache-dir`, the "newest cache on index failure" fallback, `max_age_h`, and the `.tmp`+`os.replace` for the DB. Keep: download the entities and the DB once into `<data-dir>/cache/watchlist/`, reuse them if present, and `--entities-file` / `--aircraft-db-file` for local files. Drop `test_fetch_*`, `test_write_failure_keeps_previous_files`, all of `test_cli.py` except one smoke test.
   - Collapse `watchlist/{schema,sources,build}.py` into one `watchlist/build.py` plus `__init__.py` and `__main__.py`. Drop `WatchlistMeta.from_json`/`to_json` complexity (a plain JSON dict is enough) and the detector module's own `main`, except the `replay` and `scan` subcommands in item 4.
   - Regions: cut the region test to 6 points (Vilnius, Copenhagen, Munich in; Moscow, Kaliningrad, Istanbul out). The 59-point test and the polygon-only claims go.
   - Detector tests to keep (about 12): hex_and_reg, reg_only, hex_only (historical), hex_reregistered hint, reg_hex_conflict, opensanctions-hex penalty plus few-samples floor, outside region, leaves-and-reenters, gap boundary (exactly 2 h vs 2 h 1 s), score rules, evidence via fake writer (also covers item 2), guard (idempotent rerun plus overlapping window plus gap boundary in one parametrised test), related, event validates and `baseline is None`. Build tests to keep (about 5): normalisation plus alias, parse and DB load, hex hint plus alias resolution plus inheritance, unresolved and multi-hex, write/load roundtrip. Replay: 1-2 tests. Total about 20.
   - If it still runs over, defer in this order: `related` filling (E3), `hex_reregistered` summary hints, the `types`/`operator` columns, the `source_url` column.

7. **[medium] File names and layout violate decision 8.** `tests/test_regions.py`, `tests/watchlist/test_build.py`, `tests/watchlist/test_cli.py` have generic basenames and sit in a new directory. Without `__init__.py`, `test_build.py`/`test_cli.py` can collide with other tasks' basenames under pytest's default import mode. Use `tests/detectors/test_watchlist_regions.py`, `tests/detectors/test_watchlist_build.py`, `tests/detectors/test_watchlist_flight.py` (add `test_watchlist_replay.py` if split), no `__init__.py`. Fixtures stay under `tests/fixtures/watchlist/`. Update the pytest command in Tests.

8. **[medium] pyproject (decision 7).** The Files section says the implementer moves `httpx` into dependencies and logs a Deviation. It is already there (`httpx>=0.27` in `dependencies`). Delete that sentence; T08 must not touch `pyproject.toml` or `uv.lock`.

9. **[medium] The RA/RF alias is not reflected in confidence.** The alias resolves RF-82011 to the hex of RA-82011 with `icao24_source = "tar1090-db"`, and the detector then treats it as a normal DB hex. But RA and RF are different registers (civil vs state/military) and the digits can in principle belong to different airframes. Mark it: `icao24_source = "tar1090-db-alias"`, apply the existing `opensanctions_hex_penalty` (or a separate `alias_hex_penalty = 0.10`) to hex-based bases for those rows, add a summary hint "hex inferred via RA/RF alias", and keep `tar1090-db` provenance for that source name. Update the schema comment, the `test_hex_from_db_via_alias` assertion and the Data example (row 1 and the confidence 0.70 would become 0.60). The other matching rules are sound (normalisation, 6-hex hint detection, M-VITO alias inheritance, one row per hex).

10. **[low] Smaller points.**
    - The spec's own claim "Rhodes is in the 35 inside points" does not hold for Rhodes town (28.23E 36.43N, outside the polygon; the airport at 28.09E is inside; I ran the polygon). The Kaliningrad cut-out box also excludes real Polish (Braniewo 19.83E 54.38N) and Lithuanian (Pagegiai 21.9E 55.14N) land. Both are covered by decision 6 (approximate region); just reword the "verified" claim to "approximate" and add the Rhodes and Braniewo notes to the limits.
    - Live note: the first poll that sees an aircraft emits the event with `n = 1` (confidence minus 0.15, a one-point track) and it is never updated. Mention in the limits and let T07 choose `min_samples=2`.
    - Tail pattern on `name`: `AN-124`-style type names match `^[A-Z0-9]{1,2}-[A-Z0-9]{1,5}$` and produce harmless junk rows with a null hex; mention or require the DB/hex to resolve before keeping a name-only candidate.
    - Runner is a second writer process next to the layer process (Contract §4.1 "single layer process owns all writes"). `EventStore` is flock-safe, but state that the CLI backtest must not run concurrently with the live runner.
    - Open questions 2, 5, 6 and 7 are decided (decisions 2, 5, 6, orchestration); rewrite them as "Decided: ..." lines, or delete them. Question 4 is decided too (decision 4).

### Round 2
Verdict: APPROVE (conditional on the binding implementer amendment A below; it is the orchestrator's decision (b), not a defect of the writer's work)

Issues 1-10 are resolved. I checked the revised text against `models.py`, `store.py`, `filters.py`, `evidence/store.py`, `ingest/schema.py` and `ingest/writer.py`: deterministic ids are gone and the guard is defined as asked (inclusive 2 h, icao24 only, Python-side); the guard runs before any evidence write (`find_sightings` / `suppress_continuations` / `build_event`, plus the `test_guard_runs_before_evidence` test); `watchlist_hexes()` exists and the 59% live-coverage claim is now honest; `Source(...)` uses keywords; the stores are built from `--data-dir`; the null-safe cross-join, `unique(icao24,t)` and `cum_sum` are in; test files are `tests/detectors/test_watchlist_*.py`; pyproject is untouched; the alias carries `tar1090-db-alias` with a 0.10 penalty (the Data example's 0.60 is arithmetically right); scope is cut to about 21 tests and one build module. Nothing new is broken, apart from the points below.

**A. Binding amendment (orchestrator decision b): the replay must use a fictitious airframe, not 15405b / RA-82011.** Replace every use of the real aircraft in the replay path (Interfaces `synthetic_replay_states` defaults, the `replay` CLI text, "Synthetic replay example", `test_replay_labels_and_store`, `test_replay_repeat_flag`, Open question 2). Required content:
- Constants: `SYNTHETIC_ICAO24 = "00ffee"`, `SYNTHETIC_REGISTRATION = "XX-SYN01"`, `SYNTHETIC_OPERATOR = "Synthetic Demo Operator"`, `SYNTHETIC_TYPE_CODE = "ZZZZ"` (or null). `synthetic_replay_states(now, *, n=20)` uses them; remove the `icao24`/`registration`/`type_code` parameters.
- Add a `synthetic: pl.Boolean` column to `WATCHLIST_SCHEMA`. `build_watchlist` always writes `False`. The replay builds an in-memory one-row frame (`entity_id="synthetic-demo-1"`, `registration_norm="XXSYN01"`, `registration_raw="XX-SYN01"`, `icao24="00ffee"`, `icao24_source="synthetic"`, `operator="Synthetic Demo Operator"`, `name="Synthetic demo aircraft"`, `programs=["SYNTHETIC"]`, `ru_registration=False`, `source_url=None`, `synthetic=True`). It is never written to `data/watchlist.parquet` and never appears in `watchlist_hexes()` output. The replay therefore does NOT load the real watchlist: delete `--hex`, and delete the "hex not in watchlist, exit 3" path and its test assertion.
- `build_event` treats `synthetic = wl["synthetic"] or run_id.startswith("synthetic-")`. For synthetic events: summary is `"SYNTHETIC: {label} ({type}; synthetic demo operator) fictitious aircraft, not a real sighting: {n} position(s) over {duration}, first near ...; matched by ICAO24 and registration"` (no "on the sanctions watchlist" wording, no RA/RF, alias or Russian hints), still prefixed before the 500-char truncation. `provenance.sources` contains ONLY `synthetic-replay` (license `synthetic`): no `opensanctions` and no `tar1090-db` source. Evidence `source="synthetic-replay"` for both items; the `watchlist_hit` payload has `"synthetic": true` and no OpenSanctions versions/licences.
- Score and confidence: basis `hex_and_reg` (states carry `XX-SYN01`), confidence 0.90 minus the few-samples rule (n = 20, none) = 0.90; `PROGRAM_WEIGHT` default 0.60 + airborne 0.10 = 0.70 (4 min < 30 min). Put these numbers in the example and tests. Operator comes from the synthetic row, so `subject.operator == "Synthetic Demo Operator"`.
- Tests: `test_replay_labels_and_store` runs `main(["replay", "--data-dir", tmp])` with no watchlist file present (it must still work) and asserts run_id prefix, `SYNTHETIC: ` summary start, sources == `[synthetic-replay]`, `subject.icao24 == "00ffee"`, nothing under `states/`, and that a freshly built real watchlist (fixture) contains no `synthetic=True` row and no `00ffee`. `test_replay_repeat_flag` keeps the guard/`--allow-repeat` assertions and drops the `--hex` one. The spec's Data example for the detector may keep 15405b only because it is a `scan` example of recorded data; but relabel it "illustrative layout, not a recorded sighting" so it is not read as a claim about the real aircraft.

**B. Implementer notes (minor, no re-review needed):**
1. `watchlist_meta` is a plain dict loaded from the sidecar, but the sidecar keys lack the OpenSanctions fetch time that B9 uses (`meta retrieved_at`). Add `opensanctions_retrieved_at` to the sidecar and use it for the `opensanctions` source; say that `scan` loads the sidecar with `json.loads` and passes it as `watchlist_meta` (a missing sidecar gives `None`).
2. Defer order, per orchestrator decision (a): `related` filling and the re-registration/alias hints are deferrable. They are now item (1) and (2) in the Files defer list; the orchestrator asked for them to be listed last, so reverse the list: (1) `source_url` column, (2) `type_code` and `operator` columns, (3) the alias and re-registration summary hints, (4) `related` filling. Never defer the guard, evidence ordering, synthetic labelling or the hex list.
3. Replace Open questions 1 and 2 by "Decided" lines (defer order per A/B2; fictitious replay airframe per A).
4. `related` is computed from the store only; two sightings of the same icao24 inside one backtest batch will not reference each other. Accept, and say so in one line.
5. The re-registration hint text also fires for alias-derived hexes (RA-82011 vs listed RF-82011), where it may be a register difference and not a real re-registration. Accept (the alias hint follows it), or word it "listed as ..., now ..." without "re-registered".
6. Realistic effort is still tight for 2 h (regions + build with a streamed download + detector + replay + about 21 tests). If it overruns, cut in the defer order above, then the `scan --states-glob` option, then the CLI smoke test.

## Deviations
- Nothing deferred: `source_url`, `type_code`/`operator`, the alias/re-registration hints and `related` filling are all implemented.
- Amendment A applied: `synthetic` column in `WATCHLIST_SCHEMA`, in-memory fictitious replay watchlist (`synthetic_watchlist`), no `--hex`, no real-watchlist load. Sidecar has `opensanctions_retrieved_at`; `scan` loads it via `load_watchlist_meta` (added to `watchlist/build.py`, not re-exported).
- `icao24_source` may also be `"synthetic"` (replay row only).
- Added `WatchlistSanityError(WatchlistError)` to map exit code 4; argparse errors exit 2 via `SystemExit`.
- `fetch_inputs` writes the filtered Airplane lines and the DB through `.tmp` + `os.replace` (so a cut download is never reused); `scan --states-glob` collects then `conform()`s the frame (no lazy prefilter).
- `build_event` takes `**kwargs` in the `EvidenceWriter` protocol for `put_track_geojson`; evidence ids are renumbered with `number_evidence` if the track is omitted.
- Replay summary text omits the wording "re-registered/alias/Russian" and the programs list, as Amendment A requires. Test count: 31 in `tests/detectors/` (spec said about 21; parametrised guard cases count separately).
- Real build 28 Nov 2026: 342 entities, 343 rows, 201 with icao24.
