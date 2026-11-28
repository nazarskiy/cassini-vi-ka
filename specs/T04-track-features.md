# T04 Track segmentation and manoeuvre features per airfield
Status: done
Brief: Polars module that turns state vectors near an airfield into per-aircraft track segments (arrival / departure / hold / go-around / diversion / overflight) and per-hour features (movements, holds, go-arounds, diversions, coverage) for the `airport_disruption` detector (T05). Works on 10 s history without heading and on 15 s live data.

**Size and split.** Too big for one 2 h task, so this file holds two tasks:
- **T04a (about 1.25 h, 15 tests marked `[a]`):** config, geometry, input normalisation, `data_intervals`, track splitting, kinematics, per-segment stats, arrival/departure/overflight classification, hourly features (movements, coverage), a stub `manoeuvres.py`, the public entry point, `tests/detectors/synth.py`.
- **T04b (about 1.5 h, 12 tests marked `[b]`):** holds, go-arounds, diversions in `manoeuvres.py`, classification priority, hourly manoeuvre counts. T04b starts after T04a is merged (it replaces the stub).

Revision 1 changes (reviewer items 1-18): reversal and other-field guards for diversions, gap tiers aligned with movement tiers, coverage columns and `data_intervals`, hold counting by overlap, trimmed tests. Segment and manoeuvre ids are deterministic within one call only; stability across overlapping windows is out of scope (see schema comments).

**Prototype check.** The thresholds below were prototyped in Polars 2.2.0 (scratch only, not in the repo) on the T00 heatmap slots for EKCH (60 km radius, 10 s steps) and on synthetic tracks. Reported numbers under "Data examples" and in the tests come from that run.

## Goal
Pure Polars functions that, for one airfield at a time:
1. clean and project the points near the airfield (heading is derived from consecutive positions, never read from `track_deg`);
2. split each aircraft's points into **segments** (one pass near the airfield) on coverage gaps and on ground-to-air transitions;
3. detect **arrivals and departures** (needed because a closure shows as movements dropping to about 0), **holds**, **go-arounds**, **diversions**;
4. output a `segments` table, a `manoeuvres` table (one row per hold / go-around / diversion, an addition to the brief so T05 and T09 get exact times and positions) and an `hourly_features` table per (airfield, UTC hour).

Everything must give the same flags for 10 s, 15 s and 20 s sampling (tested). Everything is time-based (seconds), never row-count-based.

## Files
- create: `src/seclayer/detectors/__init__.py` (docstring only; create if absent, T05/T08 may add exports)
- create: `src/seclayer/detectors/config.py` (`TrackConfig`, `DEFAULT_CONFIG`)
- create: `src/seclayer/detectors/schemas.py` (`SEGMENT_SCHEMA`, `MANOEUVRE_SCHEMA`, `HOURLY_SCHEMA`, `CLASSIFICATIONS`, empty-frame helpers)
- create: `src/seclayer/detectors/geometry.py` (local projection, Polars expression helpers)
- create: `src/seclayer/detectors/tracks.py` (T04a: `normalise_states`, `select_context`, `split_segments`, `add_kinematics`)
- create: `src/seclayer/detectors/movements.py` (T04a: `summarise_segments`, arrival/departure/overflight rules)
- create: `src/seclayer/detectors/manoeuvres.py` (T04a ships a stub returning empty frames; T04b implements)
- create: `src/seclayer/detectors/features.py` (T04a: `compute_features`, `compute_airfield_features`, `hourly_features`, `FeatureResult`)
- create: `tests/detectors/synth.py` (synthetic track generators, see Tests)
- create: `tests/detectors/test_tracks_segments.py`, `tests/detectors/test_tracks_movements.py`, `tests/detectors/test_tracks_manoeuvres.py`, `tests/detectors/test_tracks_features.py`
- modify: none
- depends on (both already committed or on disk): `src/seclayer/airfields.py` (`Airfield`, `MONITORED`; `Airfield` is `(icao, name, lat, lon, elev_ft: int, h3)`), `src/seclayer/ingest/schema.py` (`STATE_SCHEMA`, `conform`, `SchemaError`). T02 is not needed (tests are synthetic).
- `pyproject.toml` and `uv.lock` are NOT touched (`polars>=1.9` is already declared; no new dependency is needed).

Only `Airfield.icao`, `.lat`, `.lon`, `.elev_ft` are used. Tests build their own `Airfield` so they do not depend on the `MONITORED` coordinates.

Polars target: the installed 2.2.x (`uv.lock`). `pyproject.toml` pins `>=1.9`, but only APIs that exist in 2.2 are used; the behaviours below were run on 2.2.0 only.
- `expr.rolling_{sum,min,max}_by("t_ms", "480000i", closed="both").over("segment_id")` works with an Int64 `by` column and per-group windows. Do not pass `min_periods` or `min_samples` (the kwarg name differs between versions). There is no `rolling_count_by`: count rows with `pl.col("t_ms").is_not_null().cast(pl.Int32).rolling_sum_by(...)`.
- Forward-looking windows: rolling windows only look backwards, so reverse within each segment: sort by (`segment_id`, `-t_ms`), use `-t_ms` as the `by` column, compute, join back on (`segment_id`, `t_ms`).
- Bearing: `pl.arctan2(dx, dy).degrees()`. `pl.arctan2d` does not exist in 2.x. Float `%` is floor-modulo, so `((a + 540.0) % 360.0) - 180.0` wraps to [-180, 180).

## Interfaces

### Input contract
`states`: `pl.DataFrame | pl.LazyFrame` with the T03 `STATE_SCHEMA` (T02 output is the same). Columns used:
`icao24, t, lat, lon, alt_baro_ft, on_ground` (required), `callsign, registration, type_code` (optional, null if missing). All other columns (including `track_deg`, `gs_kt`, `baro_rate_fpm`, `nic`, `nacp`) are ignored.

Assumptions on T02 (heatmap decoding, to confirm in its review): `on_ground = True` for the heatmap code `alt == -123` (decoded `-3075 ft`) with `alt_baro_ft` null; `alt == -124` (decoded `-3100`) gives `on_ground = False` and `alt_baro_ft` null; invalid `gs` (`-1`) is null. In the sample, ground rows are mostly vehicles and parked aircraft; landing airliners only sometimes have an `on_ground` row (3 of the landings in the 15 Sep 20:00 slot, 30-50 s after a 383-533 ft row within 2 km). Most airliner tracks end at 375-600 ft above the field about 1.5-2.5 km from the reference point (low-level coverage loss). The landing rule therefore does not need `on_ground`; `"ground"` evidence is a bonus when present.

Rows may be unsorted and contain duplicates; the module sorts and dedupes.

### config.py
```python
@dataclass(frozen=True)
class TrackConfig:
    # --- context and cleaning
    r_context_km: float = 50.0          # only rows within this horizontal distance are used (input must cover >= this)
    baro_offset_ft: float = 0.0         # pressure altitude of the field minus its elevation; AGL = alt_baro - elev - offset
    max_speed_kt: float = 750.0         # implied-speed jump filter
    # --- segmentation
    gap_split_s: float = 60.0           # new segment if gap to previous row of the same aircraft exceeds this
    gap_split_low_s: float = 240.0      # larger tolerance when both rows are "low and near" (coverage hole on final)
    low_near_km: float = 15.0           # "near" for the low-gap rule; must be >= r_far_km so a bridged pass cannot be classed twice
    low_near_agl_ft: float = 3500.0     # "low" for the low-gap rule (on_ground rows count as low); must be >= far_agl_ft
    # --- heading
    min_step_s: float = 3.0
    max_step_s: float = 45.0
    min_step_m: float = 100.0           # shorter displacement gives no heading (hover, taxi)
    max_turn_rate_dps: float = 10.0     # larger apparent turn rate is treated as a glitch (dheading = null)
    # --- movements (T04a)
    r_near_km: float = 6.0              # tier 1 radius (evidence "track_near")
    near_agl_ft: float = 1500.0
    r_far_km: float = 15.0              # tier 2 radius (evidence "track_far"), for poor low-level coverage
    far_agl_ft: float = 3500.0
    approach_lookback_s: float = 300.0
    min_descent_ft: float = 800.0       # descent in the lookback before the last point, for an arrival
    min_climb_ft: float = 800.0         # climb in the 300 s after the first point, for a departure
    min_points: int = 3                 # airborne rows needed for any classification except "other"
    overflight_km: float = 30.0         # min distance for "overflight" (else "other")
    # --- holds (T04b)
    hold_window_s: float = 480.0
    hold_min_turn_deg: float = 360.0
    hold_min_agl_ft: float = 2000.0
    hold_max_agl_ft: float = 15000.0
    hold_max_extent_km: float = 25.0
    hold_max_r_km: float = 35.0         # a hold at 31-35 km can still end in an after_hold diversion (see div rule)
    hold_min_points: int = 12
    hold_merge_s: float = 120.0
    # --- go-arounds (T04b)
    ga_floor_agl_ft: float = 1500.0
    ga_max_dist_km: float = 8.0
    ga_lookback_s: float = 300.0
    ga_min_descent_ft: float = 800.0
    ga_min_inbound_km: float = 3.0
    ga_climb_window_s: float = 240.0
    ga_min_climb_ft: float = 1000.0
    ga_half_window_s: float = 60.0      # dip must be the lowest AGL within +-this
    ga_merge_s: float = 120.0
    # --- diversions (T04b)
    div_approach_km: float = 30.0
    div_max_agl_ft: float = 8000.0
    div_lookback_s: float = 600.0
    div_min_descent_ft: float = 1500.0
    div_min_inbound_km: float = 8.0
    div_exit_km: float = 40.0
    div_min_gain_km: float = 15.0
    div_min_reversal_deg: float = 100.0 # approach_abort: angle between inbound and outbound vector (straight tangential pass is about 0)
    div_other_field_km: float = 30.0    # 0 disables the guard: no diversion if the last row is this close to another monitored field ...
    div_other_field_agl_ft: float = 5000.0   # ... and below this AGL (heuristic; also hides true diversions to a nearby alternate)
    # --- hourly and coverage
    censor_s: float = 300.0             # segment ends/starts this close to a data-interval edge are flagged censored
    min_covered_frac: float = 0.95      # hour is `complete` when covered_frac >= this
    cov_low_agl_ft: float = 3000.0      # n_samples_low definition
    cov_low_km: float = 15.0
    cov_enroute_agl_ft: float = 20000.0 # n_samples_enroute definition

    def __post_init__(self) -> None: ...  # ValueError if: any value <= 0 (except baro_offset_ft, div_other_field_km which may be 0),
                                          # r_near_km >= r_far_km, near_agl_ft >= far_agl_ft,
                                          # low_near_km < r_far_km, low_near_agl_ft < far_agl_ft,
                                          # hold_max_r_km > r_context_km, div_exit_km > r_context_km,
                                          # gap_split_low_s < gap_split_s, min_step_s >= max_step_s, min_covered_frac > 1

DEFAULT_CONFIG: TrackConfig = TrackConfig()
```
Use `dataclasses.replace(cfg, ...)` to tune (T06 sweeps).

