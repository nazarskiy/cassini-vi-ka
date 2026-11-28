# T23 `watchlist_vessel` detector + port status
Status: done
Brief: A listed (sanctioned / shadow-fleet) vessel whose AIS position falls inside a monitored port zone yields one `watchlist_vessel` event per port visit (guarded against duplicates, with track + watchlist_hit evidence), plus a pure `port_status` function and a synthetic replay for the demo.

## Goal
Maritime counterpart of `watchlist_flight` (CLAUDE.md §4.5). Pure detector functions over vessel-state frames (T21), the vessel watchlist (T22) and port sites (T19); no live wiring (T24 owns the runner, `--demo-replay-vessel`, `/v1/status`, `events_24h`, `last_poll_at`). Mirror `src/seclayer/detectors/watchlist_flight.py` in structure, names and append/guard semantics. Read it first.

Depends on (names must be double-checked against the merged code before use, see "Dependency check"): T18 (`EventType.watchlist_vessel`, `SubjectKind.vessel`, `Subject.mmsi/imo/name/flag/port`, `Event.domain`, `EventFilter.mmsi/port`), T19 (`PortSite`), T21 (`scan_vessel_states` schema, static table), T22 (`seclayer.watchlist.vessels`).

## Files
- create: `src/seclayer/detectors/watchlist_vessel.py`
- create: `src/seclayer/detectors/port_status.py`
- create: `tests/detectors/test_watchlist_vessel.py`
- create: `tests/detectors/test_port_status.py`
- modify: nothing else. No evidence-store change: the vessel track GeoJSON is built in the detector and stored with `EvidenceStore.put_bytes` (the existing `put_track_geojson` is aircraft-shaped: it keys on `icao24`). No CLI in this task.

## Interfaces

### Input frames
- `states`: `pl.LazyFrame | pl.DataFrame`, T21 `POSITION_SCHEMA`: `mmsi:str, t:Datetime(us,UTC), lat, lon, sog, cog, heading, nav_status:Int8, source:str, retrieved_at`. Required columns: `mmsi, t, lat, lon` (else `ValueError("states missing required column: X")`); `t` must be tz-aware (else `ValueError`). Optional columns (`sog, cog, heading, nav_status, source`) are added as null (`source` as `"unknown"`) when absent, so tests may pass minimal frames.
- `static`: `pl.DataFrame`, T21 `STATIC_SCHEMA` (`mmsi, imo, name, callsign, ship_type, destination, draught_m, updated_at`). May be empty or lack columns (treated as "no static info").
- `watchlist`: `pl.DataFrame` from `load_vessel_watchlist` / `synthetic_vessel_watchlist` (T22 `VESSEL_WATCHLIST_SCHEMA`).
- `ports`: `Sequence[PortLike]`, any object with attributes `locode: str, name: str, lat: float, lon: float, radius_nm: float` (a `typing.Protocol` named `PortLike`; `seclayer.sites.PortSite` satisfies it; tests use a local frozen dataclass).

