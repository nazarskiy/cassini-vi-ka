# T05 `airport_disruption` detector and baseline series
Status: draft
Brief: Turn T04's hourly features per airfield into `airport_disruption` events (CLAUDE.md §4.2) by comparing each hour with the same hours on the previous N same weekdays; serve both the backtest (T06, T02 history) and the live runner (T07, rolling windows); persist the hourly baseline series that REST `/v1/baselines` serves.

**Size and split (about 2.25 h in total, so two tasks):**
- **T05a (about 1.25 h, tests marked `[a]`):** `baselines.py` (Poisson helpers, `MetricSpec`, `build_baseline_series`, the two Parquet stores, `read_baseline_series`, `BASELINE_WINDOW_DAYS`) and `disruption.py` (`DisruptionConfig`, `Candidate`, `find_candidates`, `detect_disruptions`, score and confidence).
- **T05b (about 1 h, tests marked `[b]`):** `airport_disruption.py` (guard, `build_event`, evidence, `prepare_baseline`, `run_backtest_event`, `run_window`, CLI). T05b starts after T05a is merged.

## Goal
Honest, explainable detection of airport disruptions (a closure shows as movements dropping; a pre-closure or weather episode shows as holds, diversions and go-arounds spiking), with:
1. a baseline that is thin and says so: the same UTC hour on the previous `weeks` same weekdays (default 2, so `window_days = 14`), median-based, with a Poisson-style test;
2. "no data" never mistaken for "closed": only hours with `complete == true` and a passing coverage control can raise an event;
3. one event per run of anomalous hours, with a primary metric, supporting metrics, evidence (track, coverage, optional Sentinel-2 chips) and provenance;
4. the same code path for history and live; the baseline series persisted for `/v1/baselines`.

The detector reads T04 outputs only (`HOURLY_SCHEMA` frames plus, for evidence, the `manoeuvres` table and the raw states). It does no track analysis itself.

## Files
- create: `src/seclayer/detectors/baselines.py` (T05a)
- create: `src/seclayer/detectors/disruption.py` (T05a)
- create: `src/seclayer/detectors/airport_disruption.py` (T05b; also the CLI, `python -m seclayer.detectors.airport_disruption`)
- create: `tests/detectors/disruption_synth.py` (helper, no tests)
- create: `tests/detectors/test_disruption_baseline.py`, `tests/detectors/test_disruption_detect.py`, `tests/detectors/test_disruption_event.py` (unique basenames, no `__init__.py`; `tests/detectors/conftest.py` already puts the folder on `sys.path`, so tests use `from disruption_synth import ...`)
- modify: `src/seclayer/detectors/__init__.py` only if it needs a docstring line; otherwise none
- not touched: `pyproject.toml`, `uv.lock`, `models.py`, `store.py`, `api/*`, `watchlist_flight.py`, T04 modules. No new dependency (`zoneinfo` is stdlib; scipy is NOT used, Poisson tails are written with `math`).
- depends on (committed): `seclayer.detectors.schemas.HOURLY_SCHEMA` (hour dtype `Datetime("ms","UTC")`), `seclayer.detectors.features.compute_airfield_features`, `FeatureResult`, `seclayer.detectors.config.TrackConfig/DEFAULT_CONFIG`, `seclayer.detectors.tracks.DataInterval`, `seclayer.airfields.MONITORED/Airfield`, `seclayer.models`, `seclayer.store.EventStore/MAX_LIMIT`, `seclayer.filters.EventFilter`, `seclayer.evidence` (`EvidenceStore`, `number_evidence`, `EmptyTrackError`), `seclayer.evidence.copernicus` (`fetch_chips`, `chips_to_evidence`, `copernicus_source`, `Chip`), `seclayer.ingest.history` (`scan_history`, `data_intervals`, `GroundTruthEvent`, `load_ground_truth`, `select_events`, `DEFAULT_GROUND_TRUTH`), `seclayer.ingest.schema.STATE_SCHEMA`.

## Interfaces

