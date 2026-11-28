# T06 Real-data backtest and demo metrics
Status: done
Brief: Reproducibly run the frozen `airport_disruption` detector against the 2025 closure ground truth and score event hits, signed detection lag, and observed false alarms per adequately covered held-out control day. Report coverage, missingness, and denominators beside every metric; do not tune on evaluation outcomes or claim the detector identifies drones/balloons.

## Goal
Add an offline CLI/library that evaluates T05 detector events against `backtest/ground_truth.csv` and writes machine-readable results plus a concise human-readable summary. Support `core`, `all`, and explicit event IDs; default core selection must retain EKCH 22 Sep, EDDM 2 Oct, and EBBR 4 Nov. Use only data already fetched by T02; never fetch data or call Copernicus. The detector recognizes anomalous airport operations, not the cause (drone or balloon).

Metrics are descriptive on this small, selected case set, not a general performance estimate. Include the event-level eligible/covered counts and exact denominators so incomplete data cannot silently become misses or negatives. All closures in the CSV remain selectable, including ENGM, EBLG, and all three EYVI dates; keep same-day/nearby field events distinct by ground-truth ID.

## Files
- create: `src/seclayer/backtest/__init__.py`
- create: `src/seclayer/backtest/runner.py`
- create: `src/seclayer/backtest/metrics.py`
- create: `src/seclayer/backtest/cli.py`
- create: `src/seclayer/backtest/__main__.py`
- create: `tests/backtest/test_runner.py`
- create: `tests/backtest/test_metrics.py`
- create: `tests/backtest/test_cli.py`
- modify: `backtest/ground_truth.csv` only if correcting/adding sourced closure rows; preserve existing rows and cite source URLs. No threshold or preset edits are part of T06.
- runtime outputs: under configured `data_dir/backtest/` (ignored data), never committed.

## Interfaces

### runner.py
```python
@dataclass(frozen=True)
class BacktestConfig:
    events: str = "core"                 # passed to select_events
    ground_truth: Path = DEFAULT_GROUND_TRUTH
    data_dir: Path = field(default_factory=lambda: get_settings().data_dir)
    weeks: int = DEFAULT_BASELINE_WEEKS
    pad_hours: float = 1.0
    control_start: datetime | None = None  # UTC, inclusive
    control_end: datetime | None = None    # UTC, exclusive
    min_control_coverage: float = 0.95
    min_eligible_hours_per_day: int = 18
    match_tolerance: timedelta = timedelta(hours=1)
    output_dir: Path | None = None         # default data_dir / "backtest"
    run_id: str | None = None
    # detector/track configs use their T05/T04 defaults; no CLI threshold tuning

@dataclass(frozen=True)
class EventResult:
    event_id: str
    airfield: str
    kind: str | None
    time_confidence: str | None
    truth_start: datetime
    truth_end: datetime
    archive_covered_hours: int
    baseline_eligible_hours: int
    reason_counts: dict[str, int]             # distinct target hours by T05 reason
    missing_slots: tuple[str, ...]
    candidate_ids: tuple[str, ...]           # stable candidate keys, not ULIDs
    matched_candidate_id: str | None
    hit: bool | None                       # None when event window is not evaluable
    signed_onset_offset_minutes: float | None # candidate.time.start - truth_start; negative = candidate onset precedes label
    status: str                            # "evaluated" | "insufficient_coverage" | "no_baseline" | "no_data"

@dataclass(frozen=True)
class ControlResult:
    airfield: str
    start: datetime
    end: datetime
    archive_covered_hours: int
    baseline_eligible_hours: int
    reason_counts: dict[str, int]             # distinct target hours by T05 reason
    missing_slots: tuple[str, ...]
    candidate_ids: tuple[str, ...]           # stable candidate keys, not ULIDs
    false_alarm_ids: tuple[str, ...]         # stable candidate keys
    excluded_ground_truth_hours: int
    excluded_selected_event_training_hours: int
    excluded_control_baseline_sample_hours: int
    inadequate_hours: int
    status: str                            # "evaluated" | "insufficient_coverage" | "no_data"

@dataclass(frozen=True)
class BacktestResult:
    run_id: str
    config: BacktestConfig
    events: tuple[EventResult, ...]
    controls: tuple[ControlResult, ...]
    summary: dict[str, int | float | None]
    data_manifest: dict[str, object]
    event_path: Path
    control_path: Path
    summary_path: Path

def run_backtest(config: BacktestConfig = BacktestConfig(), *, detector: Callable[..., DisruptionRunReport] | None = None,
                 now: datetime | None = None) -> BacktestResult: ...
```