### schemas.py
```python
CLASSIFICATIONS: tuple[str, ...] = ("arrival", "departure", "go_around", "holding", "diversion_out", "overflight", "other")
# all datetimes are pl.Datetime("ms", "UTC"), all counts pl.Int32, text is pl.String (as in STATE_SCHEMA)

SEGMENT_SCHEMA: dict[str, pl.DataType] = {
  "segment_id": String,        # f"{airfield}:{icao24}:{first_row_unix_s}"; deterministic within one call only (the first row moves with
                             # the window start). T05/T07 must NOT dedupe across overlapping windows with it; use
                             # (airfield, icao24, kind, t_key rounded to 5 min)
  "airfield": String, "icao24": String,
  "callsign": String, "registration": String, "type_code": String,   # last non-null among airborne rows, nullable
  "t_first": Datetime, "t_last": Datetime,                      # first / last row of the segment (any row)
  "n_points": Int32, "n_airborne": Int32,
  "t_liftoff": Datetime,     # nullable: first anchor row (airborne, AGL known), set when departed
  "t_touchdown": Datetime,   # nullable: last airborne row with known altitude, set when landed
  "d_first_km": Float64, "d_last_km": Float64,                  # distance of first / last airborne row with known AGL (nullable)
  "agl_first_ft": Float64, "agl_last_ft": Float64,              # same rows (nullable)
  "min_dist_km": Float64, "t_min_dist": Datetime,               # closest approach over airborne rows
  "min_agl_ft": Float64,     # min AGL over airborne rows (nullable)
  "cum_turn_deg": Float64,   # sum of |dheading| over the segment, airborne rows only
  "median_step_s": Float64,
  "landed": Boolean, "departed": Boolean, "held": Boolean, "go_around": Boolean, "diverted": Boolean,
  "n_holds": Int32, "n_go_arounds": Int32,
  "movement_evidence": String, # nullable: "ground" | "track_near" | "track_far" (arrival evidence if landed, else departure evidence)
  "after_ground": Boolean,   # segment starts right after an on_ground row (touch-and-go, taxi then liftoff)
  "censored_start": Boolean, "censored_end": Boolean,
  "classification": String,    # one of CLASSIFICATIONS
}
MANOEUVRE_SCHEMA: dict[str, pl.DataType] = {
  "manoeuvre_id": String,      # f"{segment_id}#{kind}{n}", n = 1.. in time order per kind; same stability caveat as segment_id
  "segment_id": String, "airfield": String, "icao24": String, "callsign": String,
  "kind": String,              # "hold" | "go_around" | "diversion"
  "subkind": String,           # nullable: diversion only: "approach_abort" | "after_hold"
  "t_start": Datetime, "t_end": Datetime,
  "t_key": Datetime,         # time used for hour attribution (see Behaviour 9)
  "lat": Float64, "lon": Float64,                # position at t_key
  "dist_km": Float64,        # distance from the airfield at t_key
  "agl_ft": Float64,         # nullable
  "turn_deg": Float64,       # hold only: |signed cumulative turn| peak in the window
  "climb_ft": Float64,       # go-around only
  "censored_start": Boolean, # hold only (false otherwise): t_start - segment t_first < hold_window_s, i.e. the first window was not full,
                             # so t_start is slot/segment start + warm-up, not the real hold start
}
HOURLY_SCHEMA: dict[str, pl.DataType] = {
  "airfield": String, "hour": Datetime,            # hour start, UTC
  "arrivals": Int32, "departures": Int32, "movements": Int32,   # movements = arrivals + departures
  "holds": Int32,            # hold manoeuvres whose [t_start, t_end] overlaps the hour (stock: a 40 min hold shows in every hour it spans)
  "holds_started": Int32,    # hold manoeuvres with t_key in the hour (flow); sum over hours does not double count
  "aircraft_holding": Int32, # distinct icao24 among the holds counted in `holds` (the "N aircraft holding" number)
  "go_arounds": Int32, "diversions": Int32,   # by t_key
  "unique_aircraft": Int32,  # distinct airborne icao24 within r_context_km in the hour
  "n_samples": Int32,        # airborne rows within r_context_km
  "n_samples_low": Int32,    # airborne rows with agl <= cov_low_agl_ft and dist <= cov_low_km
  "active_bins_10m": Int32,  # 0..6, 10-minute bins of the hour with at least one airborne row (coverage proxy)
  "n_samples_ground": Int32, # on_ground rows within r_near_km, counted before ground-only segments are dropped (closure-invariant control)
  "n_samples_enroute": Int32,# airborne rows within r_context_km with agl >= cov_enroute_agl_ft (weaker control, also falls in a closure)
  "covered_frac": Float64,   # fraction of the hour inside data_intervals, 0..1
  "complete": Boolean,       # covered_frac >= min_covered_frac
}
def empty_segments() -> pl.DataFrame: ...
def empty_manoeuvres() -> pl.DataFrame: ...
def empty_hourly() -> pl.DataFrame: ...
```
T05 depends on these names and dtypes. Do not rename without updating T05's spec.

### geometry.py
```python
KM_PER_DEG: float = 111.195     # 2*pi*6371/360
def project_expr(lat0: float, lon0: float) -> tuple[pl.Expr, pl.Expr, pl.Expr]:
    """(x_km, y_km, dist_km) from columns lat/lon: x = (lon-lon0)*cos(lat0)*KM_PER_DEG, y = (lat-lat0)*KM_PER_DEG, dist = hypot.
    Equirectangular: error about 0.3 % at 55 N and up to about 1.4 % (0.7 km at 50 km) at 60 N (ENGM); harmless for these thresholds."""
def wrap180_expr(deg: pl.Expr) -> pl.Expr:   # ((deg + 540) % 360) - 180
```

### tracks.py (T04a)
```python
def normalise_states(states: pl.DataFrame | pl.LazyFrame, start: datetime | None, end: datetime | None) -> pl.DataFrame:
    """Select the used columns (missing optional ones become null), drop rows with null icao24/t/lat/lon, keep t in [start, end)
    if given, unique on (icao24, t) keeping the first, sort by (icao24, t). Raises ValueError listing missing required columns."""

DataInterval = tuple[datetime, datetime]     # (start, end) UTC, aware, start < end; "input data exists for [start, end)"
def normalise_intervals(intervals: Sequence[DataInterval] | None, start: datetime, end: datetime) -> list[DataInterval]:
    """Default [(start, end)]. Otherwise: validate (aware, start < end, else ValueError), clip to [start, end), sort, merge
    overlapping or touching intervals (next.start <= prev.end). Empty result is allowed (nothing covered)."""

def select_context(points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig) -> tuple[pl.DataFrame, int]:
    """Adds x_km, y_km, dist_km, t_ms (Int64 epoch ms) and agl_ft; keeps dist_km <= r_context_km;
    removes jump outliers. Returns (frame, n_jump_dropped)."""

def split_segments(points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig) -> pl.DataFrame:
    """Adds seg_no, segment_id, after_ground, step_s. Output sorted by (segment_id, t_ms)."""

def add_kinematics(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Adds heading_deg and dheading_deg (signed, wrapped, degrees) per row; null where undefined."""
```

### movements.py (T04a)
```python
def summarise_segments(points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig,
                       intervals: Sequence[DataInterval]) -> pl.DataFrame:
    """One row per segment that has at least one airborne row. Columns: SEGMENT_SCHEMA minus the manoeuvre-derived ones
    (held, go_around, diverted, n_holds, n_go_arounds, classification) which are filled by features.assemble_segments.
    Ground-only segments are dropped."""
```

### manoeuvres.py (T04b)
```python
class ManoeuvreResult(NamedTuple):
    manoeuvres: pl.DataFrame     # MANOEUVRE_SCHEMA
    approach_like: pl.DataFrame  # columns: segment_id, t_app (Datetime), n_app (Int32); diagnostics for diversions

def detect_manoeuvres(points: pl.DataFrame, segments: pl.DataFrame, airfield: Airfield, cfg: TrackConfig,
                      other_airfields: Sequence[Airfield] = ()) -> pl.DataFrame:
    """Returns MANOEUVRE_SCHEMA frame (holds, go-arounds, diversions). `points` is the output of add_kinematics,
    `segments` is the output of summarise_segments (needs landed, d_last_km, min_dist_km, t_min_dist).
    `other_airfields` feeds the diversion guard (Behaviour 8)."""
def detect_holds(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame: ...
def detect_go_arounds(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame: ...
def detect_diversions(points: pl.DataFrame, segments: pl.DataFrame, holds: pl.DataFrame, airfield: Airfield, cfg: TrackConfig,
                      other_airfields: Sequence[Airfield] = ()) -> pl.DataFrame: ...
```
T04a ships `detect_manoeuvres` returning `empty_manoeuvres()` so everything else runs.