### baselines.py (T05a)
```python
BASELINE_WINDOW_DAYS: int = 14          # T11 reads this name (api/baseline_source.py): default window = 7 * DEFAULT_BASELINE_WEEKS
DEFAULT_BASELINE_WEEKS: int = 2

@dataclass(frozen=True)
class MetricSpec:
    name: str            # public metric name (Event.baseline.metric, /v1/baselines?metric=)
    column: str          # HOURLY_SCHEMA column that is observed
    direction: Literal["drop", "spike"]
    flow: bool           # True: scaled by covered_frac on a partial tail hour; False (stock): not scaled
    lam_floor: float     # floor for the reference rate (handles expected == 0)
    min_obs_flag: int    # spike: observed count needed to flag
    flag_surprise: float # -log10(p) needed to flag (seed an event)
    min_obs_support: int # spike: observed count needed to support / continue
    support_surprise: float
    continue_surprise: float
    min_expected: float  # drop only: expected must be >= this for the metric to be testable (0 = n/a)
    max_frac: float      # drop only: observed <= max_frac * expected (1.0 = n/a)

METRICS: tuple[MetricSpec, ...] = (        # order is the tie-break order for the primary metric
  MetricSpec("movements_per_hour",  "movements",        "drop",  True,  3.00, 0, 4.0, 0, 2.0, 2.0, 6.0, 0.5),
  MetricSpec("holds_per_hour",      "aircraft_holding", "spike", False, 0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
  MetricSpec("diversions_per_hour", "diversions",       "spike", True,  0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
  MetricSpec("go_arounds_per_hour", "go_arounds",       "spike", True,  0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
)
METRIC_BY_NAME: dict[str, MetricSpec]

AIRFIELD_TZ: dict[str, str] = {"EKCH": "Europe/Copenhagen", "ENGM": "Europe/Oslo", "EDDM": "Europe/Berlin",
    "EBBR": "Europe/Brussels", "EBLG": "Europe/Brussels", "EYVI": "Europe/Vilnius", "LKPR": "Europe/Prague"}

@dataclass(frozen=True)
class BaselineConfig:
    weeks: int = DEFAULT_BASELINE_WEEKS     # N previous same weekdays; window_days = 7 * weeks
    ground_min_level: float = 20.0          # airfield ground control usable when its level >= this (rows/hour)
    ground_min_frac: float = 0.5            # target/baseline hour passes the ground control when n_samples_ground >= frac * level
    enroute_min_expected: float = 20.0      # fallback control usable when expected n_samples_enroute >= this
    enroute_min_frac: float = 0.25          # passes when n_samples_enroute >= frac * expected
    partial_min_frac: float = 0.5           # tail hour needs covered_frac >= this to be evaluated
    metrics: tuple[MetricSpec, ...] = METRICS
    # __post_init__: ValueError if weeks < 1, any frac outside (0, 1], metrics empty

BASELINE_SCHEMA: dict[str, pl.DataType] = {   # one row per (airfield, metric, target hour)
    "airfield": String, "metric": String, "t": Datetime("ms","UTC"),   # hour start
    "observed": Float64,      # null when the hour is not complete (and not an accepted partial tail)
    "expected": Float64,      # median of valid baseline samples (scaled by covered_frac for a flow metric on a partial hour); null if n_baseline == 0
    "ratio": Float64,         # observed / expected; null iff expected is null OR expected == 0
    "lam_ref": Float64,       # max(expected, lam_floor), unscaled; null if expected is null
    "n_baseline": Int32,      # valid samples used (0..weeks)
    "weeks": Int32,
    "surprise": Float64,      # -log10(p) in the metric's direction, capped at SURPRISE_CAP; null if not eligible or no baseline
    "eligible": Boolean,      # data quality ok (complete or accepted partial tail, control passed, n_baseline >= 1)
    "reason": String,         # null if eligible, else "incomplete" | "outage" | "no_baseline"
    "testable": Boolean,      # false for a drop metric when expected < min_expected
    "partial": Boolean,       # evaluated tail hour with covered_frac < min_covered_frac
    "control_basis": String,  # "ground" | "enroute" | "none"
    "dst_mismatch": Boolean,  # any used baseline sample had a different local UTC offset from the target hour
    "covered_frac": Float64,
    "window_days": Int32,     # 7 * weeks
    "computed_at": Datetime("ms","UTC"),
}
HOURLY_STORE_SCHEMA: dict[str, pl.DataType]   # HOURLY_SCHEMA + {"source": String ("history" | "live"), "computed_at": Datetime("ms","UTC")}
SURPRISE_CAP: float = 12.0                    # p is floored at 1e-12

def poisson_cdf(k: int, lam: float) -> float: ...   # P(X <= k), sum of pmf in log space (math.lgamma); lam <= 0 -> 1.0
def poisson_sf(k: int, lam: float) -> float: ...    # P(X >= k), summed directly over the tail (no 1 - cdf), stops when terms < 1e-18 * sum; k <= 0 -> 1.0
def surprise(spec: MetricSpec, observed: float, lam_ref: float, n_baseline: int) -> float:
    """infl = 1 + 1/n_baseline (variance of a Poisson count against an n-sample estimate).
    spike: p = poisson_sf(ceil(observed), lam_ref * infl); drop: p = poisson_cdf(floor(observed), lam_ref / infl).
    Returns -log10(max(p, 1e-12))."""

def build_baseline_series(target: pl.DataFrame, history: pl.DataFrame, *, config: BaselineConfig = BaselineConfig(),
                          allow_partial_tail: bool = False, computed_at: datetime | None = None) -> pl.DataFrame:
    """`target`, `history`: HOURLY_SCHEMA frames (any airfields). Returns BASELINE_SCHEMA rows for every target hour x metric,
    sorted by (airfield, metric, t). Pure. Raises ValueError for missing HOURLY_SCHEMA columns or naive hours."""

class HourlyFeatureStore:
    """Parquet cache of T04 hourly rows: <root>/airfield=<ICAO>.parquet, unique on (airfield, hour). Single writer process;
    writes take an fcntl lock on <root>/.writer.lock and replace the file atomically (tmp + os.replace), like EventStore."""
    def __init__(self, root: Path) -> None: ...
    @classmethod
    def from_data_dir(cls, data_dir: Path) -> "HourlyFeatureStore": ...     # <data_dir>/features/hourly
    def upsert(self, hourly: pl.DataFrame, *, source: str, computed_at: datetime | None = None, only_complete: bool = True) -> int: ...
    def read(self, airfield: str, start: datetime, end: datetime) -> pl.DataFrame: ...   # HOURLY_SCHEMA (no extra cols), hours in [start, end), sorted

class BaselineSeriesStore:
    """<root>/airfield=<ICAO>.parquet, BASELINE_SCHEMA, unique on (metric, t); same locking and atomic replace."""
    def __init__(self, root: Path) -> None: ...
    @classmethod
    def from_data_dir(cls, data_dir: Path) -> "BaselineSeriesStore": ...    # <data_dir>/baselines/series
    def upsert(self, series: pl.DataFrame) -> int: ...
    def read(self, airfield: str, metric: str, since: datetime, until: datetime) -> pl.DataFrame: ...   # BASELINE_SCHEMA rows, since <= t <= until

def read_baseline_series(airfield: str, metric: str, since: datetime, until: datetime, *, data_dir: Path | None = None) -> pl.DataFrame:
    """The reader api/baseline_source.py expects (BaselineReader.__call__(airfield, metric, since, until)); data_dir defaults to
    get_settings().data_dir at CALL time. Returns exactly the columns t (Datetime ms UTC), observed, expected, ratio (all Float64),
    ascending t, since <= t <= until, rows with null observed or null expected removed (incomplete hours and hours without a baseline
    are gaps in the chart, never zeros). Unknown airfield/metric or no file: empty frame with the same schema. Never raises for
    missing data."""
```
`seclayer.api.baseline_source.default_baseline_source()` then returns `BaselineSource(read_baseline_series, BASELINE_WINDOW_DAYS)`. **Conflict to resolve:** T11's spec text says `BASELINE_WINDOW_DAYS: int (90)`; the orchestrator decision here is 14. T11's tests inject a stub with 90, so nothing breaks; the T11 spec text is stale. If a run uses `weeks != 2`, the served `window_days` stays 14 (constant), while each event carries the real `7 * weeks` in `baseline.window_days`.

### disruption.py (T05a)
```python
@dataclass(frozen=True)
class DisruptionConfig:
    baseline: BaselineConfig = BaselineConfig()
    bridge_hours: int = 2                # max consecutive quiet hours bridged between two active hours (never at the run edges)
    support_cap_n: int = 2               # number of supporting metrics that gives the full support term
    surprise_full: float = 12.0          # severity = min(1, surprise / surprise_full)
    # score = clamp(score_base + w_sev*sev_primary + w_support*min(1, n_support/support_cap_n) + w_duration*min(1,(n_hours-1)/(duration_full_hours-1)), 0, 1)
    score_base: float = 0.20
    w_sev: float = 0.55
    w_support: float = 0.15
    w_duration: float = 0.10
    duration_full_hours: int = 4
    # confidence = clamp(cov * c_base * c_agree * c_control * c_dst * c_partial * c_dur, conf_floor, conf_cap)
    base_floor: float = 0.50             # c_base = base_floor + (1 - base_floor) * clip((n_valid - 1) / (full_baseline_weeks - 1), 0, 1)
    full_baseline_weeks: int = 4
    agree: tuple[float, float, float] = (0.60, 0.80, 1.00)   # c_agree by number of agreeing metrics: 1, 2, >= 3
    control_factor: dict[str, float] = {"ground": 1.00, "enroute": 0.85, "none": 0.70}
    dst_factor: float = 0.85             # if any flagged hour has dst_mismatch
    partial_factor: float = 0.80         # if the run includes an evaluated partial tail hour
    single_hour_factor: float = 0.85     # c_dur when n_hours == 1
    conf_floor: float = 0.10
    conf_cap: float = 0.95
    min_confidence: float = 0.25         # below this the candidate is dropped (counted as suppressed_low_confidence)
    # __post_init__: ValueError on duration_full_hours < 2, full_baseline_weeks < 2, bridge_hours < 0, any weight outside [0, 1]

class Role(StrEnum): flag = "flag"; support = "support"; cont = "continue"     # strongest role first

@dataclass(frozen=True)
class MetricHit:
    metric: str; hour: datetime; observed: float; expected: float; ratio: float | None
    surprise: float; severity: float; role: Role; n_baseline: int

@dataclass(frozen=True, eq=False)
class Candidate:
    airfield: str
    start: datetime            # first hour start (UTC)
    end: datetime              # last hour start + 1 h, clipped to `window_end` when given (live)
    hours: tuple[datetime, ...]            # every hour of the run, in order, quiet bridge hours included
    primary: MetricHit         # max severity over hits with role >= continue; ties by METRICS order
    supporting: tuple[MetricHit, ...]      # peak hit (max surprise) of each other metric that reached `support` in the run
    n_hours: int; n_baseline_min: int; weeks: int
    min_covered_frac: float; partial_tail: bool; dst_mismatch: bool
    control_basis: str         # worst basis over flagged hours: "none" < "enroute" < "ground"
    score: float; confidence: float
    detail: pl.DataFrame       # BASELINE_SCHEMA rows (all metrics) for the run's hours

def find_candidates(series: pl.DataFrame, config: DisruptionConfig = DisruptionConfig(), *, window_end: datetime | None = None) -> list[Candidate]: ...
def detect_disruptions(hourly: pl.DataFrame, baseline_hourly: pl.DataFrame, *, config: DisruptionConfig = DisruptionConfig(),
                       allow_partial_tail: bool = False, window_end: datetime | None = None) -> list[Candidate]:
    """build_baseline_series(hourly, baseline_hourly, ...) then find_candidates. Pure; no I/O. Candidates sorted by (start, airfield)."""
def score_candidate(primary: MetricHit, n_support: int, n_hours: int, config: DisruptionConfig) -> float: ...
def confidence_candidate(*, min_covered_frac: float, n_baseline: float, n_agree: int, control_basis: str,
                         dst_mismatch: bool, partial_tail: bool, n_hours: int, config: DisruptionConfig) -> float: ...
```