The default detector adapter calls T05 `run_backtest_event` with `dry_run=True`, `bypass_guard=True`, `with_chips=False`, `evidence=None`, `store=None`, and frozen T04/T05 defaults. It collects candidates, `series` and skipped status from each `DisruptionRunReport`; `series` is the in-memory `BASELINE_SCHEMA` diagnostic frame, including `eligible`, `reason`, `covered_frac`, `control_basis`, and `baseline_samples` (list of exact `{t, source}` baseline inputs). There are no event, evidence, feature-cache, or baseline-series writes. For control periods it creates a synthetic `GroundTruthEvent` per airfield/day with explicit zero padding and start/end clipped to the requested UTC hour grid, then invokes this same adapter; the synthetic label only defines the evaluation window and is never passed into detector calculations. The accepted T05 `dry_run` contract leaves the data directory unchanged. T06 must not modify T05's contract.

Across per-event and per-control calls, deduplicate candidates by `(airfield, time.start, time.end, detector, detector_config_fingerprint)`. Preserve all contributing T05 event IDs as sorted `source_event_ids`; candidate key is the stable serialized form of this tuple and is independent of generated ULIDs/run IDs. If exact keys collide but candidate primary metric or score differs, retain the candidate with greatest score, then lexical primary metric, and record the collision in the manifest. Matching and false-alarm counts use these deduplicated keys.

### metrics.py
```python
def score_results(events: Sequence[EventResult], controls: Sequence[ControlResult]) -> dict[str, int | float | None]: ...
def write_results(result: BacktestResult, output_dir: Path) -> tuple[Path, Path, Path]: ...
def render_summary(result: BacktestResult) -> str: ...
```

### CLI
`python -m seclayer.backtest [--events core|all|ID[,ID...]] [--ground-truth PATH] [--data-dir PATH] [--weeks N] [--pad-hours H] [--control-start UTC] [--control-end UTC] [--output-dir PATH] [--dry-run]`