### features.py (T04a)
```python
class FeatureResult(NamedTuple):
    segments: pl.DataFrame            # SEGMENT_SCHEMA
    manoeuvres: pl.DataFrame          # MANOEUVRE_SCHEMA
    hourly: pl.DataFrame              # HOURLY_SCHEMA, sorted by (airfield, hour)
    diagnostics: dict[str, dict[str, int]]   # keyed by ICAO; per airfield: n_input_rows, n_context_rows, n_jump_dropped, n_segments, n_ground_only_dropped, n_too_short
    points: pl.DataFrame | None       # annotated rows (segment_id, agl_ft, dist_km, heading_deg, ...) only if keep_points=True

def compute_airfield_features(states: pl.DataFrame | pl.LazyFrame, airfield: Airfield, *,
        config: TrackConfig = DEFAULT_CONFIG, start: datetime | None = None, end: datetime | None = None,
        data_intervals: Sequence[DataInterval] | None = None, other_airfields: Sequence[Airfield] = (),
        densify: bool = True, keep_points: bool = False) -> FeatureResult: ...

def compute_features(states: pl.DataFrame | pl.LazyFrame, airfields: Mapping[str, Airfield] | Iterable[Airfield] | None = None, *,
        config: TrackConfig = DEFAULT_CONFIG, start: datetime | None = None, end: datetime | None = None,
        data_intervals: Sequence[DataInterval] | None = None,
        densify: bool = True, keep_points: bool = False) -> FeatureResult:
    """Runs compute_airfield_features per airfield (default seclayer.airfields.MONITORED) and concatenates; for each field the
    other fields of the same call are passed as `other_airfields`. An aircraft near two airfields appears in both result sets
    (segment_ids differ by the airfield prefix).

    `data_intervals`: UTC ranges for which input data exists. T06 builds it from the per-slot `_meta.json` that T02 writes
    (covered time range of each fetched slot), T07 from the poller's uptime. T04 never reads files. Default: [(start, end)]."""

def hourly_features(points: pl.DataFrame, segments: pl.DataFrame, manoeuvres: pl.DataFrame, airfield: Airfield,
        cfg: TrackConfig, start: datetime, end: datetime, intervals: Sequence[DataInterval], densify: bool,
        ground_rows: pl.DataFrame | None = None) -> pl.DataFrame: ...
def assemble_segments(segments: pl.DataFrame, manoeuvres: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Fills held, go_around, diverted, n_holds, n_go_arounds, classification (priority in Behaviour 8)."""
```
All stage functions are pure (no I/O, no globals). `start`/`end` are timezone-aware UTC; naive datetimes raise `ValueError`.

## Behaviour

### 1. normalise_states
Select columns, add missing optional ones as null, cast to the T03 types. Drop rows with null `icao24`, `t`, `lat`, `lon`. If `start`/`end` are given keep `start <= t < end`; else `start = min(t)`, `end = max(t)` (empty input: both `None`). Dedupe on (`icao24`, `t`), sort.
`intervals = normalise_intervals(data_intervals, start, end)` is computed once per call in `compute_airfield_features` and used for censoring and `covered_frac`. Data rows outside every interval are not removed (the caller is trusted); they only do not count as covered time.

### 2. select_context
1. Cheap bbox prefilter: `|lat - lat0| <= r_context_km / 111.195`, `|lon - lon0| <= r_context_km / (111.195 * cos(lat0))`.
2. `x_km, y_km, dist_km = project_expr(...)`; keep `dist_km <= r_context_km`.
3. `t_ms = t.dt.epoch("ms")`.
4. `agl_ft = alt_baro_ft - elev_ft - baro_offset_ft` where `on_ground` is false and `alt_baro_ft` is not null; else null. Negative AGL is allowed (field elevation and QNH error); do not clip.
5. Jump filter, per `icao24` over time-sorted rows: `speed_prev` = implied speed (kt) from the previous row, `speed_next` = implied speed to the next row (`1 km/s = 1943.84 kt`). Drop a row only if both exceed `max_speed_kt` (one displaced point creates two fast steps). Count the drops. Rows with `dt <= 0` cannot occur after dedupe.
The radius filter comes before splitting, so an aircraft leaving and re-entering the radius becomes two segments through the gap rule.

### 3. split_segments
Per `icao24`, time-sorted:
1. `gap_s` = seconds since the previous row (null for the first).
2. `low_near(row)` = `dist_km <= low_near_km` and (`on_ground` or `agl_ft <= low_near_agl_ft`); rows with airborne and null AGL are not low_near.
3. `threshold = gap_split_low_s` if `low_near(row) and low_near(prev)` else `gap_split_s`.
4. New segment when `gap_s` is null, or `gap_s > threshold`, or (`on_ground` of the previous row and not `on_ground` of this row): the last case splits a landing-taxi-gate-liftoff sequence into two segments, so a transponder that stays on across a turnaround does not merge two flights. `after_ground` marks segments that start this way.
5. `seg_no = cumsum(new)` per aircraft; `segment_id = f"{airfield.icao}:{icao24}:{unix_s of the segment's first row}"`.
6. `step_s` = seconds to the previous row inside the same segment.
Why the low rule: low-level coverage drops out near the runway; a go-around dipping into the coverage hole would otherwise be cut in two and lost. A 60 s gap at altitude is a real coverage break. The low-gap region (`low_near_km`, `low_near_agl_ft`) is deliberately the same as or larger than the movement tier 2 region (`r_far_km`, `far_agl_ft`), enforced in `TrackConfig`: otherwise a hole starting inside tier 2 but outside the low-gap region would split a track into two segments that are both classed `landed` (or both `departed`).

### 4. add_kinematics
Per segment, time-sorted:
1. `dx, dy` (km) to the previous row; `step_m = hypot * 1000`.
2. `heading_deg` = `pl.arctan2(dx, dy).degrees()` mod 360, only if both this row and the previous one are airborne and `min_step_s <= step_s <= max_step_s` and `step_m >= min_step_m`; else null.
3. `dheading_deg` = `wrap180(heading - previous heading)` (null if either is null); set to null if `|dheading| / step_s > max_turn_rate_dps`.
4. Heading from positions is used for every source, live or history, so both behave identically. `track_deg` is ignored.
Resolution: with 10 s steps a standard-rate turn gives 30 degrees per step; with 15 s steps 45 degrees; far below the 180 degree wrap ambiguity.

### 5. summarise_segments (movements, T04a)
Let `air` = airborne rows (`on_ground` false), `anchor` rows = airborne rows with non-null AGL.
Per segment compute: `n_points`, `n_airborne`, `t_first`, `t_last`, last non-null `callsign/registration/type_code`, `min_dist_km` and `t_min_dist` over `air`, `min_agl_ft`, `cum_turn_deg = sum(|dheading_deg|)` over `air`, `median_step_s`, `d_first_km/agl_first_ft` of the first anchor row, `d_last_km/agl_last_ft` and `t_last_anchor` of the last anchor row, `pre_max` = max AGL over anchor rows with `t >= t_last_anchor - approach_lookback_s`, `post_max` = max AGL over anchor rows with `t <= t_first_anchor + approach_lookback_s`, `ground_after` = any `on_ground` row with `dist_km <= r_near_km` after the last airborne row, `censored_start` = `t_first` lies within `censor_s` after the start of any data interval, `censored_end` = `t_last` lies within `censor_s` before the end of any data interval (touching intervals were merged, so a slot boundary inside contiguous coverage is not an edge).
Segments with `n_airborne == 0` are dropped (counted in `n_ground_only_dropped`).

**landed** (arrival) = `n_airborne >= min_points` and `pre_max - agl_last_ft >= min_descent_ft` and (`d_last_km <= r_far_km and agl_last_ft <= far_agl_ft`).
- Aircraft that continue flying beyond that point have a later airborne row, so by construction the last anchor row is the end of the pass. A coverage hole on final of up to `gap_split_low_s` is bridged by the splitter.
- `movement_evidence` = `"ground"` if `ground_after`; else `"track_near"` if `d_last_km <= r_near_km and agl_last_ft <= near_agl_ft`; else `"track_far"`.
- `t_touchdown = t_last_anchor`.
- Censored ends still count as landed (an aircraft below 1500 ft within 6 km and descending lands in over 95 % of cases; T05 can drop `censored_end` segments).

**departed** = `n_airborne >= min_points` and `post_max - agl_first_ft >= min_climb_ft` and `d_first_km <= r_far_km and agl_first_ft <= far_agl_ft`.
- Evidence (only if not landed): `"ground"` if `after_ground and d_first_km <= r_near_km`; else `"track_near"` / `"track_far"` as above on the first anchor row.
- `t_liftoff` = time of the first anchor row (airborne row with known AGL).
A segment can be both (a touch-and-go without a ground row); then `movement_evidence` describes the arrival.

`overflight_candidate` = `min_dist_km <= overflight_km`. Segments with fewer than `min_points` airborne rows are `too_short` (counted, classified `other`).