### watchlist_vessel.py
```python
DETECTOR_NAME, DETECTOR_VERSION = "watchlist_vessel", "0.1"
SYNTHETIC_RUN_PREFIX, SYNTHETIC_SOURCE, SYNTHETIC_SUMMARY_PREFIX = "synthetic-", "synthetic-replay", "SYNTHETIC: "
EARTH_RADIUS_NM = 3440.065
SOURCE_LICENSES = {"digitraffic": "CC BY 4.0", "synthetic-replay": "synthetic"}   # others -> "unstated"
OPENSANCTIONS_SOURCE = "opensanctions-maritime"        # license = seclayer.watchlist.build.OPENSANCTIONS_LICENSE

class PortLike(Protocol): locode: str; name: str; lat: float; lon: float; radius_nm: float

@dataclass(frozen=True)
class VesselDetectorConfig:
    visit_gap: timedelta = timedelta(hours=6)       # gap >= this between in-zone positions starts a new visit
    min_samples: int = 1
    continuation_horizon: timedelta = timedelta(hours=24)  # guard only: see suppress_continuations
    score_by_risk: Mapping[str, float] = {"sanction": 0.9, "shadow_fleet": 0.75}   # use MappingProxyType / field(default_factory)
    confidence_by_kind: Mapping[str, float] = {"mmsi+imo": 0.9, "imo": 0.75, "mmsi": 0.6}
    max_track_points: int = MAX_TRACK_POINTS_DEFAULT  # = seclayer.evidence.MAX_POINTS_PER_TRACK (500); must be >= 2
    def __post_init__(self): ...   # ValueError if max_track_points < 2 or min_samples < 1 or visit_gap/continuation_horizon <= 0

@dataclass(frozen=True)
class Visit:
    mmsi: str                      # AIS mmsi
    port: PortLike
    start: datetime; end: datetime # first / last in-zone position in the window, UTC
    n: int                         # in-zone positions after t-dedupe
    matches: tuple[VesselMatch, ...]     # non-empty, order from match_vessel
    static: Mapping[str, Any]      # latest static row for the mmsi as dict (empty dict if none): imo, name, callsign, ship_type
    entities: Mapping[str, Mapping[str, Any]]   # entity_id -> {"datasets": list[str], "source_url": str | None}
    rows: pl.DataFrame = field(repr=False)   # in-zone rows sorted by t, with extra column `dist_nm`

class EvidenceWriter(Protocol):
    def put_bytes(self, data: bytes, *, kind: EvidenceKind, ext: str, source: str, captured_at: datetime, evidence_id: str = "ev1") -> Evidence: ...
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime, evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...

@dataclass
class RunReport: candidates: int; suppressed_by_guard: int; inserted: int; events: list[Event]

# shared helpers (also imported by port_status.py)
def haversine_nm_expr(lat0: float, lon0: float) -> pl.Expr          # distance in nm from (lat0, lon0) to columns lat/lon
def static_lookup(static: pl.DataFrame) -> dict[str, dict[str, Any]] # mmsi -> latest static row (by updated_at; imo normalised with normalize_imo, invalid -> None)
def primary_match(matches: Sequence[VesselMatch], config=VesselDetectorConfig()) -> VesselMatch
def nav_text(nav_status: int | None) -> str | None

def find_visits(states, static, watchlist, ports, config=VesselDetectorConfig()) -> list[Visit]
def suppress_continuations(visits: Sequence[Visit], store: EventStore,
                           config: VesselDetectorConfig = VesselDetectorConfig()) -> tuple[list[Visit], int]
def build_event(visit: Visit, *, run_id: str, detected_at: datetime | None = None, evidence: EvidenceWriter | None = None,
                watchlist_meta: Mapping[str, Any] | None = None, config=VesselDetectorConfig(), synthetic: bool | None = None) -> Event
def detect_watchlist_vessels(states, static, watchlist, ports, *, run_id, detected_at=None, config=..., evidence=None, watchlist_meta=None) -> list[Event]   # find + build, no guard, no store
def run_detection(states, static, watchlist, ports, store: EventStore, *, run_id: str, evidence=None, detected_at=None,
                  config=VesselDetectorConfig(), watchlist_meta=None, max_related: int = 5, bypass_guard: bool = False) -> RunReport

def synthetic_vessel_replay_states(now: datetime, port: PortLike, *, n: int = 12) -> pl.DataFrame
def synthetic_vessel_static(now: datetime) -> pl.DataFrame          # one STATIC_SCHEMA row for the synthetic vessel
```
`watchlist_meta` is `load_vessel_watchlist_meta(data_dir)` (dict or None; keys used: `dataset_version`, `retrieved_at` (ISO string: parse it before using it as `Source.retrieved_at`), `license`). Evidence payloads take `retrieved_at` from meta, never from `utcnow`, and keep `detected_at` out, so reruns on identical inputs give identical sha256.

### port_status.py
```python
@dataclass(frozen=True)
class PortStatus:
    locode: str; name: str
    vessels_now: int; underway: int; at_anchor: int; moored: int
    watchlisted_now: list[dict[str, str | None]]      # [{"mmsi", "name", "risk"}], sorted by mmsi
    last_position_at: datetime | None                 # UTC
    def as_dict(self) -> dict[str, Any]               # /v1/status port entry minus last_poll_at/events_24h; last_position_at as ISO "…Z" or None

NOW_WINDOW = timedelta(minutes=15)
UNDERWAY_STATUSES = frozenset({0, 2, 3, 4, 7, 8}); ANCHOR_STATUSES = frozenset({1}); MOORED_STATUSES = frozenset({5})

def port_status(states_recent: pl.DataFrame | pl.LazyFrame, static: pl.DataFrame, watchlist: pl.DataFrame,
                ports: Sequence[PortLike], now: datetime, *, window: timedelta = NOW_WINDOW) -> list[PortStatus]
```
`as_dict()` keys: `locode, name, vessels_now, underway, at_anchor, moored, watchlisted_now, last_position_at` (T24 adds `last_poll_at`, `events_24h`).

## Behaviour

### Distance and zone
`haversine_nm_expr`: radians = deg*pi/180; `a = sin²(dlat/2) + cos(lat0)*cos(lat)*sin²(dlon/2)`, clipped to [0,1]; `d = 2*EARTH_RADIUS_NM*arcsin(sqrt(a))`. Inside the zone iff `d <= port.radius_nm` (inclusive). Null/non-finite lat/lon rows are dropped first.

### navStat wording
`nav_text(code)`: 0 "underway", 1 "at anchor", 2 "not under command", 3 "restricted manoeuvrability", 4 "constrained by draught", 5 "moored", 6 "aground", 7 "fishing", 8 "sailing"; anything else (9-14, null) -> `None` (the summary then omits the status). Decision: the user-facing trio is underway / at anchor / moored (codes 0, 1, 5); the rest are rare and kept literal. AIS status is self-reported and often stale (vessels at berth commonly report 0); the summary says what the vessel reported, not what it is doing.