The runner is always read-only with respect to EventStore/evidence; `--dry-run` means do not write result artifacts (it may still read T02 data and use T05's documented feature cache). Default outputs are `events.csv`, `controls.csv`, and `summary.json` under output_dir. Print `render_summary` to stdout. Exit 0 when run completed, including zero detections or explicitly reported unavailable events; nonzero for malformed configuration, invalid selection, or unreadable output/data schema.

## Behaviour

1. Load ground truth via T02 `load_ground_truth`/`select_events`; preserve selected order. Default selection is `core`. The `core` preset is exactly EKCH 22 Sep, EDDM 2 Oct, EBBR 4 Nov; never silently substitute other cases. `all` covers all named airports present in the source CSV, including Vilnius (EYVI) and Liège (EBLG). Explicit IDs use T02 semantics.
2. For each selected event, call the T05 per-event backtest entry point with its default detector and baseline configuration. T06 adds no threshold-search, parameter sweep, post-hoc tuning, or label-derived detector inputs. Use a deterministic `run_id` based on requested selection/config unless an explicit ID is supplied. Bypass duplicate-event guard only inside the isolated evaluation run so repeated runs produce the same result; do not append to the user's event store.
3. For event scoring, the observation denominator is the set of distinct UTC hours whose full hour intersects the unpadded truth interval `[truth_start, truth_end)`. Padding is used only by T05 to compute detector context and baseline; it never adds evaluation hours or masks missing closure observations. Query T02 `data_intervals`/`missing_slots` for truth interval. Report `archive_covered_hours` as distinct truth hours for which every half-hour T02 slot intersecting that hour has valid metadata listing the airfield (processed empty slots count as covered); this is archive coverage only and says nothing about feeder reception. `baseline_eligible_hours` is distinct truth hours with `eligible=True` for at least one detector metric row in T05's in-memory `series`. For each distinct target hour, report its T05 `reason` (deduplicated across metric rows with precedence `outage` > `incomplete` > `control_unavailable` > `no_baseline` > eligible/null); do not infer usable reception coverage from `no_baseline`, `control_basis`, or `covered_frac`. A `no_baseline` hour is not baseline-eligible; `outage`, `incomplete`, and `control_unavailable` hours are not baseline-eligible; missing T02 hours are neither archive-covered nor baseline-eligible. Never sum rows across metrics as hours.
4. Match each GT event to at most one deduplicated candidate of the same airfield whose interval overlaps the ground-truth interval expanded by `match_tolerance` on both ends. For multiple candidates, maximize cardinality then total overlap duration against expanded intervals, then minimize total absolute onset offset; break remaining ties by sorted GT event ID and candidate key. Keep candidates and labels separate: especially EBBR/EBLG same-incident events are distinct; do not merge by related links. This hour-grid tolerance lets pre-closure operational anomalies count as leads while still reporting onset offset.
5. An event is `evaluated` only if at least `ceil(0.5 * N_truth_hours)` distinct truth hours are baseline-eligible. A matched candidate is a hit; otherwise a miss. Below that threshold it is `insufficient_coverage`, with `hit=null` and excluded from hit-rate denominator. If there are no baseline-eligible hours, status is `no_baseline`; if there are no archive-covered truth hours, status is `no_data`. Hit rate = matched evaluated events / evaluated events; report `evaluated_events`, `hits`, `misses`, `excluded_events` explicitly. Do not score inaccessible truth windows as negatives.
6. Report `signed_onset_offset_minutes = (candidate.time.start - truth.start)` for each hit and its median. This is an onset-time offset, not detector alert latency: T06 does not measure detection latency using `detected_at`. Label the offset approximate because candidate time is hourly and several ground-truth times are news estimates. Preserve `kind`/`time_confidence` as context only; do not claim drone/balloon classification.
7. Controls are held-out negative periods explicitly selected with `--control-start` and `--control-end` (UTC, half-open). Partition the requested hour grid into UTC days and invoke the same detector for each requested airfield/day using the synthetic zero-pad window described above; if omitted, report false alarms/day as null with reason `no_control_period`, not zero. A control hour is excluded if it intersects any ground-truth closure expanded by match tolerance, for every row in the full CSV irrespective of selected subset. Also distinguish two forms of training leakage: (a) exclude target control hours that are among the previous `7 * weeks` same UTC weekday/hour observations used to train any selected closure event's baseline; and (b) exclude prior-week sample hours used to form each control target hour's own baseline from the false-alarm observation denominator. These prior samples may still be used as baseline inputs for their later control target; they are not counted as evaluated negatives. Report both exclusion counts separately. A candidate counts as a false alarm only when its start hour is an evaluated eligible negative hour and it does not overlap any closure buffer. Overlapping closure-buffer portions are omitted and counted, never relabeled negative.
8. Control `archive_covered_hours` and `baseline_eligible_hours` use the same distinct-hour rules as event scoring; retain per-reason counts so incomplete, outage, no-baseline, and control-unavailable hours remain distinguishable. A control UTC day is adequately covered only when at least `min_eligible_hours_per_day` baseline-eligible negative hours and `min_control_coverage` fraction of non-excluded requested hours are baseline-eligible. Calculate observed false alarms/day = distinct deduplicated false-alarm candidates / adequately covered control days. Report false-alarm numerator, adequate-day denominator, both coverage counts, reason counts, excluded GT hours, selected-event-training target hours, control-baseline-training sample hours, and inadequate days. If no adequate day exists, value is null. This is an observed rate on the chosen held-out period, not a population estimate.
9. Write stable CSVs with one row per selected event/control day, ISO UTC timestamps, empty fields for nulls, sorted candidate IDs, and a JSON summary with schema version, run/config, metrics, exact denominators, per-airfield coverage/missing-slot counts, and data manifest (selected event IDs, source CSV SHA-256, T02 slot metadata dates/slot keys and missing slots, T04/T05 package versions/config defaults). Output directories are created as needed. No output includes raw aircraft state vectors.
10. Every summary includes limitation text: ADS-B anomaly evidence only; no drone/balloon identification; selected small case set; heatmap is decimated volunteer-feeder data; detector is hourly; closure times may be approximate; baseline is thin and UTC-aligned; airfield coverage is not guaranteed by archive slot presence. EKCH/EBBR/EBLG nearby-airfield overlap must be called out when those fields are selected.

## Data examples
For EKCH 22 Sep, if the detector candidate starts 2025-09-22T18:00Z and the labelled start is 18:30Z, the signed onset offset is -30 minutes (candidate onset precedes labelled onset by an estimated 30 minutes at hourly resolution). It is not detection latency and is not evidence of detecting a drone. A target with 0 baseline-eligible closure hours has status `no_baseline` when archive data exists, otherwise `no_data`; it has null `hit` and is excluded from the hit-rate denominator.

A real partial-data illustration (not a score): the Copenhagen fetch has 24/36 planned slots available across 22 Sep target and the 15 Sep control; all 12 slots for 8 Sep are `missing_in_archive`. T04 reports EKCH movements 1/0/0 at 19/20/21Z on 22 Sep versus 42/43/37 on 15 Sep. With only one baseline week, 15 Sep is baseline training, so it cannot be counted as held-out false-alarm time. This illustration must not be encoded as a passing accuracy claim.

## Errors and edge cases
- Reject naive or reversed control times, invalid week count, non-finite/negative tolerance or thresholds, and unknown event IDs with a clear CLI error.
- Missing event slots, absent Parquet, invalid slot metadata, and unavailable baselines remain visible in status and manifest; never fill them with zero.
- Empty detector result is valid. Repeated same-airfield events and nearby EBBR/EBLG events are not collapsed.
- Duplicate candidate IDs/keys, candidates spanning an excluded closure/control boundary, no control window, and zero eligible control days are handled deterministically and reported.
- Source CSV hash or selected IDs are included so a changed truth file cannot be mistaken for the same run.
- The output summary must not imply that all eligible hours are independent samples or that observed false alarms/day generalizes beyond the selected control period.

## Tests
Use temporary data directories and synthetic T02 slots/T04 hourly frames plus an injected detector callable; tests must make no network requests and must not depend on real backtest data.

- `test_core_preset_is_exact_three_and_all_includes_vilnius_and_liege`: core IDs exactly EKCH/EDDM/EBBR; all preserves EBLG, EYVI and ENGM.
- `test_event_hit_and_signed_onset_offset`: candidate starts 30 minutes before a medium-confidence label; hit and -30-minute onset offset, not latency.
- `test_candidate_dedup_and_matching_are_stable`: duplicate intervals/configs across calls collapse to one candidate key retaining source IDs; overlapping same-field labels yield deterministic maximum-cardinality assignment; EBBR and EBLG remain separate.
- `test_truth_hour_denominators_ignore_padding_and_are_distinct`: padded target rows do not expand event denominator; multiple metric rows count once per UTC hour.
- `test_archive_and_baseline_eligible_hour_counts_are_distinct`: all counts deduplicate metric rows; no-baseline, outage, incomplete, and control-unavailable reasons remain explicit; no inferred usable-coverage count is emitted.
- `test_missing_slots_and_no_baseline_are_explicit`: missing archive slots and T05 no-baseline status appear in output, not zero-valued observations.
- `test_control_invokes_detector_without_labels_and_excludes_training_hours`: synthetic zero-pad truth windows run the same detector, do not inject closure labels, and separately count selected-event training targets and control baseline sample hours.
- `test_control_rate_uses_adequate_days_only`: false alarms/day denominator includes only days meeting both thresholds; zero adequate days yields null.
- `test_no_control_period_reports_null_rate`: no control configured does not imply zero false alarms/day.
- `test_outputs_are_stable_and_include_denominators_and_manifest`: canonical JSON and sorted CSV rows include source hash, selected IDs, coverage, missing slots and exact numerators/denominators.
- `test_cli_zero_detections_succeeds_and_dry_run_writes_nothing`: exit 0, summary shown, no files under dry-run.
- `test_runner_never_fetches_or_writes_events_or_evidence`: injected fake detector and event/evidence stores show no fetch, append, chip, or evidence calls.

## Out of scope
- Fetching or repairing T02 data; network access; Copernicus imagery.
- Detector threshold tuning, training, or selection using these test labels.
- Identifying whether a drone, balloon, weather, ATC decision, or another cause produced an anomaly.
- Generalizing benchmark metrics to all European airports or estimating statistical confidence intervals from this small sample.
- Changing Event schema, T02/T04/T05 interfaces, detector logic/default thresholds, or ground-truth labels without sourced evidence and review.

## Review
CHANGES
1. **MEDIUM — The “signed detection lag” is actually an onset-time offset.** `candidate.time.start - truth_start` compares two onset estimates; it does not measure when the detector raised/issued the alert. T05 sets `Event.time.detected_at` separately (in backtests, usually current run time), and its hourly candidate start may precede the labelled closure. Rename the field/metric and all prose/examples to `signed_onset_offset_minutes` (negative = candidate onset precedes labelled onset), and explicitly state that T06 does not measure detection latency. If true detection latency is desired, define its timestamp and use `detected_at` instead.
2. **MEDIUM — Eligible-hour denominator is ambiguous against T05's per-metric rows.** T05 `BASELINE_SCHEMA` has one `eligible` row per `(airfield, metric, t)`, so summing rows can count one UTC hour multiple times, while control/coverage eligibility is not the same as having a baseline. Define `eligible_hours` as distinct UTC hours and specify the aggregation (for example, a target hour is baseline-eligible if any detector metric row is eligible); separately define `covered_hours` from distinct complete T04 hours whose T05 coverage control passed, using `control_basis`/coverage fields, independent of `n_baseline`. State how `no_baseline`, `outage`, and incomplete rows affect each count. Apply the same distinct-hour rule to event and control denominators.
3. **MEDIUM — Candidate identity across per-event T05 calls is not stable enough for one-to-one matching.** T05 `run_backtest_event` is called once per truth row and `build_event` assigns a new ULID from `detected_at`; overlapping padded windows can therefore return the same operational candidate with different event IDs. The assignment rule's “candidate can match at most one GT row” does not say how these duplicate representations are collapsed, and false alarms can be double-counted too. Define a deterministic candidate key/deduplication rule across calls (at minimum same airfield and identical candidate interval/config), retain the contributing T05 event IDs for audit, and specify that matching and false-alarm counts use the deduplicated candidates.
4. **LOW — Control execution is not fully tied to the frozen T05 interface.** T05 exposes `run_backtest_event(GroundTruthEvent, ...)`, not a control-period API, and returns candidates but not a directly named set of eligible negative hours. Specify how T06 invokes the same frozen detector for each control-day window without supplying labels as detector input, and which T05 target-series/hourly fields it reads to determine eligible negative hours. Keep the prior-weeks baseline samples excluded from observed control hours, but clarify that those samples may still be used by T05 to form the baseline for a later control hour (or otherwise define a fully disjoint split).

Round 2 — CHANGES
The four prior review items are addressed: the metric is now explicitly an onset offset rather than latency; event/control counts use distinct hours and separate archive, coverage-control, and baseline-eligible counts; candidate keys are stable across T05 calls; and synthetic zero-pad control windows use the same detector without passing labels, with both training-hour exclusions and dry-run behavior described. Two details still need correction:
1. **MEDIUM — Coverage-usable hours are not currently derivable correctly from T05 series.** T05 `reason` is one of `incomplete`, `outage`, `no_baseline`, or `control_unavailable`; `control_basis` is `ground`, `enroute`, or `none`. T06 §3 excludes `control_basis == "outage"` (a value T05 never emits), so outage rows with a usable-looking basis can be counted as coverage-usable, and `control_unavailable`/`none` is not explicitly excluded. Define usable as a distinct truth hour with a T05 row, `reason` not in `{incomplete, outage, control_unavailable}`, and `control_basis` in `{ground, enroute}`; this retains `no_baseline` as archive/reception usable but baseline-ineligible. Confirm event and control rules use this same predicate. T05 report-level `skipped` values (`no_data`, `no_baseline`) should determine event status only when there are no target series rows to classify.
2. **LOW — `store=None` conflicts with the accepted T05 signature.** The default adapter says it invokes `run_backtest_event(..., store=None)`, but T05 requires `store: EventStore`. Use an isolated in-memory `EventStore` with `bypass_guard=True` and `dry_run=True`, and state that T05's dry-run path does not append to it or write its feature/baseline caches. This keeps the read-only guarantee grounded in the actual interface.

Orchestrator resolution: T06 reports distinct archive-covered and baseline-eligible hours with reason counts. The approved T05 dry-run entry point accepts an omitted store. T06 is approved.

## Deviations
- Control periods score only whole UTC hours contained in the requested interval. Partial boundary hours are excluded from both the false-alarm numerator and its coverage denominator.