### airport_disruption.py (T05b)
```python
DETECTOR_NAME, DETECTOR_VERSION = "airport_disruption", "0.1"
SOURCE_LICENSES: dict[str, str] = {"adsb.lol": "ODbL-1.0", "adsb.lol-history": "ODbL-1.0",
    "adsb.fi": "adsb.fi open data terms (non-commercial, attribution to adsb.fi)"}   # copy of the T08 values; T05 does not edit watchlist_flight.py
GUARD_GAP: timedelta = timedelta(hours=2)
ESCALATION_DELTA: float = 0.15
MAX_EVENTS_PER_INCIDENT: int = 3
MAX_TRACK_AIRCRAFT: int = 20
TRACK_MAX_POINTS: int = 300
TRACK_PAD: timedelta = timedelta(minutes=10)
RELATED_RADIUS_KM: float = 100.0

class EvidenceWriter(Protocol):      # same shape as T08's
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime, evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...
    def put_track_geojson(self, states: pl.DataFrame, *, source: str, captured_at: datetime, evidence_id: str = "ev1", **kwargs: Any) -> Evidence: ...

@dataclass
class DisruptionRunReport:
    airfields: list[str]
    candidates: int
    suppressed_low_confidence: int
    suppressed_by_guard: int
    inserted: int
    events: list[Event]
    skipped: dict[str, str]            # ICAO -> "no_data" | "no_baseline"
    series_rows: int                   # BASELINE_SCHEMA rows written (0 when dry_run / persist False)

def other_monitored(airfield: Airfield) -> list[Airfield]: ...      # MONITORED minus the field; ALWAYS passed as other_airfields to T04

def select_track_states(states: pl.DataFrame, manoeuvres: pl.DataFrame, cand: Candidate, *, max_aircraft: int = MAX_TRACK_AIRCRAFT) -> pl.DataFrame:
    """Rows of the aircraft that held, diverted or went around (manoeuvres of cand.airfield with t_key in [start, end)), ranked
    diversion > hold > go_around then by t_end - t_start descending, capped at max_aircraft; rows with
    t in [cand.start - TRACK_PAD, cand.end]. Empty frame if there are no such manoeuvres."""

def coverage_payload(cand: Candidate, hourly: pl.DataFrame, config: DisruptionConfig, *, baseline_sources: Sequence[str]) -> dict[str, Any]: ...

def build_event(cand: Candidate, *, run_id: str, detected_at: datetime | None = None, evidence: EvidenceWriter | None = None,
                states: pl.DataFrame | None = None, manoeuvres: pl.DataFrame | None = None, hourly: pl.DataFrame | None = None,
                chips: Sequence[Chip] = (), source_names: Sequence[str] = (), baseline_sources: Sequence[str] = (),
                config: DisruptionConfig = DisruptionConfig()) -> Event: ...

def suppress_continuations(cands: Sequence[Candidate], store: EventStore) -> tuple[list[tuple[Candidate, list[str]]], int]:
    """Guard. Returns ([(candidate, related_ids)], n_suppressed)."""

def link_related(events: Sequence[Event]) -> list[Event]: ...     # same-run events overlapping in time and within RELATED_RADIUS_KM

def prepare_baseline(data_dir: Path, airfield: str, for_start: datetime, for_end: datetime, *, weeks: int = DEFAULT_BASELINE_WEEKS,
                     track_config: TrackConfig = DEFAULT_CONFIG, force: bool = False) -> int:
    """For k in 1..weeks: compute T04 hourly features from T02 history for [for_start - 7k d, for_end - 7k d) (scan_history,
    data_intervals, other_airfields) and upsert the COMPLETE hours with source "history". Hours already in the HourlyFeatureStore
    are skipped unless force. Returns hours written. Never fetches anything: T02 `fetch --date --slots` must have run."""

def run_backtest_event(event: GroundTruthEvent, *, data_dir: Path, store: EventStore, weeks: int = DEFAULT_BASELINE_WEEKS,
                       pad_hours: float = 1.0, track_config: TrackConfig = DEFAULT_CONFIG, config: DisruptionConfig = DisruptionConfig(),
                       evidence: EvidenceWriter | None = None, with_chips: bool = False, copernicus: CopernicusClient | None = None,
                       run_id: str | None = None, detected_at: datetime | None = None, dry_run: bool = False,
                       bypass_guard: bool = False) -> DisruptionRunReport: ...                      # used by T06

def run_window(states: pl.DataFrame | pl.LazyFrame, now: datetime, *, store: EventStore, data_dir: Path,
               airfields: Sequence[str] | None = None, lookback: timedelta = timedelta(hours=6),
               data_intervals: Mapping[str, Sequence[DataInterval]] | Sequence[DataInterval] | None = None,
               weeks: int = DEFAULT_BASELINE_WEEKS, track_config: TrackConfig = DEFAULT_CONFIG, config: DisruptionConfig = DisruptionConfig(),
               evidence: EvidenceWriter | None = None, with_chips: bool = False, copernicus: CopernicusClient | None = None,
               run_id: str | None = None, persist: bool = True, bypass_guard: bool = False) -> DisruptionRunReport: ...   # used by T07

def main(argv: Sequence[str] | None = None) -> int: ...
```
`CopernicusClient` is imported from `seclayer.evidence.copernicus`. All datetimes are timezone-aware UTC; naive input raises `ValueError`.

## Behaviour

### 1. Metrics and the baseline sample
For a target hour `h` of airfield `A` the baseline samples are the HOURLY rows of `A` at `h - 7k days`, `k = 1..weeks` (exact UTC match on `hour`). A sample is **valid** when:
1. `complete == true` (T04: `covered_frac >= 0.95`), and
2. if the airfield's ground control is usable (step 3), `n_samples_ground >= ground_min_frac * ground_level` (a baseline hour with a feeder outage must not shrink the norm).