### 6. detect_holds (T04b)
Window `W = hold_window_s` (480 s: a standard hold with 1.5-2 min legs is 5-6 min per circuit, plus margin). Per segment, rolling over time (`closed="both"`):
- `turn = rolling_sum_by(dheading_deg.fill_null(0), W)` (signed: a racetrack turns the same way twice, so one circuit sums to about 360 degrees; an approach turn sums to under about 270).
- `npts` = rolling count of rows; `agl_min`, `agl_max` = rolling min/max of `agl_ft`; `ext` = `hypot(rolling_max(x)-rolling_min(x), rolling_max(y)-rolling_min(y))`.
Row flagged when all of: `|turn| >= hold_min_turn_deg`, `npts >= hold_min_points`, `agl_min >= hold_min_agl_ft`, `agl_max <= hold_max_agl_ft`, `ext <= hold_max_extent_km`, `dist_km <= hold_max_r_km` (null comparisons are false).
Group flagged rows into runs per segment: a new run starts when the gap to the previous flagged row exceeds `hold_merge_s`. One run is one hold:
- `t_start` = first flagged row, `t_end` = last flagged row, `t_key = t_start`, `turn_deg` = max `|turn|` in the run, `agl_ft` = median AGL, `lat/lon/dist_km` at the first flagged row, `censored_start` = `t_start - segment t_first < hold_window_s` (the first window was not full: the hold start is only known as "not before the segment/slot start plus warm-up". The 22 Sep 19:05:00 hold times in the Data examples are slot start + 300 s for this reason, not real hold starts).
- **Known double count:** at altitude a coverage gap over `gap_split_s` starts a new segment, and both halves of one long hold can carry a full 360 degrees, giving two hold rows. Accepted and documented. `aircraft_holding` (distinct `icao24`) is unaffected; T05 should use it for the "N aircraft holding" statement.
- **Known bias:** the flag appears when the first full 360 degrees is complete, so `t_start` lags the true hold start by about one circuit (4 min in the tests), and `t_end` is up to about W/2 later than the true end. Documented, not corrected.
Why these defaults: the 2000 ft floor excludes traffic circuits and approach turns (pattern height 1000-1500 ft); the 15000 ft ceiling excludes en-route loitering; the 25 km extent excludes long gentle turns; the 35 km radius (`hold_max_r_km`) keeps holds inside the range where `after_hold` diversion detection works (`min_dist_km <= hold_max_r_km`). All are T06-tunable.

### 7. detect_go_arounds (T04b)
Per segment, with backward windows for lookback and forward windows (reversed trick) for the climb. A row is a **dip candidate** when all hold:
1. `agl_ft` is not null and `<= ga_floor_agl_ft` and `dist_km <= ga_max_dist_km`.
2. It is the lowest AGL within `[t - ga_half_window_s, t + ga_half_window_s]` (`<=` both the backward and forward rolling min).
3. Descent before: `max agl in [t - ga_lookback_s, t] - agl >= ga_min_descent_ft`.
4. Inbound: `max dist in [t - ga_lookback_s, t] - dist_km >= ga_min_inbound_km`.
5. Climb after: `max agl in [t, t + ga_climb_window_s] - agl >= ga_min_climb_ft`.
6. No ground contact: count of `on_ground` rows in `[t, t + ga_climb_window_s]` is 0.
Cluster candidates (new cluster when more than `ga_merge_s` after the previous); one go-around per cluster at its lowest-AGL row: `t_start = t_end = t_key`, `agl_ft`, `dist_km`, `lat/lon`, `climb_ft` = (5) value.
A departure is not a dip (no descent before). A touch-and-go with an `on_ground` row is not a go-around (the dip row has null AGL); it counts as one arrival and one departure through the ground-to-air split.
If the dip falls in a coverage hole bridged by the low-gap rule it is still found, as long as the rows around the hole satisfy 3-5.

### 8. detect_diversions and classification (T04b)
**approach_like rows** (per row, backward window `div_lookback_s`): `dist_km <= div_approach_km`, `agl_ft <= div_max_agl_ft`, `max agl - agl >= div_min_descent_ft`, `max dist - dist_km >= div_min_inbound_km`. `t_app` = first such row per segment.
**reversal** (per segment, approach_abort only): `inbound` = vector from the position at `t_app` to the position at `t_min_dist`, `outbound` = vector from `t_min_dist` to the last airborne row (both in x/y km); `reversal_deg` = angle between them in [0, 180] (`arccos` of the normalised dot product, clipped; if either vector is shorter than 1 km the segment fails the reversal test). A straight tangential pass is about 0 degrees, the abort-and-turn-away test track is about 180.
**diverted** (per segment) = not `landed` and no `on_ground` row within `r_near_km` and `d_last_km >= div_exit_km` and `d_last_km - min_dist_km >= div_min_gain_km` and one of:
  - `approach_abort`: `approach_like` and `min_dist_km <= div_approach_km` and `reversal_deg >= div_min_reversal_deg`;
  - `after_hold`: `held` and `min_dist_km <= hold_max_r_km`.