### find_visits
1. Validate columns/tz (see Input frames); `lf = states.lazy()`; fill missing optional columns. Empty watchlist or empty `ports` -> `[]`.
2. `info = static_lookup(static)`; `index = build_vessel_index(watchlist)` (T22). Candidate MMSIs: distinct `mmsi` in `states` whose `mmsi` is in `index.by_mmsi` OR whose `info[mmsi]["imo"]` is in `index.by_imo`. Filter `states` to candidates *before* collecting (lazy filter with `is_in`), drop null lat/lon, `unique(["mmsi","t"], keep="first")` after sorting by `["mmsi","t","source"]` (nulls last). Nothing left -> `[]`.
3. For each candidate: `matches = match_vessel(index, mmsi, info.get(mmsi, {}).get("imo"))`. Empty -> skip. (Matching by MMSI, and by IMO via the static imo of that MMSI, is entirely `match_vessel`'s job; do not re-implement it.)
4. For each port (in `ports` order) compute `dist_nm = haversine_nm_expr(port.lat, port.lon)` on the candidate frame and keep `dist_nm <= radius_nm`. Ports are evaluated independently: a position inside two overlapping zones produces a visit for each port.
5. Per `(mmsi, port)`: sort by `t`; start a new segment where `t.diff() >= config.visit_gap` (exactly 6 h splits; 5 h 59 min does not). Each segment with `n >= config.min_samples` becomes a `Visit` (`start`/`end` = min/max `t`, `rows` as described). The gap is measured between consecutive *in-zone* positions, so a vessel that leaves and re-enters within 6 h stays one visit.
6. Return sorted by `(start, mmsi, port.locode)`.

### Score, confidence, primary match
- Per match: `score = config.score_by_risk[risk_class]` (unknown class -> 0.75), `confidence = config.confidence_by_kind[match_kind]`.
- Event `score` = max over matches; event `confidence` = max over matches (independent maxima, documented; all matches are listed in the evidence). Round to 3 decimals.
- `primary_match(matches)`: highest score, then highest confidence, then `entity_id` ascending. Used for name/flag/risk wording.

### Guard `suppress_continuations`
`reach = max(config.visit_gap, config.continuation_horizon)` (24 h by default). One store call per invocation (not per vessel): `store.query(EventFilter(type=[EventType.watchlist_vessel], mmsi=sorted(mmsis), port=sorted(locodes), since=min(v.start for v in visits) - reach), limit=MAX_LIMIT).items`, grouped in Python by `(x.subject.mmsi, x.subject.port)` (the mmsi x port cross-product is a superset; the Python check keeps it exact; `since` is exact because it matches `time.end >= since`). A visit is dropped when some stored event `x` of the same `(mmsi, port)` satisfies `visit.start - x.time.end < reach and x.time.start - visit.end < reach`. Returns `(kept, dropped_count)`; no visits -> no store call.

Why a horizon: the stored event's `time.end` is never extended, and a live run only sees a short lookback window (T24, e.g. 6 h), so a vessel moored for days would otherwise pass the 6 h rule again and again. Trade-off, stated in the module docstring: a genuine revisit within 24 h of the last stored event is folded into it (no new event); a continuous stay re-alerts at most once per ~24 h (a new event whose `time.start` is the start of the lookback window, only once the stored `time.end` is 24 h or more behind it). `visit_gap` still defines visits *inside* one window (`find_visits`); the horizon only affects the store guard. Re-running over the same or an overlapping window never duplicates.

### build_event
`detected_at = detected_at or utcnow()`. `rows = visit.rows.sort("t")`; last row = `rows.row(-1, named=True)`. `synthetic` default: any match `.synthetic` or `run_id.startswith(SYNTHETIC_RUN_PREFIX)`.
- `primary = primary_match(visit.matches)`; `st = visit.static`.
- `Event(domain="maritime", type=EventType.watchlist_vessel, id=new_event_id(detected_at), time=TimeInfo(start, end, detected_at), baseline=None, related=[])`.
- `location = Location.from_point(last["lon"], last["lat"])` (last in-zone point; h3 res 7 as the model does).
- `subject = Subject(kind=SubjectKind.vessel, mmsi=visit.mmsi, imo=st.get("imo"), name=st.get("name") or primary.name, flag=primary.flag, callsign=st.get("callsign"), port=visit.port.locode)`. `imo` is the AIS-static imo only (null when static has none; the list's imo is not asserted as observed). `flag` is the watchlist flag of the primary match (AIS has no flag; may be null).
- `dist = last["dist_nm"]`; `kind_word`: `st["ship_type"]` 80-89 "tanker", 70-79 "cargo ship", else "vessel"; `risk_word`: `sanction` "Sanctioned", `shadow_fleet` "Shadow-fleet". Summary (cap 500 chars, truncate with "…" like the precedent):
  `"{risk_word} {kind_word} {NAME} ({FLAG}) inside {port.name} port zone ({locode}), {dist:.1f} nm from port, {nav}"`, with ` ({FLAG})` omitted when flag is null and `, {nav}` omitted when `nav_text(last nav_status)` is None. NAME is upper-cased as stored. First letter of the whole sentence is already capital (risk_word); `kind_word` stays lower-case, e.g. `"Shadow-fleet tanker GEFEST (RU) inside Hamina port zone (FIHMN), 3.1 nm from port, at anchor"`. When `n` positions span time, nothing else is appended.
- Synthetic summary: `SYNTHETIC_SUMMARY_PREFIX + f"{NAME} (fictitious vessel, not a real sighting) inside {port.name} port zone ({locode}), {dist:.1f} nm from port, matched by {match_kind}"`.
- Evidence (only when `evidence is not None`; both written with `captured_at=detected_at`; finish with `number_evidence`):
  - `ev1` track (`EvidenceKind.track`, ext `geojson`, `put_bytes(canonical_json_bytes(geo), ...)`, `source` = most common non-null `source` in rows, `SYNTHETIC_SOURCE` when synthetic). `geo` = FeatureCollection with one Feature: geometry `LineString` of `[lon, lat]` rounded to 5 digits (`Point` when one position); `properties`: `mmsi, imo (static, may be null), name, callsign, port (locode), points_in, points_out, times` (ISO ms UTC via `iso_ms`), `sog_kn` (1 decimal or null), `nav_status` (int or null), `dist_nm` (2 decimals); top-level `"seclayer": {"version": 1, "downsampled": bool, "tracks_in": 1, "tracks_out": 1}`. If `n > config.max_track_points`, keep evenly spaced indices `sorted({round(i*(n-1)/(m-1)) for i in range(m)})` with `m = max_track_points` (first and last always kept).
  - `ev2` watchlist_hit (`put_json`, `kind=EvidenceKind.watchlist_hit`, `source=OPENSANCTIONS_SOURCE`, `SYNTHETIC_SOURCE` when synthetic): `{"mmsi", "static_imo", "match_kind": primary-best kind (the highest-confidence kind), "samples": n, "first_seen", "last_seen" (ISO Z), "port": locode, "matches": [{"entity_id","name","imo","mmsi","flag","risk_class","risk_tags":[…],"match_kind","datasets":[…],"source_url","imo_conflict": bool}], "watchlist": {"dataset_version","retrieved_at","license"} (from meta; omitted when meta is None), "synthetic": true (only when synthetic)}`. `matches` keep `match_vessel` order; `datasets`/`source_url` are looked up from the `watchlist` DataFrame by `entity_id` (first row) — so `build_event` needs the frame: store it on `Visit` as `entities: Mapping[str, Mapping[str, Any]]` (entity_id -> `{"datasets", "source_url"}`), filled in `find_visits`. `imo_conflict = static imo present and match.imo present and they differ` (evidence only; confidence is not changed).
  - A track-building failure (all rows invalid) is impossible after find_visits' filtering; no `EmptyTrackError` handling needed.
- Provenance: `detector = "watchlist_vessel@0.1"`, `run_id`; sources: for each distinct non-null row `source` a `Source(name, license=SOURCE_LICENSES.get(name, "unstated"), retrieved_at=max row retrieved_at if present else detected_at)`; plus `Source(OPENSANCTIONS_SOURCE, OPENSANCTIONS_LICENSE, retrieved_at=meta retrieved_at or primary watchlist row retrieved_at or detected_at)`. Synthetic: only the `synthetic-replay` source.

### run_detection
`find_visits` -> (`suppress_continuations(visits, store, config)` unless `bypass_guard`) -> `build_event` for kept visits only (evidence is written only for kept visits) -> `related`: ONE query `store.query(EventFilter(type=[watchlist_vessel], mmsi=sorted(kept mmsis)), limit=MAX_LIMIT)` before appending, grouped by `subject.mmsi` (any port), newest first, up to `max_related` ids per event (store only; same-batch events do not reference each other) -> `store.append(events)`. `RunReport(candidates=len(visits), suppressed_by_guard, inserted, events)`. Single process only (same assumption as the precedent).

### synthetic replay
- `synthetic_vessel_replay_states(now, port, n=12)`: DataFrame in `POSITION_SCHEMA` (build it with explicit schema from `seclayer.ingest.ais.normalize` if importable, else cast to the dtypes in "Input frames"). `mmsi = SYNTHETIC_MMSI` (T22), `n` rows 60 s apart, the last at `now` (ms precision like the precedent), `source = SYNTHETIC_SOURCE`, `retrieved_at = now`. Track: approach from due east of `port` at `0.6*radius_nm` to `0.2*radius_nm` along the parallel (`lat = port.lat`, `lon = port.lon + dist_nm/(60.04*cos(radians(port.lat)))`), linear in index; `sog` 4.0 falling to 0.0, `nav_status` 0 for the first `n-2` rows then 1 (at anchor); `cog` 270.0, `heading` 270.0. All rows are inside the zone.
- `synthetic_vessel_static(now)`: one row `mmsi=SYNTHETIC_MMSI, imo=SYNTHETIC_IMO, name="SYNTHETIC SEC-DEMO", callsign="SYNTH", ship_type=80, destination=None, draught_m=None, updated_at=now` in `STATIC_SCHEMA` dtypes. Together with `synthetic_vessel_watchlist(now)` this matches as `mmsi+imo` (score 0.9, confidence 0.9).
- T24 usage: `run_detection(synthetic_vessel_replay_states(now, port), synthetic_vessel_static(now), synthetic_vessel_watchlist(now), [port], store, run_id=f"{SYNTHETIC_RUN_PREFIX}{now:%Y%m%dT%H%M%S}", evidence=..., detected_at=now, bypass_guard=allow_repeat)`.

### port_status
1. Normalise inputs like `find_visits` (missing optional columns -> null; empty/None-like inputs allowed). `now` must be tz-aware (`ValueError`).
2. For each port (output order = `ports` order): rows with `now - window < t <= now` and `dist_nm <= radius_nm`. `vessels_now` = distinct `mmsi`. For each such mmsi take its latest in-window in-zone row (by `t`); count `nav_status` into `underway` / `at_anchor` / `moored` by the frozensets above. The three counts need not sum to `vessels_now` (aground, unknown, null status are only in `vessels_now`).
3. `watchlisted_now`: for each vessel in `vessels_now`, `match_vessel(index, mmsi, static imo)`; if non-empty: `{"mmsi": mmsi, "name": static name or primary.name, "risk": primary.risk_class}`; sorted by `mmsi`.
4. `last_position_at` = max `t` of any in-zone row in `states_recent` with `t <= now` (not limited to the window; `None` if none). `states_recent` is whatever slice T24 loads (e.g. the last 24 h).

## Data example
Port FIHMN (Hamina, 60.5636 N, 27.1789 E, 12 nm). Watchlist row: entity X, imo 9302139, mmsi 273272850, flag RU, risk_class shadow_fleet. Static: `273272850 -> imo 9302139, name GEFEST, ship_type 80`. Positions 09:00, 09:10, 09:20 UTC at +0.05 deg lat (3.0 nm), `nav_status` 0, 0, 1; a 04:00 position 25 nm away is ignored.
-> one Visit (start 09:00, end 09:20, n=3, match `mmsi+imo`) -> Event: `domain maritime`, `type watchlist_vessel`, `subject {kind vessel, mmsi 273272850, imo 9302139, name GEFEST, flag RU, callsign …, port FIHMN}`, `score 0.75`, `confidence 0.9`, `summary "Shadow-fleet tanker GEFEST (RU) inside Hamina port zone (FIHMN), 3.0 nm from port, at anchor"`, evidence `[ev1 track, ev2 watchlist_hit]`, provenance `watchlist_vessel@0.1` with sources `digitraffic` (CC BY 4.0) and `opensanctions-maritime`.

## Errors and edge cases
- Missing `mmsi/t/lat/lon` columns or naive `t`: `ValueError`.
- Empty states / watchlist / ports: `[]`, `RunReport(0,0,0,[])`; no store access.
- MMSI in several entities: one event, score/confidence maxima, all entities in `ev2.matches`.
- Same `(mmsi, t)` duplicated: one row kept (deterministic: by `source` ascending, nulls last).
- MMSI reuse: MMSI-only matches carry confidence 0.6 and `imo_conflict` when static contradicts.
- Static missing for the vessel: MMSI match only works; IMO-only watchlist rows cannot match; `subject.imo` null; name falls back to the watchlist name.
- No detection of AIS dark/spoofed vessels; position age is not checked (T24 chooses the window; a short live window yields thin one- or two-point tracks).
- Evidence write errors propagate (as in the precedent); the store is not touched in that case.

## Tests
Offline, synthetic frames, `tmp_path` for `EventStore(tmp_path / "events")` and `EvidenceStore(tmp_path / "evidence")`. Local helpers: `make_states(rows)` (rows `(mmsi, t, lat, lon, nav_status)` -> DataFrame in POSITION_SCHEMA dtypes), `make_static(...)`, a local frozen dataclass port (HAMINA FIHMN 60.5636/27.1789/12 nm; HELSINKI FIHEL 60.1699/24.9384/12 nm), small hand-built watchlist frames via `VESSEL_WATCHLIST_SCHEMA`. 1 nm of latitude = 1/60.04 deg.
`tests/detectors/test_watchlist_vessel.py`:
- `test_in_zone_vs_out_of_zone`: points at 11.9 nm and 12.1 nm from the port -> only the first is in `visit.rows`; a listed vessel with only out-of-zone points -> no event; an unlisted MMSI in zone -> no event.
- `test_visit_split_at_six_hours`: positions 00:00, 00:10, 06:10 (gap exactly 6 h) -> 2 visits; positions 00:00, 00:10, 06:09 (5 h 59 min) -> 1 visit; leaving the zone for 3 h and returning -> 1 visit.
- `test_two_ports_two_events`: positions in HAMINA and HELSINKI zones -> 2 events, `subject.port` differs.
- `test_no_duplicate_on_rerun`: `run_detection` twice on the same frame -> `inserted` 1 then 0 (`suppressed_by_guard` 1); positions 3 h after the stored `time.end` -> 0 inserted; positions 23 h after -> 0 (inside the 24 h horizon); positions 25 h after -> 1 (new visit); `bypass_guard=True` -> inserts again.
- `test_long_stay_live_windows`: a vessel in the zone every 10 min from 00:00 to 36:00 on day 0..1; for T = 01:00, 02:00, ..., 36:00 run `run_detection` on the window `[T-6h, T]` (positions with `t` in that range, `detected_at=T`). Exact rule: T=01:00 emits E1 (`time` 00:00-01:00); runs T=02:00..30:00 are suppressed (`visit.start - E1.end < 24 h`); T=31:00 has `visit.start` 25:00, i.e. exactly 24 h after E1.end, so it emits E2 (`time` 25:00-31:00); T=32:00..36:00 are suppressed against E2. Total exactly 2 events with those times.
- `test_guard_boundary`: with a stored event ending at E: a visit starting exactly `reach` (24 h) after E is kept, 23 h 59 min after is dropped; with `continuation_horizon=timedelta(hours=1)` (so reach = `visit_gap` = 6 h) a visit starting 6 h after E is kept and 5 h 59 min after is dropped. Also a stored event that starts after the visit (`x.start - visit.end < reach`) drops it.
- `test_guard_single_query`: wrap the store in a counting subclass/mock; 5 visits for 5 vessels and 2 ports -> exactly one `query` call in the guard and one in `related` (two total in `run_detection`); no visits -> zero calls.
- `test_config_validation`: `max_track_points=1` -> `ValueError`; `min_samples=0` -> `ValueError`.
- `test_min_samples`: `min_samples=3` drops a 2-position visit and keeps a 3-position one.
- `test_overlapping_zones`: two ports 10 nm apart with radius 12 nm, one position between them -> one event for each port with different `subject.port`.
- `test_static_latest_row_and_invalid_imo`: static with two rows for one mmsi (older imo A, newer imo B) -> `subject.imo == B`, match uses B; a static imo with a bad check digit/format -> treated as None (no IMO match, `subject.imo` null).
- `test_naive_t_raises`: tz-naive `t` -> `ValueError`.
- `test_guard_runs_before_evidence`: on the suppressed run the evidence directory gains no files.
- `test_imo_only_match_via_static`: watchlist row with imo only, AIS mmsi unknown to the list, static maps mmsi -> that imo -> event, `confidence 0.75`, `ev2.matches[0].match_kind == "imo"`; same frame with empty static -> no event.
- `test_mmsi_only_match_confidence`: watchlist row with mmsi only (imo null) -> `confidence 0.6`; with static imo conflicting with the row's imo -> still 0.6 and `imo_conflict true`.
- `test_mmsi_and_imo_confidence`: 0.9.
- `test_score_by_risk_class`: sanction 0.9, shadow_fleet 0.75.
- `test_multi_entity_score_max`: MMSI shared by a shadow_fleet entity and a sanction entity -> one event, score 0.9, confidence = max of kinds, `ev2.matches` has both.
- `test_event_fields_and_summary`: the data example: field-by-field asserts, summary string exact, `Event.model_validate_json(e.model_dump_json()) == e`, `location.point` equals the last in-zone point, `time.start/end`, `baseline is None`, provenance detector string and the two source names/licenses; missing flag drops " (RU)"; unknown nav_status drops the status.
- `test_nav_text`: 0/1/5 and None/15.
- `test_evidence_sha256_and_content`: both evidence items verify (`evidence_store.verify`, sha256 equals `hashlib.sha256(bytes)`); the track JSON is a FeatureCollection with a LineString whose coordinate count equals `n`, `properties.mmsi`, `times` ascending; `ev2` JSON contains entity ids, risk tags, datasets, source_url, match kinds, `watchlist.dataset_version`; ids are `ev1`, `ev2`; same input twice gives identical sha256 (determinism).
- `test_track_downsampled_keeps_first_last`: 1200 in-zone points with `max_track_points=500` -> 500 coordinates, first/last equal the originals, `seclayer.downsampled true`.
- `test_synthetic_replay_one_labelled_event`: `synthetic_vessel_replay_states(NOW, HAMINA)` with the synthetic static/watchlist -> exactly one event; summary starts with `"SYNTHETIC: "`, `run_id` starts with `synthetic-`, every position within the zone, provenance has only `synthetic-replay`, `ev2.synthetic` true; second call with the guard -> 0 inserted, with `bypass_guard=True` -> 1.
- `test_missing_columns_and_empty`: missing `lat` -> `ValueError`; empty states, empty watchlist, empty ports -> `[]` and `RunReport` zeros; minimal frame without optional columns works.
- `test_related_filled_from_store`: second visit (7 h later) lists the first event id in `related`.
`tests/detectors/test_port_status.py`:
- `test_counts_by_nav_status`: in HAMINA within 15 min: 2 underway (codes 0 and 8), 1 at anchor, 2 moored, 1 aground, 1 null-status -> `vessels_now 7`, counts `2/1/2`.
- `test_window_edges`: a position exactly 15 min old (`t == now - window`) excluded, 14 min 59 s included; a position after `now` excluded; out-of-zone vessel excluded.
- `test_latest_position_decides_status`: one vessel with an earlier status 0 and a later status 5 -> counted as moored only.
- `test_watchlisted_now`: a listed vessel (by mmsi) and one listed via static imo -> both in `watchlisted_now`, sorted by mmsi, `risk` is the primary class, name from static.
- `test_last_position_at`: older in-zone position outside the window -> `vessels_now 0` but `last_position_at` is its time; no positions -> `None`.
- `test_multiple_ports_order_and_empty`: output order equals `ports`; empty states -> zeros and `watchlisted_now == []` for every port; empty ports -> `[]`; naive `now` -> `ValueError`.
- `test_as_dict_shape`: keys exactly `locode, name, vessels_now, underway, at_anchor, moored, watchlisted_now, last_position_at`; JSON-serialisable; `last_position_at` ISO string ending `Z`.

## Out of scope
Live runner wiring, `--demo-replay-vessel` flag, `/v1/status`, `events_24h`, `last_poll_at`, site registry, alerts/UI, a CLI, AIS history backtest, `port_disruption`, `ais_gap`, spoofing detection, extending an existing event's `time.end`, flag derivation from MMSI MID, Copernicus chips for ports.

## Dependency check (implementer: verify against merged code before coding, record differences under Deviations)
- T18: `EventType.watchlist_vessel`, `SubjectKind.vessel`, `Subject.mmsi/imo/name/flag/port`, `Event.domain` accepting `"maritime"`, `EventFilter(mmsi=[…], port=[…])`, store columns for those fields. `Subject.callsign` already exists (v0).
- T19: module `seclayer.sites`, class `PortSite` attributes `locode, name, lat, lon, radius_nm` (spec says lat/lon fields, not `point`).
- T21: `seclayer.ingest.ais.normalize` `POSITION_SCHEMA`/`STATIC_SCHEMA` and `empty_positions/empty_static`; column names and dtypes as in "Input frames"; `nav_status` null for 15.
- T22: `seclayer.watchlist.vessels`: `build_vessel_index`, `match_vessel`, `VesselMatch`, `normalize_imo`, `synthetic_vessel_watchlist`, `SYNTHETIC_MMSI`, `SYNTHETIC_IMO`, `load_vessel_watchlist_meta` (meta keys `dataset_version`, `retrieved_at`, `license`); `seclayer.watchlist.build.OPENSANCTIONS_LICENSE`.
- Evidence: `EvidenceStore.put_bytes/put_json`, `canonical_json_bytes`, `iso_ms`, `number_evidence`, `MAX_POINTS_PER_TRACK` from `seclayer.evidence`; `EvidenceKind.track/watchlist_hit`. The alerts map (`src/alertsapp/static/app.js`) reads only `geometry` and labels tracks with `callsign||registration||icao24||'Track'`; vessel tracks carry `name` and `mmsi` in properties, and adding `name||mmsi` to the label chain is T25's job (no fake `icao24` key).

## Review
CHANGES

Blocking / likely bugs:
1. Guard re-fires on long stays (live use). The first event's `time.end` is never extended, so with a live run every minute and a 6 h lookback a vessel moored for days passes the guard again once `visit.start` (= window start, T-6 h) is 6 h or more after the stored `time.end`. Worked example: first event 09:00; at T=21:00 the in-window visit starts 15:00, so 15:00-09:00 >= 6 h and a duplicate event is emitted; then again about every 12 h. A tanker at berth is the main real case, so this spams alerts. Fix (pick one and put it in Behaviour + tests): (a) give `suppress_continuations` an optional `window_start` and treat a visit as a continuation when it is left-truncated (`visit.start - window_start < config.visit_gap`) and ANY prior event exists for (mmsi, port) whose `time.end >= window_start - 2*gap` — still stale-bound, so better (b): add `continuation_horizon: timedelta = timedelta(hours=48)` to `VesselDetectorConfig`, and let the guard suppress when `visit.start - x.time.end < max(gap, horizon)`, with the module docstring stating "a vessel returning within 48 h of the last stored event is not re-announced; a stay longer than 48 h gives one new event per ~48 h". (c) or extend `time.end` in the store (out of scope, so only if the orchestrator approves). I recommend (b). Add `test_long_stay_live_windows_no_duplicates`: 36 h of positions every 10 min fed as sliding 6 h windows every hour through `run_detection` -> exactly 1 event (b: up to the horizon).
2. Guard store query is one full-store scan per distinct (mmsi, port); a live run with many candidates (and every minute) multiplies this. Fix: one `store.query(EventFilter(type=[watchlist_vessel], mmsi=sorted(mmsis), port=sorted(locodes), since=min(v.start)-gap), limit=MAX_LIMIT)` per call and group in Python by (subject.mmsi, subject.port). `since` is exact for the rule above (matches `time.end >= since`). Note the cross-product of mmsi x port filter is a superset; the Python check keeps it correct. Same for `related` in run_detection: one query, not one per event.

Non-blocking:
3. Dependency names verified against the working tree: T18 present (`EventType.watchlist_vessel`, `SubjectKind.vessel`, `Subject.mmsi/imo/name/flag/port`, `Event.domain`, `EventFilter.mmsi/port`, store columns, validators `watchlist_vessel` -> domain maritime, vessel -> maritime) so the event validates; `Subject.flag` must be exactly 2 letters (watchlist flag is ISO2 or None, ok), `imo` must be 7 digits (static_lookup normalises, ok). T19 `PortSite` has lat/lon/radius_nm/locode/name (ok; `h3, added_at, source` extra). T21 schemas match "Input frames" (`ship_type` is Int16; `nav_status` Int8). T22 meta keys `dataset_version`, `license`, `retrieved_at` (ISO string) confirmed; parse `retrieved_at` before use as `Source.retrieved_at`.
4. Map: `src/alertsapp/static/app.js:58` labels a track with `props.callsign||registration||icao24||'Track'` and only reads `geometry`; vessel tracks render with `callsign` (from static) or the generic label, so add `name` to the Feature properties (already there) and note in Dependency check that T25 should add `props.name||props.mmsi` to the label chain. No fake `icao24` key needed.
5. `_indices` with `max_track_points=1` divides by zero in the downsample formula (`m-1`); require `max_track_points >= 2` (ValueError in the config `__post_init__`) or special-case.
6. Determinism holds: evidence bytes depend only on rows/meta (canonical JSON, sorted keys, `iso_ms`), `captured_at`/`detected_at` stay out of the payload, `put_bytes` is content-addressed. Say explicitly that `watchlist.retrieved_at` comes from meta (not `utcnow`) so reruns on the same inputs give the same sha. Event id ULID from `detected_at` matches the precedent (fine).
7. Haversine constant (3440.065 nm = 6371.0088 km / 1.852) and 60.04 nm/deg are consistent; the 11.9/12.1 nm boundary test is safe. `t.diff() >= gap` differs from the precedent's `>`; intended, tests cover the 6 h edge. `cum_sum` needs `fill_null(False)` on the first diff (as the precedent).
8. Missing tests: stale-end case (issue 1); `min_samples` > 1 drops a short visit; two overlapping zones for one position; static with several rows takes the latest `updated_at`; invalid static imo -> None; tz-naive `t` ValueError; `suppress_continuations` gap boundary (visit.start - x.end exactly 6 h -> kept, 5 h 59 min -> dropped).

### Round 2
APPROVE. Issue 1 resolved: `continuation_horizon` 24 h with `reach = max(gap, horizon)`; I re-derived the long-stay test: at T=01:00 E1 spans 00:00-01:00; for T in 07:00..30:00 the visit start is T-6 h, so `start - 1:00 < 24 h` holds and the run is suppressed (T=02..06 start at 00:00, also suppressed); at T=31:00 start is 25:00, exactly 24 h after E1.end, so E2 (25:00-31:00) is emitted; T=32..36 are suppressed against E2. Exactly 2 events, as claimed. Issue 2 resolved: one guard query with mmsi/port/`since=min(start)-reach` (`since` is inclusive, so the boundary is correct). Config validation (`max_track_points>=2`, `min_samples>=1`) and the missing tests (`test_guard_boundary`, `test_min_samples`, `test_config_validation`) are in. Nits for the implementer, not blocking: confirm the single `related` query in `run_detection` is described (grep showed only the guard query text); keep the docstring note that a genuine revisit within 24 h is folded into the old event.

## Deviations
Dependency check: all T18/T19/T21/T22/evidence names matched the committed code; no renames.
- Extra file `tests/detectors/vessel_helpers.py` (shared builders for the two test modules; `conftest.py` already puts the directory on `sys.path`).
- Track GeoJSON `sog_kn`, `nav_status`, `dist_nm`, `times` are per-point lists aligned with the coordinates (the spec was ambiguous for the first three).
- The spec's example IMO 9302139 fails the IMO check digit (`normalize_imo` returns None), so tests use valid IMOs 9074729 / 9176187.
- Zero-column states frames (e.g. `pl.DataFrame()`) count as empty; missing `retrieved_at` is filled with null (provenance then falls back to `detected_at`).
- Guard and `related` queries read one page (`MAX_LIMIT`), no cursor paging.
- Real-data check (scratch AIS ingest, 17 catalog ports, last 6 h): 12 nm 0 events, 30 nm 18 events (see report).