`expected = median(valid values of the metric column)` (for two samples the median is their mean). `n_baseline = len(valid)`. No valid sample: `expected` null, `n_baseline = 0`, `eligible = false`, `reason = "no_baseline"`. No MAD: for 2 to 4 samples it is meaningless; the Poisson test below carries the uncertainty instead. This is a thin baseline (2 weeks, one weekday pattern, no holiday or weather adjustment) and every event says so (`window_days`, `n_baseline`, the coverage evidence `limits` list).

Metric to column map (the public name is `X_per_hour`, the value is a count in that UTC hour): `movements_per_hour` = `movements` (arrivals + departures), `holds_per_hour` = `aircraft_holding` (distinct aircraft holding in the hour, the stock the Contract summary quotes), `diversions_per_hour` = `diversions`, `go_arounds_per_hour` = `go_arounds`.

### 2. Expected zero and the ratio
`ratio = observed / expected` if `expected > 0`, else null; **`ratio is null` iff `expected == 0`** (or expected is null), so `Baseline` (T01) always validates. The test never divides by `expected`: it uses `lam_ref = max(expected, lam_floor)` (floors in `METRICS`), so a spike from a baseline of 0 is still scored (3 holds against 0 expected is evaluated against `lam_ref = 0.25`).

### 3. Eligibility and the coverage control (T04 note 6 and Review round 2 note 6)
Per airfield, once per call: `ground_level = median(n_samples_ground)` over the `complete` rows of `history` (any hour of day; ground rows are closure-invariant: parked aircraft and vehicles keep transmitting). Control for a target hour, first usable rule wins:
1. `ground_level >= ground_min_level (20)`: `control_basis = "ground"`; passes iff `n_samples_ground >= ground_min_frac (0.5) * ground_level`.
2. else if `expected_enroute >= enroute_min_expected (20)` (median `n_samples_enroute` of the valid samples): `"enroute"`; passes iff `n_samples_enroute >= enroute_min_frac (0.25) * expected_enroute`. The 0.25 is deliberately low: on the 22 Sep EKCH closure the T04 reviewer measured enroute rows at 0.40 to 0.73 of normal, because traffic is re-routed.
3. else `"none"` (control unavailable): passes; confidence takes `control_factor["none"]`.

A target hour is **eligible** iff (`complete`, or it is an accepted partial tail, see 4) and the control passes and `n_baseline >= 1`. Otherwise `eligible = false`, `observed = null`, `surprise = null`, `reason = "incomplete"` (not complete), `"outage"` (control failed) or `"no_baseline"`. Ineligible hours never raise events and break runs (no bridging across them): "no data" is not "closed".

### 4. Partial tail (live)
With `allow_partial_tail=True` only the LAST hour of `target` (by `hour`) may be evaluated while `complete == false`, if `covered_frac >= partial_min_frac (0.5)`; then `partial = true` and, for flow metrics, `expected = median * covered_frac` (stock metric `holds_per_hour` unscaled); `lam_ref` stays the unscaled floor-ed rate times `covered_frac` for flow metrics (that is `lam_ref = max(median, lam_floor) * covered_frac`). Backtests use `allow_partial_tail=False`. `Candidate.end` is `min(last_hour + 1 h, window_end)` so an event never ends in the future.

### 5. The test (surprise)
`surprise(spec, observed, lam_ref, n_baseline)` as in Interfaces: Poisson tail with `infl = 1 + 1/n_baseline` (1.5 for two weeks, 2.0 for one). Spike: `p = P(X >= observed | lam_ref * infl)` (conservative: a larger rate). Drop: `p = P(X <= observed | lam_ref / infl)` (conservative: a smaller rate). `surprise = -log10(max(p, 1e-12))`. Reference values (hand-checked, weeks = 2): `spike(3 vs 0) = 2.18`, `spike(2 vs 0) = 1.26`, `spike(4 vs 0) = 3.21`, `spike(6 vs 0) = 5.55`, `drop(0 vs 38) = 11.0`, `drop(1 vs 34) = 8.47`, `drop(0 vs 12) = 3.47`, `drop(0 vs 5) = 1.45`, `drop(17 vs 30) = 0.53`.

Per eligible hour and metric the **role** (strongest that holds):
- spike metric: `flag` iff `observed >= min_obs_flag` and `surprise >= flag_surprise`; `support` iff `observed >= min_obs_support` and `surprise >= support_surprise`; `continue` iff `observed >= min_obs_support` and `surprise >= continue_surprise`;
- drop metric: only if `testable` (`expected >= min_expected`, 6 movements per hour) and `observed <= max_frac * expected` (0.5): `flag` iff `surprise >= 4.0`; `support` and `continue` iff `surprise >= 2.0`.
Severity `sev = min(1, surprise / surprise_full)`. All thresholds are hand-set priors, not tuned; T06 sweeps them (they are fields, not literals). Multiple testing: about 700 hour-metric tests per day over 7 airfields; the `flag` p-values (1e-3 for spikes, 1e-4 for drops) plus the minimum counts keep the expected false flags well under one per day; T06 reports the measured false-alarm rate on baseline days.

### 6. Runs and merging
Per airfield, over hours in order:
1. **Seeds:** hours with at least one `flag` metric.
2. **Hysteresis:** from each seed extend to the adjacent earlier and later hours (step 1 h) that are eligible and have at least one metric with role `>= continue`; repeat until no hour is added. This fixes the late-end bias of a strict threshold (the evening tail of a closure has a low norm).
3. **Quiet bridge:** an eligible hour is *quiet* iff it has no role, `movements_per_hour` is not testable (`expected < 6`) and observed movements `< 6`. Up to `bridge_hours (2)` consecutive quiet hours between two active hours are included in the run; quiet hours are never added at the run edges.
4. Adjacent runs separated by anything else stay separate events.
Closures at hours whose norm is below 6 movements per hour are invisible by design (state it on the metrics slide: "we cannot detect a closure of an airfield that is quiet anyway").

### 7. Candidate
- `start` = first run hour; `end` = last run hour + 1 h clipped to `window_end`; `n_hours = len(hours)` (bridge hours included).
- `primary` = the hit with the largest `severity` among hits with role `>= continue` over all run hours and metrics (ties: `METRICS` order); `expected`/`observed`/`ratio` are those of the peak hour for that metric, `n_baseline` of that hour. So `Event.baseline.metric` is the single most anomalous metric (`observed`, `expected`, `ratio` of its peak hour, `window_days = 7 * weeks`).
- `supporting` = for each other metric, the peak-surprise hit with role `>= support`.
- `n_baseline_min` = min `n_baseline` over run hours (eligible ones); `min_covered_frac`; `partial_tail` = any run hour `partial`; `dst_mismatch` = any flagged-or-continued hour `dst_mismatch`; `control_basis` = weakest basis over the run's active hours (`none` < `enroute` < `ground`).

### 8. Score (how unusual)
```
score = clamp(score_base + w_sev * sev_primary + w_support * min(1, n_support / support_cap_n)
              + w_duration * min(1, (n_hours - 1) / (duration_full_hours - 1)), 0, 1)       # rounded to 3 decimals
```
Defaults: 0.20, 0.55, 0.15, 0.10, `duration_full_hours = 4`. A bare-threshold single-hour drop scores about 0.43; a deep, long, multi-metric event approaches 1.