- **Other-field guard (heuristic, `other_airfields`):** not diverted if the last airborne row is within `div_other_field_km` of any other monitored field and below `div_other_field_agl_ft` AGL (AGL relative to that field's elevation is not used; the row's baro altitude minus this field's elevation is, an approximation). Needed because EBBR and EBLG are about 70 km apart and the 50 km radii overlap, so a flight landing at the other field leaves the radius descending. Trade-off: it also hides a true diversion to a nearby monitored alternate (EBBR to EBLG). `div_other_field_km = 0` disables it; T06 decides.
- `d_last_km` is the last airborne row; since rows beyond `r_context_km` are cut, an aircraft that leaves the radius ends at about 50 km.
- `subkind = "approach_abort"` if the approach rule fired, else `"after_hold"`.
- `t_key = t_min_dist`; `t_start = min(t_app, t_min_dist)` for `approach_abort` and `min(hold.t_start, t_min_dist)` for `after_hold` (the closest approach often precedes the first full hold circuit, so `t_start <= t_key` must be forced); `t_end = t_last`; `lat/lon/dist_km` at `t_min_dist`.
- An open hold at the data edge (still circling at 30 km) is not a diversion because `d_last_km < div_exit_km`.
- Landing at another field that ends low and short of 40 km is not a diversion for the same reason.
**Limit:** diversions decided before the aircraft descends within 30 km (cruise-level re-routes) are invisible. The hourly drop in `unique_aircraft` and movements is the only signal there. State in the pitch.

**assemble_segments:** `held = n_holds > 0`, `go_around = n_go_arounds > 0`, `diverted` as above; `classification` by priority: `diversion_out` > `arrival` (landed) > `departure` (departed) > `go_around` > `holding` (held) > `overflight` (`min_dist_km <= overflight_km`) > `other` (also all `too_short`). Flags are independent of the label: a hold that ends in a landing is `arrival` with `held = true`.

### 9. hourly_features
- Grid: if `densify`, every hour `h` from `floor(start, 1h)` while `h < end_excl`, where `end_excl = end` when the caller passed `end`, else `floor(max(t), 1h) + 1h` (so a row at exactly 20:00:00 yields hour 20). If not `densify`, only hours with any data. `start`/`end` default to the data extent.
- Attribution:
  - `arrivals` by `t_touchdown` (landed segments), `departures` by `t_liftoff` (departed), `go_arounds` and `diversions` by `manoeuvres.t_key`; a flight is counted in the hour of its key event, not of its first row.
  - **Overlap rule for holds:** a hold row counts in `holds` for every hour `[H, H+1h)` with `t_start < H + 1h and t_end >= H`. `aircraft_holding` = distinct `icao24` among the hold rows counted in that hour. `holds_started` counts by `t_key` (= `t_start`) only. Summing `holds` over hours double counts long holds by design (it is a stock like the Contract's "14 aircraft holding").
  - `movements = arrivals + departures`.
- Coverage columns from `points` (rows within `r_context_km`):
  - `unique_aircraft`, `n_samples` (airborne rows), `n_samples_low` (airborne, `agl_ft <= cov_low_agl_ft`, `dist_km <= cov_low_km`), `active_bins_10m`;
  - `n_samples_ground` = `on_ground` rows with `dist_km <= r_near_km`, taken from `select_context` output **before** ground-only segments are dropped;
  - `n_samples_enroute` = airborne rows with `agl_ft >= cov_enroute_agl_ft`.
- `covered_frac` = (seconds of the hour inside the merged `intervals`) / 3600; `complete = covered_frac >= min_covered_frac`. An hour with no data in a covered interval still reports `complete = true` (a real quiet or closed hour); an hour outside every interval reports `covered_frac = 0`, `complete = false`.
- Missing hours are filled with zeros and `covered_frac`/`complete` computed.
- **T05 rule (documented here, applied there):** *closure* = `movements` low while `n_samples_ground` stays near its baseline (ground rows are closure-invariant: parked aircraft and vehicles keep transmitting); `n_samples_enroute` is a secondary control (it also falls somewhat in a closure, because traffic is re-routed). *Outage* = `complete = false`, or `n_samples_ground` and `n_samples_enroute` fall with `movements`. Never raise an event from an incomplete hour.

### 10. compute_airfield_features order
`normalise_states` -> `normalise_intervals` -> `select_context` (keeps the ground rows for `n_samples_ground`) -> `split_segments` -> `add_kinematics` -> `summarise_segments` -> `detect_manoeuvres` -> `assemble_segments` -> `hourly_features`. Empty input at any stage returns schema-correct empty frames (plus densified zero hourly rows when `start`/`end` are given).

## Data examples
Reference results of the prototype with `DEFAULT_CONFIG` on the T00 EKCH heatmap slots (all points within 60 km, cut to 50 km by the module; elevation 17 ft; slots are 30 min, so `complete = false` in a one-hour grid):

| Slot (UTC) | arrivals | departures | holds | diversions | go-arounds | unique_aircraft |
|---|---|---|---|---|---|---|
| 2025-09-15 19:00 (baseline Monday) | 9 | 8 | 0 | 0 | 0 | 34 |
| 2025-09-15 20:00 | 18 | 3 | 0 | 0 | 0 | 33 |
| 2025-09-22 19:00 (closure from about 18:30) | 1 | 0 | 3 | 2 | 0 | 15 |
| 2025-09-22 20:00 | 0 | 0 | 0 | 0 | 0 | 8 |

The prototype also ran with the revised defaults (`low_near_km 15`, `low_near_agl_ft 3500`, `hold_max_r_km 35`): the table is unchanged. The reversal and other-field guards were not part of that run; the two 22 Sep diversions are after-hold diversions, which need neither.
Coverage controls measured by the reviewer on the same four slots (50 km radius): ground rows within 6 km 104 / 106 / 98 / 97 (constant through the closure), airborne rows at AGL >= 20000 ft 101 / 107 / 43 / 74, low rows (<= 3000 ft, <= 15 km) 249 / 378 / 20 / 0. So `n_samples_ground` is the closure-invariant control; `n_samples_enroute` and the low rows fall with the closure.
Movements collapse and holds/diversions appear on the closure evening, with none of either in the baseline slots. The three 22 Sep holds start at 19:05:00, 19:05:00 and 19:04:50 (turn 554, 588 and 711 degrees at 4900-7000 ft AGL); two of those aircraft left the radius (diversions, last distance 49 and 48 km) and one landed at 19:25:10 after 20 minutes of holding (ground truth times are only +/-30 min, T00 section 2). The baseline slots flag no hold or go-around.

**One segment** (15 Sep, 4cacc9, heatmap 10 s steps, no heading in the input; it descends from 7725 ft at 43.7 km to 525 ft at 2.2 km):
```
input (excerpt): t=19:00:00 d=43.7km alt=7725 | 19:02:00 d=31.2km alt=5450 | 19:06:30 d=8.6km alt=1650 | 19:08:30 d=2.2km alt=525   (52 rows, last at 19:08:30)
segment_id        EKCH:4cacc9:1757962800     classification arrival     landed true
t_first/t_last    2025-09-15T19:00:00Z / 19:08:30Z      n_airborne 52      t_touchdown 19:08:30Z
d_last_km 2.17    agl_last_ft 508 (alt 525 - 17)        pre_max 3933 (max AGL in the last 300 s) -> descent 3425 ft >= 800
movement_evidence track_near (2.17 km <= 6 and 508 <= 1500)     cum_turn_deg about 81     held/go_around/diverted false
```
**Hourly row** (synthetic closure test, hour 19:00): `arrivals 0, departures 0, movements 0, holds 3, holds_started 3, aircraft_holding 3, go_arounds 0, diversions 2, unique_aircraft 5, n_samples 361, n_samples_low 0, active_bins_10m 6, n_samples_ground 0, n_samples_enroute 0, covered_frac 1.0, complete true`.

## Errors and edge cases
- Missing required column: `ValueError` naming it. Naive `start`/`end`: `ValueError`. Invalid `TrackConfig`: `ValueError`.
- Empty input or no rows within the radius: empty `segments`/`manoeuvres`, zero-filled `hourly` if `start` and `end` were given or inferable, else empty `hourly`. Never an exception.
- Airborne rows with null altitude (heatmap code `-124`) stay in the track (heading, distance, coverage) but have null AGL and are ignored by every altitude rule.
- Ground-only segments (vehicles, parked aircraft) are dropped and counted; they never enter `unique_aircraft` or the sample counts.
- MLAT or jumpy positions: jump filter only. Rows are not filtered on `pos_type`.
- Duplicate rows (same `icao24`, `t`) and unsorted input: normalised first.
- Segments that touch an edge of a data interval are flagged `censored_start`/`censored_end`; they are still counted. A missing T02 slot or a live feed outage is expressed by the caller through `data_intervals`; hours with `complete = false` must not raise events. Without `data_intervals` the whole `[start, end)` counts as covered, so a missing slot is then indistinguishable from a closure (T05 must pass intervals).
- Sampling: any step between `min_step_s` and `max_step_s` gives a heading. Rows 45 s or more apart give null heading but still count for the time-based windows.
- QNH: heatmap altitude is pressure altitude. AGL error is about 27 ft per hPa from 1013 hPa, up to about +/-800 ft at 983-1043 hPa. The tier thresholds keep at least a 500 ft margin; `baro_offset_ft` allows a per-run correction.
- Known false-positive sources: low general-aviation circuits above 2000 ft (hold), repeated GA training approaches (go-around), a hold split by a coverage hole (double `holds` count, not `aircraft_holding`). The baseline normalises constant noise; T06 tunes the rest.
- Overlapping contexts: EBBR and EBLG are about 70 km apart and `r_context_km` is 50, so the circles overlap. A flight can appear in both result sets; arrivals/departures stay correct (they need a low, near last/first row). Diversion false positives from tangential or other-field passes are limited by the reversal rule and the other-field guard (Behaviour 8). `unique_aircraft` of the two fields share aircraft; do not add them.

**Open questions:**
1. T04 adds a `manoeuvres` table and `diagnostics`/`points` to the output beyond the two tables in the brief. Confirm (no Contract change).
2. T03's spec still describes its own `ingest/airfields.py` (coordinates from memory), but only `src/seclayer/airfields.py` exists in the repo. T04 imports only the latter.
3. T02 must confirm the `on_ground`/null-altitude/null-`gs` decoding assumed above.
4. The first-circuit lag of hold `t_start` (about 4 min) affects hour attribution near an hour boundary; accepted.
5. No QNH source; `baro_offset_ft` stays 0 by default. A METAR feed is out of scope.
6. `data_intervals` come from T02's per-slot `_meta.json` (covered time range) and, live, from T07's poller uptime; T06/T07 specs must pass them. T04 does not read `_meta.json`.
7. The other-field guard suppresses real diversions to a nearby monitored alternate (EBBR to EBLG). Keep default 30 km, or set `div_other_field_km = 0` and rely on the reversal rule alone? T06 decides on the backtest.

## Tests
`tests/detectors/synth.py` (test helper, built first). Tests import it as `from synth import ...` (no `__init__.py` under `tests/`, pytest prepend import mode puts `tests/detectors` on `sys.path`). All positions use the same local projection as `geometry.project_expr`, so km offsets are exact.
```python
UTC = timezone.utc
T0 = datetime(2025, 9, 22, 19, 0, 0, tzinfo=UTC)
TEST_FIELD = Airfield(icao="TEST", name="Test field", lat=55.6181, lon=12.6508, elev_ft=17, h3=h3.latlng_to_cell(55.6181, 12.6508, 7))
def field_at(icao: str, x_km: float, y_km: float, elev_ft: int = 17) -> Airfield: ...   # another field offset from TEST_FIELD
def kinematic_track(icao24: str, *, x_km: float, y_km: float, heading_deg: float, speed_kt: float, agl_ft: float,
                    cmds: Sequence[tuple], step_s: float = 10.0, t0_s: float = 0.0, callsign: str | None = None) -> pl.DataFrame:
    """Integrates at 1 s. cmds: ("straight", seconds, climb_fpm) | ("turn", degrees, rate_dps, climb_fpm) [+ right, - left]
    | ("gap", seconds) (aircraft keeps flying, no rows during the gap, next row emitted when it ends). Emits a row at t0_s (may be
    negative) and then every step_s. alt_baro_ft = agl + 17, gs_kt = speed, on_ground False, other columns null.
    Returns a STATE_SCHEMA frame via `conform()`; `source` is set to "test" because `conform` requires it."""
def waypoint_track(icao24: str, waypoints: Sequence[tuple[float, float, float, float]], step_s: float = 10.0,
                   drop_between_s: tuple[float, float] | None = None) -> pl.DataFrame:
    """waypoints = (t_s, x_km, y_km, agl_ft), linear interpolation, rows every step_s from the first to the last t.
    drop_between_s = (a, b) removes rows with a < t < b (a coverage hole)."""
def with_ground_rows(df: pl.DataFrame, n: int, step_s: float = 10.0, dx_km: float = 0.01) -> pl.DataFrame: ...  # n on_ground rows after the last row (alt null)
def make_states(*tracks: pl.DataFrame) -> pl.DataFrame: ...   # concat
```
`CIRCUIT = [("straight",60,0), ("turn",180,3,0), ("straight",60,0), ("turn",180,3,0)]` (4-minute racetrack, standard-rate turns).
All tests use `TEST_FIELD` and `DEFAULT_CONFIG` unless stated, via `compute_airfield_features(..., start=T0 - 1 h, end=T0 + 2 h)` unless a test needs other windows. Expected values come from the prototype run (revised defaults) or follow by hand from the rules; the implementer records any mismatch in Deviations.

**T04a tests (15)**

`tests/detectors/test_tracks_segments.py` (6)
1. `[a] test_input_forms_and_normalisation`: the approach track of test 7 duplicated and shuffled, passed as `LazyFrame`, with random `track_deg` values, and with every 5th airborne row's `alt_baro_ft` set to null: every variant gives the same single segment, same `landed` (`True`), no error (dedupe, sort, LazyFrame, no `track_deg` dependency, null altitude rows ignored).
2. `[a] test_jump_outlier_dropped`: approach track with row 20 displaced by +0.1 degrees latitude (about 11 km, inside the 50 km radius, implied speed about 4000 kt): 1 segment, 66 airborne rows (67 minus 1), `landed` true, `diagnostics["TEST"]["n_jump_dropped"] == 1`.
3. `[a] test_gap_rules` (parametrised):
   - high-altitude hole: `kinematic_track(x_km=-50, y_km=10, heading 90, 450 kt, agl 35000, [straight 100 s, gap 120, straight 100 s])` gives 2 segments with different ids;
   - bridged on final: approach `[straight 600 s -430 fpm, gap 120, straight 10 s]` from x=-50 km, 140 kt, agl 5000 gives 1 segment, `landed` true;
   - 60/70 s boundary: `waypoint_track` at FL350 with rows at 0..100 s, then 160 s (gap 60 s, no split), then 230 s (gap 70 s, split) gives 2 segments;
   - ground-to-air: approach, 3 `on_ground` rows, then a climb-out gives 2 segments, the second with `after_ground` true.
4. `[a] test_gap_bridged_at_tier2_edge`: `waypoint_track([(0,-50,0,8000),(500,-14,0,3300),(660,-2.5,0,450)], drop_between_s=(500, 600))`: the last row before the 100 s hole is at 14 km and 3300 ft AGL (inside tier 2, outside the old 12 km / 2500 ft bridge): 1 segment, `landed` true, hourly `arrivals == 1` (not 2).
5. `[a] test_heading_wrap_across_north`: `kinematic_track(heading 350, 200 kt, agl 4000, [turn 360 at 3 dps])`: `cum_turn_deg` between 330 and 360 (no 360-degree jumps at north).
6. `[a] test_config_validation`: `TrackConfig(r_near_km=20)` (>= `r_far_km`), `gap_split_s=0`, `hold_max_r_km=60`, `low_near_km=10` (< `r_far_km`), `low_near_agl_ft=3000` (< `far_agl_ft`), `min_covered_frac=1.5` each raise `ValueError`; `div_other_field_km=0` is valid.

`tests/detectors/test_tracks_movements.py` (4)
7. `[a] test_approach_and_departure_sampling` (parametrised over `step_s` 10, 15, 20):
   - approach `kinematic_track("a00001", x_km=-50, y_km=0, heading 90, 140 kt, agl 5000, [straight 660 s, -400 fpm])`: 1 segment, 67 airborne rows at 10 s, `landed` true, `movement_evidence == "track_near"`, `d_last_km` 2.5 (+/-0.3), `agl_last_ft` 600 (+/-30, +/-60 at 20 s), `classification == "arrival"`, `departed/held/go_around/diverted` false, `cum_turn_deg < 1`, `t_touchdown == last row`, `censored_end` false; with `end` set 100 s after the last row `censored_end` is true and `landed` still true;
   - departure `kinematic_track("a00002", x_km=2, y_km=0, heading 90, 160 kt, agl 450, [straight 400 s, +2500 fpm])`: `departed` true, `classification == "departure"`, `t_liftoff == first row`, `d_first_km` 2.0, `landed` false.
8. `[a] test_ground_rows`: the approach plus 3 `on_ground` rows after the last airborne row: `landed` true, `movement_evidence == "ground"`, `cum_turn_deg` unchanged versus without ground rows; a track of only `on_ground` rows yields no segment and `n_ground_only_dropped == 1`.
9. `[a] test_touch_and_go_counts_arrival_and_departure`: the `go_around_and_leave` waypoints of test 20 (named explicitly) with the row at t=650 replaced by an `on_ground` row (alt null): 2 segments; hourly `arrivals == 1`, `departures == 1`, `go_arounds == 0`.
10. `[a] test_classification_other_cases` (parametrised): FL350 at `y_km=10`: `classification == "overflight"`, `min_dist_km` 10.0 (+/-0.2), no flags; same at `y_km=40`: `"other"`; 2 airborne rows low near the field: `"other"`, `n_too_short == 1`; descending track ending at 31 km and 180 ft AGL: `landed` false.

`tests/detectors/test_tracks_features.py` (5)
11. `[a] test_hour_grid_and_attribution`: (a) approach whose last row is 18:59:50 counts in hour 18, one ending 19:00:00 counts in hour 19; (b) `start=18:30, end=20:00`: rows for 18:00 and 19:00 only, hour 18 `complete` false (`covered_frac` 0.5), hour 19 true, hours without data have `n_samples == 0`, `active_bins_10m == 0`, all counts 0; `densify=False` keeps only hours with data; (c) `start`/`end` omitted and a row at exactly 20:00:00: hour 20 is present.
12. `[a] test_coverage_counts`: 3 aircraft over 2 hours (one airborne at agl 25000, one low at 2000 ft / 10 km, one with 5 `on_ground` rows within 3 km that never fly): `unique_aircraft`, `n_samples`, `n_samples_low`, `n_samples_enroute`, `n_samples_ground` (5, although the ground-only segment is dropped), `active_bins_10m` match hand counts.
13. `[a] test_data_intervals_gap_marks_incomplete`: window 18:00-21:00, one approach per hour in hours 18 and 20, `data_intervals=[(18:00, 19:10), (19:50, 21:00)]`: hour 19 has `covered_frac` 0.333 (10 min + 10 min covered, 20 min/60), `complete` false, all counts 0 and `n_samples == 0`; hours 18 and 20 `complete` true; with `data_intervals=None` hour 19 is `complete` true (indistinguishable from a closure, documented); touching intervals `[(18:00,19:00),(19:00,21:00)]` merge into full coverage; `censored_end` of a segment ending within 300 s of 19:10 is true.
14. `[a] test_schemas_empty_and_keep_points`: empty input (with and without `start`/`end`) returns frames equal in schema to `SEGMENT_SCHEMA`, `MANOEUVRE_SCHEMA`, `HOURLY_SCHEMA` and no error; with data the schemas also match (`df.schema == dict(SCHEMA)`); `keep_points=True` returns `points` with `segment_id`, `agl_ft`, `dist_km`, `heading_deg`, default `None`; naive `start` raises `ValueError`.
15. `[a] test_two_close_fields`: `TEST_FIELD` and `field_at("TST2", x_km=70, y_km=0)` through `compute_features`; a landing track at TEST (test 7 approach) gives TEST `arrivals == 1`, TST2 `arrivals == 0`, `departures == 0`, `diversions == 0` (the diversion assertion is vacuous until T04b, but must stay); both fields appear in `hourly`; `diagnostics` has keys `"TEST"` and `"TST2"`.

**T04b tests (12)**

`tests/detectors/test_tracks_manoeuvres.py` (9)
16. `[b] test_racetrack_hold_then_land` (parametrised over circuits in (2, 3) and `step_s` in (10, 15, 20)): `kinematic_track("a00003", x_km=-30, y_km=0, heading 90, 200 kt, agl 4000, CIRCUIT*circuits + [straight 260 s, -830 fpm])`: `held` true, exactly 1 hold row, `t_start` within `T0 + 240..300 s`, `turn_deg >= 700` (about 720 for 2 circuits, 750-780 for 3), `censored_start` true (flag within 480 s of the segment start), `landed` true, `classification == "arrival"`, `diverted` false.
17. `[b] test_hold_negative_cases` (parametrised): `[straight 60, turn 270 at 3 dps, straight 200]` at agl 4000; `CIRCUIT*3` at agl 1200 near the field (x_km=-5); `CIRCUIT*3` at agl 18000: each gives no hold and `held` false.
18. `[b] test_open_hold_is_holding_not_diversion`: `CIRCUIT*3` only (ends at 30 km): `held` true, `diverted` false, `classification == "holding"`.
19. `[b] test_hold_overlap_counting`: `CIRCUIT*10` (40 min) from `x_km=-30`, `agl 4000`, `t0_s=-1200` (18:40), window 18:00-20:00: one hold with `t_start` about 18:44 and `t_end` about 19:20; hourly: hour 18 and 19 both `holds == 1`, `aircraft_holding == 1`; `holds_started` 1 in hour 18 and 0 in hour 19; hour 20 zeros.
20. `[b] test_go_around_cases` (parametrised over two waypoint tracks):
   - `go_around_then_land`: `[(0,-50,0,5000),(650,-3,0,420),(750,5,0,2000),(800,9,0,3000),(860,9,-8,3000),(960,-8,-8,3000),(1040,-9,-3,2500),(1090,-9,0,2000),(1160,-2.5,0,450)]`: 1 go-around, `t_key == T0 + 650 s` (+/-10 s), `agl_ft` 420 (+/-30), `dist_km` 3.0 (+/-0.3), `climb_ft >= 1000`, `landed` true, `classification == "arrival"`, `go_around` true;
   - `go_around_and_leave`: `[(0,-50,0,5000),(650,-3,0,420),(750,5,0,2000),(800,9,0,3000),(860,9,-8,4000),(1100,-12,-8,4900)]`: 1 go-around, `landed` false, `diverted` false (last distance 14 km), `classification == "go_around"`.
21. `[b] test_no_go_around_without_climb_or_descent`: a level pass at 800 ft AGL over the field plus a departure (test 7): no go-around.
22. `[b] test_diversion_approach_abort`: `kinematic_track(x_km=-50, y_km=0, heading 90, 250 kt, agl 9000, [straight 180 s -1000 fpm, turn 180 at 3 dps, straight 700 s +1500 fpm])`: `diverted` true, 1 diversion row with `subkind == "approach_abort"`, `min_dist_km` 24.6 (+/-1), `t_key == t_min_dist`, `t_start <= t_key <= t_end`, `landed` false, `classification == "diversion_out"`.
23. `[b] test_diversion_after_hold`: start x=-30, 200 kt, agl 5000, `CIRCUIT*2 + [turn 180 at 3 dps, straight 700 s, +1500 fpm]`: `held` true, `diverted` true, `subkind == "after_hold"`, `classification == "diversion_out"`, and `t_start <= t_key <= t_end` (the closest approach is before the first full circuit, so `t_start` is forced to `t_min_dist`).
24. `[b] test_tangential_pass_and_other_field_guard` (parametrised):
   - straight descending pass: `kinematic_track(x_km=-50, y_km=25, heading 90, 250 kt, agl 9000, [straight 700 s, -400 fpm])` (closest approach 25 km, leaves the radius at about 49 km, approach-like and gain 24 km): `diverted` false because `reversal_deg` is about 0 (without the reversal rule it would be flagged);
   - other-field guard: `kinematic_track(x_km=-50, y_km=0, heading 90, 250 kt, agl 6000, [straight 180 s -1000 fpm, turn 180 at 3 dps, straight 500 s +100 fpm])` (abort at 24.6 km, reversal about 180, last row about 49 km out at about 3300 ft AGL) with `other_airfields=(field_at("TST2", x_km=-75, y_km=-5),)` (last row about 26 km from it): `diverted` false; the same call with `dataclasses.replace(cfg, div_other_field_km=0)`: `diverted` true, `subkind == "approach_abort"`.

`tests/detectors/test_tracks_features.py` (3)
25. `[b] test_closure_pattern_hourly`: window 18:00-21:00, full coverage. Hour 18: 4 approaches landing at about 18:05, 18:20, 18:35, 18:50 and 3 departures (staggered with `t0_s`). Hour 19: 3 aircraft holding (`CIRCUIT*3`), 2 of which then leave west (after-hold exits), 1 stays; one overflight. Hour 20: no data. Expected: hour 18 `arrivals 4, departures 3, holds 0, diversions 0, complete true`; hour 19 `arrivals 0, departures 0, movements 0, holds 3, aircraft_holding 3, diversions 2, unique_aircraft >= 4`; hour 20 all counts zero, `n_samples 0`, `complete true` (covered, nothing flew).
26. `[b] test_manoeuvre_invariants`: over the tracks of tests 16-24 combined: `manoeuvre_id` unique, `t_start <= t_key <= t_end` for every row, `lat/lon` inside the context radius, `censored_start` false for non-hold rows.
27. `[b] test_ekch_heatmap_regression` (skipped if `tests/fixtures/heatmap/*.parquet` are absent; the implementer converts the four T00 slot JSON files with the decoding above, T00 scratch files are not durable): 15 Sep 19:00 slot: arrivals 7-11, departures 6-10, holds 0, go-arounds 0, diversions 0; 22 Sep 19:00 slot: holds 2-4, diversions 1-3, arrivals <= 2, departures 0; 22 Sep 20:00 slot: movements 0.

Test numbering is for cross-reference only. Done when `uv run pytest tests/detectors -k test_tracks` passes (T04a: all `[a]` tests; T04b: all tests), and the existing suite stays green. `pyproject.toml` and `uv.lock` are not touched.

## Out of scope
- Event creation, scoring, confidence, baselines and the 90-day comparison (T05, T06).
- Reading Parquet or ingest (T02, T03); `scan_states` is the caller's job.
- Runway data, runway-based approach detection, procedure/fix databases, destination inference, flight plans.
- GNSS interference (NIC/NACp) and transponder gaps (future detectors).
- QNH or METAR correction, ADS-B coverage modelling beyond the simple counts.
- Track GeoJSON and evidence files (T09), imagery (T10).
- Streaming or incremental computation: each run recomputes a window from scratch (T05 chooses the lookback). `segment_id`/`manoeuvre_id` are stable within one call only, not across overlapping windows.

## Review
Verdict: CHANGES

Reviewer notes (round 1). Checked against the Contract, T02/T03 specs, `airfields.py`, `STATE_SCHEMA`, and by prototyping the segment split, heading, hold, arrival/departure and go-around rules in Polars 2.2.0 on the four T00 EKCH slots (scratch only). Orchestrator decisions 1-4 (extra `manoeuvres` table, T02 decoding, hold `t_start` lag / QNH / early diversions as limits, T04a/b split) are not re-raised.

What holds up: every Polars API used is real in 2.2.0 (`rolling_{sum,min,max}_by` on an Int64 `by` with `closed="both"` and `.over(...)`, `pl.arctan2(dx, dy).degrees()`, float floor-modulo wrap, `dt.epoch("ms")`). The prototype reproduced the Data examples: 3 holds on 22 Sep 19:00 with peak turn 554 / 588 / 711, none on the baseline slots, whose maximum 480 s |turn| is only 170-187 degrees (a 2x margin below 360, so EKCH vectoring does not look like a hold). The go-around rule found 0 false positives in all four slots. Schemas are fully typed and stable. Most test expectations check out by hand (straight approach 2.5 km / 600 ft, racetrack geometry, diversion min distance 24.6 km, go-around key time).

### Must fix (would produce wrong counts or a failing test)
1. **EBBR and EBLG overlap, and the spec says no monitored fields do.** They are about 70 km apart (T02 says so), `r_context_km` is 50, so the circles overlap, and both are primary backtest cases. A Liège arrival crossing the Brussels radius at 25-30 km descending, then leaving the radius toward EBLG, satisfies `approach_like` + `min_dist <= 30` + `d_last >= 40` + gain >= 15, so it is counted as an EBBR `approach_abort` diversion (and vice versa). Any descending flight that passes tangentially through a TMA does the same. Fix, in `detect_diversions`: for `approach_abort` also require a **reversal**: the angle between the inbound vector (position at `t_app` to position at `t_min_dist`) and the outbound vector (`t_min_dist` to the last row) is >= `div_min_reversal_deg` (new, 100). A straight tangential pass is about 0 degrees, the test track is 180. Add a cheap second guard in `compute_features`: pass the other monitored fields in, and do not flag a diversion if the last row is within 30 km of another monitored field below 5000 ft AGL (document it as heuristic). Replace the "none in MONITORED" sentence in Edge cases. Add `[b] test_tangential_descending_pass_not_diversion` (straight descending track passing 25 km from the field and leaving) and `[a] test_two_close_fields` using two fields 70 km apart.
2. **Gap rule tiers do not match the movement tiers, so one flight can be counted twice.** The low-gap bridge needs both ends within 12 km and 2500 ft AGL, but a pass is classed `landed` / `departed` anywhere within 15 km and 3500 ft (tier 2). A coverage hole of 61-240 s with the last row at 13-15 km or 2500-3500 ft AGL splits the track; segment 1 ends inside tier 2 with a descent, so it is `landed`, and segment 2 (starting lower) lands too. Departures: a segment that restarts at 13-15 km / below 3500 ft while still climbing is a second `departed`. Fix: set `low_near_km = r_far_km` (15) and `low_near_agl_ft = far_agl_ft` (3500) by default and validate `low_near_km >= r_far_km`, `low_near_agl_ft >= far_agl_ft` in `__post_init__` (T06 sweeps then cannot reintroduce it). Add `[a] test_gap_bridged_at_tier2_edge`: approach with a 100 s hole whose last pre-hole row is at 14 km / 3300 ft gives 1 segment and `arrivals == 1`.
3. **`complete` and `n_samples` do not let T05 tell "no data" from "closed".** (a) `complete` only checks the caller's `[start, end)` against the hour; when the caller passes the full window (as T06 will) a missing T02 slot (T02 `scan_history` silently omits unfetched slots) or a live feed outage inside the window still gives `complete = true` and zero movements, which looks exactly like a closure. (b) `n_samples == 0` does not separate a closure from a coverage loss, because every sample count (arrivals, holds, low samples) falls in both. (c) The spec drops the one control that does not fall in a closure: ground rows. Measured on the four slots (50 km radius): ground rows within 6 km = 104 / 106 / 98 / 97 (constant through the 22 Sep closure), airborne rows at AGL >= 20000 ft = 101 / 107 / 43 / 74, while low rows (<= 3000 ft, <= 15 km) go 249 / 378 / 20 / 0. Fix: add to `HOURLY_SCHEMA` `n_samples_ground` Int32 (on_ground rows with `dist_km <= r_near_km`, counted before ground-only segments are dropped) and `n_samples_enroute` Int32 (airborne rows with AGL >= `cov_enroute_agl_ft`, new, 20000), and `covered_frac` Float64. Add an optional argument `data_intervals: Sequence[tuple[datetime, datetime]] | None = None` to both entry points (T06 passes the slot list from T02, T07 passes the poller's uptime; default = the whole `[start, end)`); `covered_frac` is the fraction of the hour inside it, and `complete = covered_frac >= 0.95` (replaces the current formula). Document the T05 rule: closure = movements low while `n_samples_enroute` and `n_samples_ground` stay near baseline; outage = those fall too. Add `[a] test_data_intervals_gap_marks_incomplete` and extend `test_unique_aircraft_and_coverage` to the two new counts.
4. **`test_jump_outlier_dropped` cannot pass as written.** Row 20 displaced by +0.7 degrees latitude is about 78 km north, so the radius filter in `select_context` step 2 removes it before the jump filter, and `n_jump_dropped` is 0, not 1. Use a displacement of +0.1 degrees (about 11 km, still inside 50 km, implied speed about 4000 kt).
5. **`t_start <= t_key <= t_end` (checked in `test_manoeuvre_ids_unique_and_ordered`) can be false for `after_hold` diversions.** `t_key = t_min_dist`, but the closest approach often happens in the first circuit, before the hold flag appears (`t_start` lags by about one circuit). Fix: `t_start = min(hold.t_start, t_min_dist)` for `after_hold` (and `min(t_app, t_min_dist)` for `approach_abort`, which is already ordered in normal cases).

### Should fix
6. **`holds` and `aircraft_holding` are keyed to the hour the hold starts, so a 40 min hold shows once.** The Contract summary example is "14 aircraft holding ... 11.7x the 90-day norm", which is a stock, not a flow. Fix: keep `holds` (count by `t_key`) but define `aircraft_holding` as distinct `icao24` whose hold interval `[t_start, t_end]` overlaps the hour. Note in the spec that the 22 Sep 19:05:00 hold times in the Data examples are slot start + 300 s (the warm-up of the first full window), not the real hold start; add `censored_start` to MANOEUVRE rows for holds flagged within `hold_window_s` of the segment start, so T05 can tell.
7. **Test counts and the T04a estimate.** [a] has 30 tests (12 + 10 + 8) and [b] has 16, against about 12-15 at most, and T04a also carries 8 modules plus the whole `synth.py` integrator (4 command types, waypoints, ground rows). 1.25 h is not credible; expect about 2 h at the current size. Trim [a] to about 15 by parametrising and merging: one `test_gap_rules` (high-altitude split, tier-2 bridge, 60/70 s boundary, ground-to-air split), merge `test_no_track_deg_dependency` + `test_null_altitude_rows_ignored`, merge `test_overflight` + `test_far_transit_is_other` + `test_too_short_segment_is_other` into one parametrised test, merge `test_densify_and_complete` + `test_hour_boundary_attribution`, merge `test_empty_input_schema` + `test_lazyframe_equals_dataframe` + `test_output_dtypes_match_schemas` + `test_keep_points`, drop `test_projection_distance` (covered by the approach distances). Trim [b] to about 14 (merge `test_two_circuits_hold` into the racetrack test, `test_high_loiter` + `test_low_circuits` into one parametrised test). The two new tests from items 1-3 fit inside this.
8. **`test_touch_and_go_counts_arrival_and_departure` is ambiguous.** "go-around waypoints" resolves to either set; with the `go_around_then_land` waypoints the second segment ends with a landing, so `arrivals == 2`. Name the `go_around_and_leave` waypoints (expected: 2 segments, arrivals 1, departures 1, go_arounds 0).
9. **A hold broken by a coverage hole becomes two holds.** At altitude any gap over 60 s starts a new segment; both halves can carry a full 360 degrees, and `holds` counts twice. Fix: after detection, merge `hold` rows of the same `icao24` (across segments) when the next `t_start` is within `hold_merge_s + gap_split_s`; or document it as a known double count.
10. **Diversion rule vs hold radius.** `hold_max_r_km = 45` is justified as "holding fixes at the edge of the TMA", but `after_hold` needs `min_dist_km <= div_approach_km = 30`, so a hold at 31-45 km that ends by leaving is never a diversion. Either use `min(div_approach_km, ...)` on the hold position, or lower `hold_max_r_km` to 35 and say so.

### Nits
11. `t_liftoff` is "first airborne row" in the schema but "first anchor row" in Behaviour 5; pick one (anchor row, since AGL is needed).
12. `segment_id` embeds the first-row time, which shifts when the window start moves; T05/T07 must not use `segment_id` or `manoeuvre_id` to dedupe across overlapping live windows. State this in the schema comment (dedupe key: `(airfield, icao24, kind, t_key rounded to 5 min)`).
13. Grid end: with `end=None` and a row exactly on the hour (e.g. 20:00:00), `ceil(max t)` excludes hour 20; use `floor(max t) + 1h`.
14. `diagnostics: dict[str, int]` for `compute_features` over several fields is undefined; specify `dict[str, dict[str, int]]` keyed by ICAO.
15. Equirectangular error is "under 0.3 %" only near 55 N; at ENGM (60.2 N) the x error at 50 km north/south is about 1.4 % (0.7 km). Harmless, fix the sentence.
16. Polars: there is no `rolling_count_by`; for `npts` use `is_not_null().cast(pl.Int32).rolling_sum_by(...)`. The rolling kwarg is `min_samples` in 1.21+ and `min_periods` before, and the pin is `>=1.9` (the lock resolves to 2.2.0), so do not pass either kwarg, and drop the "verified on 1.9.0" claim unless it was run.
17. Input assumption text says airliners landing show no ground rows. In the 15 Sep 20:00 slot, three landing airliners (4ac9f2, 4cad92, 4cafcc) have an `on_ground` row 30-50 s after a 383-533 ft row within 2 km. The rule is fine (it does not rely on it) but the text and the `ground` evidence should say "sometimes".
18. Use `pl.String`, not `Utf8`, in the schema listing (T03 uses `pl.String`). In tests, say `from synth import ...` (no `__init__.py` in `tests/`, pytest prepend mode), or the implementer will guess.

Re-check after revision: items 1-5 only (items 6-18 are the writer's call, but 7 and 8 must be reflected in the test list).

### Round 2
Verdict: APPROVE

Items 1-5 are resolved, and 6-18 are all addressed (9 is documented as a known double count, which is acceptable). Test counts are now 15 `[a]` and 12 `[b]`. I hand-checked the new tests against the rules: the tier-2 hole test (test 4) discriminates old from new gap tiers; the touch-and-go test (9) now gives arrivals 1 and departures 1; the tangential-pass test (24a) is approach-like with reversal about 0, so it would be flagged without the reversal rule; the other-field test (24b) has the last row about 25 km from the second field at about 3300 ft AGL. The T05 rule using `n_samples_ground` and `covered_frac` is sound.

Prototype on the four EKCH slots (scratch `.../scratchpad/t04-review/div.py`, `h35.py`): in the baseline slots there are 17 not-landed segments with `d_last >= 40`, `min_dist <= 30` and gain >= 15, all of them departures, none approach-like, so the guards are not even reached and there are 0 false diversions. On 22 Sep 19:00, 4076cd is approach-like with reversal 171 degrees and 48c2a7 is a hold exit; both still give diversions, matching the table. With `hold_max_r_km = 35` the same 3 holds are found (48c2a7 loses 1 of 60 rows).

Implementer notes (none blocks implementation):
1. `hold_max_r_km = 35` has no margin on real data: the 48c2a7 hold reaches 35.00 km, so the run is clipped at the edge. If the T06 sweep shows split or shortened holds near 35 km, use 40 (still valid against `r_context_km` and `div_exit_km`); the `after_hold` rule uses the same parameter, so nothing else changes.
2. T04a scope grew (`data_intervals`, ground-row control, `covered_frac`, other-field plumbing) while the label still says 1.25 h. Expect up to about 1.75 h. If T04a runs over 2 h, defer test 15 (`test_two_close_fields`) and the `diagnostics` per-field detail to T04b rather than trimming other tests.
3. `compute_airfield_features` defaults `other_airfields=()`, which silently disables the other-field guard. T05 and T06 call it per field with T02 frames, so their specs must pass `other_airfields=[a for a in MONITORED.values() if a.icao != field.icao]`. Add this to T05's brief.
4. The guard's `div_other_field_agl_ft = 5000` is tight for arrivals at 25 km from the other field (a 3 degree path is about 4500 ft AGL, vectored traffic is higher). The reversal rule is the primary defence; consider 8000 (equal to `div_max_agl_ft`) when T06 tunes.
5. Tests 22 and 24b write `turn 180 at 3 dps` without the fourth tuple element; `kinematic_track` must default `climb_fpm` to 0 for `turn` commands.
6. `n_samples_ground` is constant at EKCH (one vehicle, about 100 rows per slot), but other fields may have none. T05 should treat a baseline of 0 as "control unavailable" and fall back to `covered_frac` and `n_samples_enroute`.
7. Open question 7 (other-field guard hides true EBBR to EBLG diversions) is an accepted limit: keep it and say so on the pitch's limits slide.

## Deviations
T04a (implementer):
- `tests/detectors/test_tracks_manoeuvres.py` not created: all its tests are `[b]` (T04b). `tests/detectors/conftest.py` added (only puts its own directory on `sys.path`, for `from synth import ...`).
- `select_context` keeps rows up to `r_context_km + 1e-6` and the bbox prefilter has a 0.1 % margin: a row generated exactly 50 km out could otherwise fall out by float round-off (tests 2 and 7 count the first row).
- `test_heading_wrap_across_north` accepts 329..360 (value is 330.0000000000009 for a 13-row, 3 dps turn, i.e. exactly on the spec's lower bound).
- Hourly manoeuvre columns (`holds`, `holds_started`, `aircraft_holding`, `go_arounds`, `diversions`) are already implemented in `hourly_features` (generic, zero with the stub). Checked in scratch with hand-made manoeuvre rows (stock/flow/distinct counts correct); no committed test until T04b.
- Extra helpers beyond the listing: `tracks.as_utc`, `schemas.conform_to` and `MANOEUVRE_DERIVED`, `movements.censor_exprs`, `features._run_airfield` / `_resolve_window`. With `end=None` the default data interval is `[(min t, max t)]`, so the last partial hour reports `covered_frac < 1`.
- `compute_features` normalises the input once and shares it across fields; `keep_points` output has an extra `airfield` column.
- Sanity on the T00 EKCH heatmap slots (own decode in scratch: alt -3075 = on_ground, <= -3000 = null altitude, 30 min slots, window = the slot): 15 Sep 19:00 arrivals 10 / departures 8 (spec 9 / 8), 20:00 18 / 3 (spec 18 / 3), 22 Sep 19:00 1 / 0, 20:00 0 / 0. `unique_aircraft` 34 / 34 / 15 / 8 (spec 34 / 33 / 15 / 8). `n_samples_ground` 104 / 106 / 98 / 97, matching the reviewer's controls. The 10 vs 9 arrivals is within the test 27 band (7-11); not investigated further.

T04b (implementer):
- `detect_manoeuvres` returns the frame directly; the `ManoeuvreResult` NamedTuple / `approach_like` diagnostics frame from the Interfaces listing was not built (nothing consumes it). `detect_holds/go_arounds/diversions` derive `airfield` from the `segment_id` prefix.
- Hold threshold has a 1e-6 degree tolerance (`|turn| >= hold_min_turn_deg - 1e-6`): at 15 s sampling a hold of exactly 360 degrees summed to 359.99999999999994 and the flag came one step late (t_start 315 s, outside test 16's 240-300 s band).
- `after_hold` diversion `t_start` uses the earliest hold `t_start` of the segment; the other-field guard uses the last anchor row (AGL known), which is `d_last_km`'s row, not the last airborne row. `div_other_field_agl_ft` kept at 5000 (note 4); no test needed more.
- Test 27 (`test_ekch_heatmap_regression`) is skipped: `tests/fixtures/heatmap/*.parquet` does not exist (outside this task's file list); the body only checks that 15 Sep slots have no manoeuvres. Added `test_hourly_manoeuvre_columns` (hand-made manoeuvre rows: stock `holds`, flow `holds_started`, `aircraft_holding`, `diversions`, `go_arounds`). Test 25's tracks are my own staggering (landings 18:05/20/35/50, departures 18:10/25/40, three holders from 19:01-19:03, one overflight).
- Sanity (own decode of the T00 EKCH slots, window = 30 min slot): 15 Sep 19:00 and 20:00: 0 holds, 0 go-arounds, 0 diversions. 22 Sep 19:00: 3 holds (4076cd turn 554, 48c2a7 turn 588, 4ab5d0 turn 711; t_start 19:05:00, 19:05:00, 19:04:50, all `censored_start`), 2 diversions (4076cd approach_abort, 48c2a7 after_hold), 0 go-arounds. 22 Sep 20:00: none. Max hold radius seen: 35.00 km (48c2a7, clipped at `hold_max_r_km` as review note 1 predicted; the other two reach 28.8 and 27.8 km). Note 4076cd is also a hold: it is labelled `diversion_out` by priority.