### 9. Confidence (how sure it is real)
```
cov       = min_covered_frac over the run's active hours (1.0 when every hour is complete)
c_base    = base_floor + (1 - base_floor) * clip((n_baseline_min - 1) / (full_baseline_weeks - 1), 0, 1)     # 1 wk 0.50, 2 wk 0.667, 3 wk 0.833, 4 wk 1.0
c_agree   = agree[min(n_agree, 3) - 1], n_agree = 1 + n_support     # 0.60 / 0.80 / 1.00
c_control = control_factor[control_basis]                           # ground 1.00, enroute 0.85, none 0.70
c_dst     = dst_factor (0.85) if dst_mismatch else 1.0
c_partial = partial_factor (0.80) if partial_tail else 1.0
c_dur     = single_hour_factor (0.85) if n_hours == 1 else 1.0
confidence = clamp(cov * c_base * c_agree * c_control * c_dst * c_partial * c_dur, conf_floor 0.10, conf_cap 0.95)   # rounded to 3 decimals
```
With a two-week baseline the ceiling is therefore about 0.67 even for a textbook closure. That is the honest answer for "weeks of evidence = 2". Candidates with `confidence < min_confidence (0.25)` are dropped and counted. `score` and `confidence` stay separate (Contract).

### 10. Event construction (`build_event`, gathers everything before any append)
- `id = new_event_id(detected_at)`; `type = airport_disruption`; `time = TimeInfo(start, end, detected_at)`; `detected_at` default `utcnow()` (a backtest event therefore has 2025 `time` and a 2026 ULID; partitioning follows the ULID).
- `location = Location.from_point(airfield.lon, airfield.lat)` (equals `MONITORED[A].h3`); `subject = Subject(kind=airfield, airfield=A)`.
- `baseline = Baseline(metric, observed, expected, ratio, window_days)` from `primary`. `observed` and `expected` are floats (counts).
- `summary` (at most 500 characters; cut with an ellipsis if longer), by primary metric:
  - `movements_per_hour`: `"Movements fell to {obs:g}/h vs {exp:.0f} expected at {A} (peak {HH}:00 UTC, {n_hours} h)"`
  - `holds_per_hour`: `"{obs:.0f} aircraft holding at {A}, {ratio:.1f}x the {weeks}-week norm"` (ratio null: `"vs {exp:.1f} expected"`)
  - `diversions_per_hour` / `go_arounds_per_hour`: `"{obs:.0f} diversions|go-arounds in one hour at {A} vs {exp:.1f} expected"`
  followed by `"; "` and the supporting hits in short (`"3 aircraft holding, 2 diversions"`, peak observed values, in `METRICS` order) and `". Baseline: same hours on the previous {weeks} same weekdays."`; `" (partial hour)"` appended if `partial_tail`.
- **Evidence** (all objects written to the store before the event is returned; ids are renumbered with `number_evidence` at the end):
  1. `track` (if `evidence` and `states` and `manoeuvres` given): `put_track_geojson(select_track_states(...), source=<most common state source>, captured_at=detected_at, max_points=TRACK_MAX_POINTS)`. An empty selection or `EmptyTrackError`: omitted with a warning (an event with no hold, diversion or go-around has no track).
  2. `coverage` (always when `evidence` is given): `put_json(coverage_payload(...), kind=coverage, source=<same>, captured_at=detected_at)`. Payload (canonical JSON): `schema "airport_disruption_coverage@1"`, `airfield`, `window {start, end}`, `weeks`, `baseline_weeks_used` (list of the baseline hour timestamps per run hour), `baseline_sources` (`history` / `live`), `control_basis`, `ground_level`, per-hour table (`hour`, per metric `observed`, `expected`, `surprise`, `role`, `n_baseline`, plus `covered_frac`, `complete`, `n_samples`, `n_samples_ground`, `n_samples_enroute`, `partial`, `dst_mismatch`), the config thresholds that applied, and a fixed `limits` list: thin baseline (N weeks), UTC-aligned baseline (one local hour off across DST changes), heatmap 10 s decimation vs live 15 s polling and different feeder coverage, closures at hours with a norm below 6 movements per hour are invisible, hour-grid time resolution (about +-1 h), overlapping EBBR/EBLG radii.
  3. `image_chip` x 2 (optional): `chips` passed in by the runner, `chips_to_evidence(chips)`. The runner calls `fetch_chips(ev_store, when=cand.start, airfield=A, client=copernicus)` AFTER the guard and BEFORE `build_event`/`append` (it degrades to `[]`; never raises for network problems). Off by default (`with_chips=False`, CLI `--chips`).
  Order: track, coverage, chip image, chip sidecar; renumbered `ev1..evN`.
- `provenance = Provenance(detector="airport_disruption@0.1", run_id, sources=...)`: one `Source` per name in `source_names` (the distinct `source` values of the states used; licenses from `SOURCE_LICENSES`, unknown names `"unstated"`, `retrieved_at = detected_at`), plus the baseline sources (`history` maps to `adsb.lol-history`, `live` to the live names already listed), plus `copernicus_source(chips)` if chips exist.
- `related = []` here; the guard and `link_related` fill it.

### 11. Guard (`suppress_continuations`), like T08's but with escalation
For each candidate: `existing = store.query(EventFilter(type=[airport_disruption], airfield=[A], since=cand.start - GUARD_GAP, until=cand.end + GUARD_GAP), limit=MAX_LIMIT).items` (the filter matches `event.time.end >= since` and `event.time.start <= until`).
1. none: keep, `related = []`.
2. `len(existing) >= MAX_EVENTS_PER_INCIDENT (3)`: suppress.
3. `cand.score - max(e.score for e in existing) >= ESCALATION_DELTA (0.15)`: keep with `related = [ids of existing, newest first, at most 5]` (the incident got much worse, e.g. a closure after a hold-only first event).
4. else suppress (a re-run of the same backtest, or a live sliding window re-detecting the same incident, adds nothing; the stored event keeps its original `end`; append-only).
Identical re-runs therefore insert nothing. `bypass_guard=True` skips the guard (`--allow-repeat`). Single writer process, as in the Contract. `link_related(events)` adds, for each pair of events of the SAME call at different airfields whose `[start, end]` overlap and whose airfields are within `RELATED_RADIUS_KM` (haversine on `MONITORED` coordinates; EBBR and EBLG, about 70 km), each other's id to `related`.

### 12. `prepare_baseline`
For `k` in `1..weeks`: `win = [for_start - 7k d, for_end - 7k d)`; `intervals = data_intervals(data_dir, A, *win)`; if empty, continue; `res = compute_airfield_features(scan_history(data_dir, A, *win), MONITORED[A], config=track_config, start=win[0], end=win[1], data_intervals=intervals, other_airfields=other_monitored(MONITORED[A]), densify=True)`; `HourlyFeatureStore.upsert(res.hourly, source="history")` (complete hours only). Skip a week whose complete hours are all present in the store unless `force`. The hour windows are floored/ceiled to full hours.

### 13. `run_backtest_event` (T06)
1. `pad_b = event.pad_before_h if not None else pad_hours`, likewise after; `start = floor_hour(event.start - pad_b)`, `end = ceil_hour(event.end + pad_a)`.
2. `A = event.airfield`; `prepare_baseline(data_dir, A, start, end, weeks=weeks, ...)` (skipped with `dry_run`? No: it only writes the cache of hourly features, which is allowed in a dry run; `dry_run` skips event, evidence, series and any store writes except this cache; the CLI documents it).
3. Target features: `intervals = data_intervals(data_dir, A, start, end)`; if empty: `skipped[A] = "no_data"`, return. `res = compute_airfield_features(scan_history(...), MONITORED[A], start=start, end=end, data_intervals=intervals, other_airfields=other_monitored(...), keep_points=False)`.
4. `history = HourlyFeatureStore.read(A, start - 7*weeks d, end - 7 d)`; `series = build_baseline_series(res.hourly, history, config=config.baseline, allow_partial_tail=False)`. If every target row has `reason == "no_baseline"`: `skipped[A] = "no_baseline"`.
5. Persist unless `dry_run`: `BaselineSeriesStore.upsert(series)`; `HourlyFeatureStore.upsert(res.hourly, source="history")`.
6. `cands = find_candidates(series, config)`; drop `confidence < min_confidence`; guard (`bypass_guard`).
7. For each kept candidate: states (`scan_history(...)` filtered to `[cand.start - TRACK_PAD, cand.end]`, collected once and only if there are kept candidates), chips if `with_chips`, `build_event(..., manoeuvres=res.manoeuvres, hourly=res.hourly, ...)`.
8. `link_related`, `store.append(events)` (not on `dry_run`), return the report. `run_id` default `backtest-{now:%Y%m%dT%H%M%S}`.
`run_backtest_event` handles one ground-truth event, so T06 loops over events; EBBR and EBLG are separate calls and link via `related` only if both run in one process (T06's concern).

### 14. `run_window` (T07)
For each airfield in `airfields` (default all `MONITORED`):
1. `end = now`; `start = floor_hour(now - lookback)`; `ivals` = `data_intervals[A]` if a mapping, the sequence itself if a sequence, else `[(start, now)]`.
2. `res = compute_airfield_features(states, MONITORED[A], start=start, end=end, data_intervals=ivals, other_airfields=other_monitored(...))` (`states` is filtered by T04 to `[start, end)`).
3. `history = HourlyFeatureStore.read(A, start - 7*weeks d, end - 7 d)` (history from `prepare_baseline` plus earlier live hours). If it has no complete row: `skipped[A] = "no_baseline"` and continue (series is still written so `/v1/baselines` shows the hours without expected).
4. `series = build_baseline_series(res.hourly, history, allow_partial_tail=True)`; `find_candidates(series, config, window_end=now)`.
5. If `persist`: upsert `series`; upsert closed complete live hours (`hour + 1 h <= now`, `complete`) with `source="live"`.
6. Candidates then follow steps 6-8 of `run_backtest_event` (guard, optional chips, `build_event`, `link_related`, one `store.append`). `run_id` default `live-{now:%Y%m%dT%H%M}`; `detected_at = now`.
T07 owns the loop, the poller, `data_intervals` from poller uptime, and the webhook dispatch of the returned `report.events`. The live latency of a closure is the time to the first evaluable partial hour (at least 30 minutes of data in the current hour) plus the poll interval.

### 15. CLI
`python -m seclayer.detectors.airport_disruption backtest --events core [--ground-truth PATH] [--data-dir PATH] [--weeks 2] [--pad-hours 1.0] [--chips] [--no-evidence] [--dry-run] [--allow-repeat] [--run-id ID]` and `prepare-baseline --airfield EKCH --start ISO --end ISO [--weeks 2] [--force] [--data-dir PATH]` (prepares the baseline for the hours `[start, end)`). `--events` uses `select_events` (`core`, `all`, or comma-separated ids; default ground truth `DEFAULT_GROUND_TRUTH`). `--dry-run` prints each event as JSON (`model_dump_json`) and writes no events, evidence or series. Per event it prints `event=<id> airfield=<A> candidates=N suppressed_low_conf=N suppressed_guard=N inserted=N skipped=<reason|->` and per inserted event one `summary:` line. Exit codes: 0 success (including zero events), 2 bad arguments or ground truth or unknown event id, 3 every selected event was skipped for `no_data` (message: run `python -m seclayer.ingest.history fetch --events ...` first).

## Data examples
**Expected counts below are illustrative** (the T04 prototype table has 30-minute slots; hourly values here are doubled-slot estimates and the real numbers come from T06's run).

Hourly movements for EKCH, UTC, baseline weeks 15 Sep and 8 Sep, target 22 Sep 2025 (all baseline hours `complete`, ground rows about 100 per hour):

| hour | 15 Sep | 8 Sep | expected | observed | surprise | role |
|---|---|---|---|---|---|---|
| 17 | 32 | 28 | 30 | 31 | 0.0 | none |
| 18 | 30 | 30 | 30 | 17 | 0.53 | none (17 > 0.5 x 30) |
| 19 | 36 | 32 | 34 | 1 | 8.47 | flag |
| 20 | 40 | 36 | 38 | 0 | 11.0 | flag (peak) |
| 21 | 14 | 10 | 12 | 0 | 3.47 | continue |
| 22 | 6 | 4 | 5 | 0 | 1.45 | quiet (expected < 6), at the edge, not included |

Hour 19 also has 3 aircraft holding (surprise 2.18, `support`) and 2 diversions (1.26, `support`). Run = hours 19 to 21, `time.start = 19:00Z`, `time.end = 22:00Z` (ground truth 18:30 to 22:30, within the +-30 min softness plus one-hour grid). Score = 0.20 + 0.55 x (11.0/12 = 0.917) + 0.15 x 1.0 + 0.10 x (2/3) = 0.921; confidence = 1.0 x 0.667 (n_baseline 2) x 1.0 (3 metrics) x 1.0 (ground control) x 1.0 (22 Sep, 15 Sep, 8 Sep all CEST) x 1.0 x 1.0 = 0.667.

Resulting event (chips off; ids and hashes illustrative):
```json
{
  "id": "evt_01M8H8E4VMWXCCMK0RFSPQSD46",
  "type": "airport_disruption",
  "domain": "air",
  "time": {"start": "2025-09-22T19:00:00Z", "end": "2025-09-22T22:00:00Z", "detected_at": "2026-11-28T14:20:07.412381Z"},
  "location": {"h3": "871f05818ffffff", "point": [12.656, 55.6179], "geometry": null},
  "subject": {"kind": "airfield", "icao24": null, "registration": null, "callsign": null, "type_code": null, "operator": null, "airfield": "EKCH"},
  "score": 0.921,
  "confidence": 0.667,
  "baseline": {"metric": "movements_per_hour", "observed": 0.0, "expected": 38.0, "ratio": 0.0, "window_days": 14},
  "summary": "Movements fell to 0/h vs 38 expected at EKCH (peak 20:00 UTC, 3 h); 3 aircraft holding, 2 diversions. Baseline: same hours on the previous 2 same weekdays.",
  "evidence": [
    {"id": "ev1", "kind": "track", "uri": "evidence:sha256/e3b98a4da31a127d4bde6e43033f66ba274cab0eb7eb1c70ec41402bf6273dd8.geojson", "sha256": "e3b98a4da31a127d4bde6e43033f66ba274cab0eb7eb1c70ec41402bf6273dd8", "source": "adsb.lol-history", "captured_at": "2026-11-28T14:20:07.412381Z"},
    {"id": "ev2", "kind": "coverage", "uri": "evidence:sha256/2e7d2c03a9507ae265ecf5b5356885a53393a2029d241394997265a1a25aefc6.json", "sha256": "2e7d2c03a9507ae265ecf5b5356885a53393a2029d241394997265a1a25aefc6", "source": "adsb.lol-history", "captured_at": "2026-11-28T14:20:07.412381Z"}
  ],
  "provenance": {"detector": "airport_disruption@0.1", "run_id": "backtest-20261128T142007",
                 "sources": [{"name": "adsb.lol-history", "license": "ODbL-1.0", "retrieved_at": "2026-11-28T14:20:07.412381Z"}]},
  "related": []
}
```
**`/v1/baselines?airfield=EKCH&metric=movements_per_hour&since=2025-09-22T17:00:00Z&until=2025-09-22T22:00:00Z`** is served from `read_baseline_series` as rows `(t, observed, expected, ratio)`: `17:00 31/30/1.033`, `18:00 17/30/0.567`, `19:00 1/34/0.029`, `20:00 0/38/0.0`, `21:00 0/12/0.0`, `22:00 0/5/0.0`; an incomplete hour (for example a missing T02 slot) is absent, not 0.

## Errors and edge cases
- Naive datetimes, missing HOURLY_SCHEMA columns, `weeks < 1`: `ValueError`. Empty `target`: empty series, no candidates. Empty `history`: every row `no_baseline`.
- **DST:** baselines are aligned in UTC (T02 note). `dst_mismatch` flags samples whose airfield-local UTC offset differs from the target hour's (`zoneinfo`, `AIRFIELD_TZ`); it only lowers confidence (0.85) and is listed in the coverage evidence. It does not realign. This hits EBBR 4 Nov (21 Oct is CEST) and EYVI 30 Oct. Stated as a limit.
- **Overlapping EBBR/EBLG radii:** T05 always passes the other monitored fields to T04 (`other_monitored`), which guards diversions; `unique_aircraft` and `n_samples` are shared across the two fields and are never added. The two events are linked via `related`.
- **History vs live baseline:** the history frames are the 10 s decimated adsb.lol heatmap (volunteer feeders only); live is 15 s from aggregator APIs. Level differences (especially in `n_samples`, holds) are possible. `movements` and the ground control are the robust metrics; the coverage evidence lists `baseline_sources`; T06 should compare history vs live on one overlapping day.
- Closures during hours with a norm under 6 movements per hour are not detectable; incidents last shorter than one hour are blurred by the hour grid (time precision about +-1 h; `time.start` is an hour start).
- A baseline week that was itself disrupted lowers `expected` and weakens the test (median helps only from 3 weeks).
- Two holds counted for one aircraft across a coverage hole (T04 known double count) do not matter: `aircraft_holding` is used.
- Store problems: `EventStore.append` is called once with the whole batch; evidence is already written (content-addressed, harmless if orphaned).
- Zero candidates is a normal result (exit 0).

## Tests
`tests/detectors/disruption_synth.py` (helper):
```python
def hourly_frame(airfield: str, hours: Sequence[datetime], *, movements=None, aircraft_holding=None, diversions=None, go_arounds=None,
                 complete=None, covered_frac=None, n_samples_ground=100, n_samples_enroute=100) -> pl.DataFrame:
    """HOURLY_SCHEMA frame; each metric argument is a sequence aligned with `hours` or None (zeros); complete defaults to True
    (covered_frac 1.0), other columns filled with plausible constants; dtypes exactly HOURLY_SCHEMA."""
def week_stack(airfield: str, target_hours: Sequence[datetime], weeks: Sequence[Mapping[str, Sequence[float]]]) -> pl.DataFrame:
    """Baseline frame: for k=1..len(weeks) the same hours shifted by -7k d with the given metric values."""
```
Constants: `H = datetime(2025, 9, 22, 17, tzinfo=UTC)` (hours 17..22 as the example table).

`tests/detectors/test_disruption_baseline.py`
1. `[a] test_baseline_median_ratio_and_zero_expected`: two weeks `[30, 34]` give `expected 32`, `n_baseline 2`, `window_days 14`; observed 16 gives `ratio 0.5`; weeks `[0, 0]` give `expected 0.0` and `ratio is None` and `Baseline(**row)` validates; weeks `[0, 1]` give `expected 0.5`, ratio observed/0.5. Invariant `(ratio is None) == (expected is None or expected == 0)` over the whole series.
2. `[a] test_poisson_and_surprise_reference_values`: `poisson_sf(3, 0.375)` is 0.00665 (+-1e-5), `poisson_cdf(0, 11.33)` is 1.2e-5 (+-1e-6), `poisson_sf(0, x) == 1`, large lambda (100) finite, and the reference table in Behaviour 5 (`spike 3 vs 0 = 2.18`, `drop 0 vs 38 = 11.0`, `drop 0 vs 5 = 1.45`, +-0.01 with weeks 2); `n_baseline = 1` gives a smaller surprise than 2 for the same data; p floor gives exactly `SURPRISE_CAP`.
3. `[a] test_incomplete_and_missing_baseline_samples`: one baseline week `complete=False` gives `n_baseline 1`, `expected` from the other; both incomplete gives `expected None`, `eligible False`, `reason "no_baseline"`; an incomplete target hour gives `observed None`, `eligible False`, `reason "incomplete"`; a target hour with no row in `target` is simply absent.
4. `[a] test_ground_control_outage_and_baseline_filter`: history ground level 100: target hour with `n_samples_ground=10` gives `reason "outage"`, `control_basis "ground"`; a baseline sample with ground 10 is not valid (`n_baseline` drops by one); with ground level 5 (below 20) and enroute 100 the basis is `"enroute"` and `n_samples_enroute=10` fails; with both unusable the basis is `"none"` and the hour is eligible.
5. `[a] test_dst_mismatch_flag`: EBBR target 2025-11-04 19:00Z with history 2025-10-28 (CET) and 2025-10-21 (CEST): `dst_mismatch True`; EKCH 22 Sep with 15 and 8 Sep: False; a mismatch in an unused (invalid) sample does not set the flag.
6. `[a] test_series_store_roundtrip_and_reader`: `BaselineSeriesStore.upsert` twice with the same series leaves one row per `(airfield, metric, t)`; `read_baseline_series("EKCH", "movements_per_hour", since, until, data_dir=tmp)` returns exactly the columns `t, observed, expected, ratio`, ascending, both bounds inclusive, incomplete and no-baseline hours omitted, empty frame with the same schema for an unknown airfield or metric; `BASELINE_WINDOW_DAYS == 14`; `BaselineSource(read_baseline_series, BASELINE_WINDOW_DAYS)` type-checks against the protocol; `HourlyFeatureStore.upsert(only_complete=True)` stores no incomplete hour and `read` returns exactly `HOURLY_SCHEMA` columns.

`tests/detectors/test_disruption_detect.py`
7. `[a] test_closure_flagged_merged_and_hysteresis`: the Data examples table (movements, hold 3 and diversions 2 at hour 19): one candidate, `start 19:00`, `end 22:00`, `hours` 19-21, `primary.metric == "movements_per_hour"`, `primary.hour == 20:00`, `observed 0`, `expected 38`, `ratio 0.0`; `supporting` contains `holds_per_hour` (3) and `diversions_per_hour` (2); hour 22 (quiet, edge) is not in the run; hour 21 is in it only through hysteresis (with `continue_surprise` raised to 5 the run is 19-20).
8. `[a] test_quiet_hour_and_threshold_negatives`: expected 3 movements, observed 0 gives no candidate (`testable False`); expected 30, observed 16 gives none (above `max_frac`); holds 2 vs 0 gives none; holds 4 vs 0 gives a `holds_per_hour` candidate (surprise 3.21) with `ratio None`; diversions 3 vs 0.5 expected gives none (surprise 1.39).
9. `[a] test_bridge_and_run_separation`: flagged hours 19 and 22 with hours 20, 21 quiet (expected 4, observed 0, `bridge_hours 2`): one candidate 19-23 with `n_hours 4`; with `bridge_hours 1` two candidates; an eligible normal hour (expected 30, observed 29) between two flagged hours gives two candidates; an incomplete hour between two flagged hours gives two candidates; quiet hours at the edges are never included.
10. `[a] test_partial_tail_and_outage_never_flag`: last hour `covered_frac 0.5`, `complete False`, movements 0 vs expected 40: flagged only with `allow_partial_tail=True` (`partial True`, `expected` scaled to 20, `Candidate.end` equals `window_end`, `partial_tail True`, confidence below the same candidate on a complete hour by the factor 0.8); with `allow_partial_tail=False` nothing; a middle hour with `complete False` and zeros never flags; a hour with `n_samples_ground` collapsed to 10 never flags (outage).
11. `[a] test_score_and_confidence_formulas`: the example gives `score 0.921` and `confidence 0.667` (+-0.002); `n_baseline` 1/2/3/4 give `c_base` 0.5/0.667/0.833/1.0; one metric and 1 h gives `c_agree 0.6`, `c_dur 0.85`; dst, partial and `control "none"` multiply as specified; clamps at 0.10 and 0.95; `score` stays in [0, 1] and is monotone in surprise, support count and duration; a candidate below `min_confidence` is removed by the runner helper (see test 15).

`tests/detectors/test_disruption_event.py`
12. `[b] test_build_event_valid_and_schema`: `build_event` of the test-7 candidate validates as `Event`; `baseline.window_days == 14`, ratio rule holds, `subject.airfield == "EKCH"`, `subject.kind == airfield`, `location.h3 == MONITORED["EKCH"].h3`, `provenance.detector == "airport_disruption@0.1"`, `summary` starts with `"Movements fell to 0/h vs 38 expected at EKCH"` and is at most 500 characters, `time.end >= time.start`; a holds-primary candidate gives `"4 aircraft holding at EKCH"` and, with expected 0, `"vs 0.0 expected"` instead of a ratio; `baseline.ratio is None` there.
13. `[b] test_evidence_track_coverage_chips_order`: a fake `EvidenceWriter` records calls; with `manoeuvres` and `states` the order is `track` then `coverage`, final ids `ev1`, `ev2`; the track states contain only the held/diverted aircraft (diversion ranked first), at most `MAX_TRACK_AIRCRAFT`, within `[start - 10 min, end]`; no manoeuvres gives only `coverage`; `EmptyTrackError` is swallowed (warning); the coverage payload has the `schema`, per-hour table, `limits` list and the baseline timestamps; with two fake `Chip`s the ids become `ev1..ev4` with chips last and a `copernicus-cdse` source in provenance; with no `evidence` writer the event has no evidence.
14. `[b] test_guard_dedupe_and_escalation`: with a real `EventStore(tmp)`: first run inserts 1; the identical second run inserts 0 (`suppressed_by_guard 1`); a candidate within 2 h after the stored event's end with a lower or equal score is suppressed; one more than 2 h later is kept with `related == []`; a candidate within the gap with `score` higher by 0.15 or more is kept and `related == [stored id]`; three stored events in the incident suppress any further one; `bypass_guard=True` inserts regardless; `link_related` links an EBBR and an EBLG event of the same call (overlapping times) and does not link EKCH and ENGM.
15. `[b] test_run_backtest_event_wiring`: monkeypatch `airport_disruption.compute_airfield_features`, `scan_history`, `data_intervals` (module-level names) with stubs returning prepared `FeatureResult`s: every T04 call receives `other_airfields` equal to the 6 other monitored fields and the `data_intervals` the stub returned, the baseline calls use windows `[start - 7k d, end - 7k d)` for `k = 1, 2`, `HourlyFeatureStore` and `BaselineSeriesStore` files exist under `tmp/features` and `tmp/baselines` afterwards (not with `dry_run=True`), the event is appended once, the ground-truth pad override is used, an empty `data_intervals` gives `skipped == {"EKCH": "no_data"}` and no event, an empty baseline gives `"no_baseline"`; a candidate with confidence below `min_confidence` is counted in `suppressed_low_confidence` and not inserted.
16. `[b] test_run_window_live_and_chip_order`: stub states and a pre-filled `HourlyFeatureStore` (two baseline weeks for the needed hours): a partial current hour at `now = 20:30` with zero movements and `data_intervals=[(18:00, 20:30)]` yields an event with `time.end == now` and `partial_tail` in the summary; closed complete live hours are upserted with `source "live"` and the current partial hour is not; with an empty store `skipped == {A: "no_baseline"}`; with `with_chips=True` a monkeypatched `fetch_chips` is called after the guard, before `store.append` (call order recorded), and not called for a suppressed candidate; with `with_chips=False` it is never called.
17. `[b] test_cli_backtest`: `main(["backtest", "--events", "core", "--ground-truth", seed_copy, "--data-dir", tmp, "--dry-run"])` with `run_backtest_event` monkeypatched returns 0 and prints one JSON event line per candidate and nothing is written; `--events nonsense` returns 2; all events `no_data` returns 3; `prepare-baseline` with a bad ISO time returns 2.

Done when `uv run pytest tests/detectors -k disruption` passes (T05a: all `[a]` tests; T05b: all) and the existing suite stays green. No network in any test; `fetch_chips` is always monkeypatched.

## Out of scope
- Track analysis, holds, go-arounds, diversions (T04); history download (T02); the backtest scoring against ground truth, threshold sweeps, false-alarm statistics (T06); the live loop, poller uptime and webhook dispatch (T07).
- Local-time (DST-aware) baseline alignment, holiday and weather adjustment, a longer than N-week seasonal model, MAD or other robust scale estimates.
- Sub-hour time resolution of events; updating or extending a stored event (the store is append-only; the guard suppresses continuations).
- `gnss_interference`, `transponder_gap`; the alerts app; the REST/MCP contracts (the reader satisfies T11 as it stands).

## Review
<filled in by the reviewer: verdict + numbered issues>

## Deviations
<filled in by the implementer>

## Open questions
1. `BASELINE_WINDOW_DAYS` is 14 (orchestrator decision) but T11's spec text says 90; only text is stale (tests inject a stub). Update T11's spec and the CLAUDE.md §4.2 example summary ("90-day norm") when convenient.
2. `Event.baseline.metric` carries one metric; the summary carries the others. Confirm no need for a Contract field listing supporting metrics.
3. Live baseline for the demo needs T02 history of the previous two same weekdays at the demo hours (about 12 slots per week per airfield); who runs `fetch --date --slots` and `prepare-baseline` before the live demo (T07 spec or the orchestrator)?
4. Thresholds (`flag_surprise` 4.0 and 3.0, `max_frac` 0.5, `min_expected` 6, controls) are hand-set; T06 should report the false-alarm rate on the baseline days and may change defaults.
5. Event end is not extended after a live detection (append-only store). If the alerts app needs "closure ended" events, add a follow-up event type or a Contract change.
