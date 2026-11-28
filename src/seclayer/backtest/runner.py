"""Read-only orchestration and scoring inputs for the T06 backtest."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Callable

import polars as pl

from seclayer.config import get_settings
from seclayer.detectors.airport_disruption import DisruptionRunReport, run_backtest_event
from seclayer.detectors.baselines import DEFAULT_BASELINE_WEEKS, METRICS
from seclayer.detectors.config import DEFAULT_CONFIG
from seclayer.detectors.disruption import DisruptionConfig
from seclayer.ingest.history import (
    DEFAULT_GROUND_TRUTH,
    GroundTruthEvent,
    SlotKey,
    load_ground_truth,
    missing_slots,
    read_meta,
    select_events,
)
from seclayer.ingest.history.plan import slots_overlapping


@dataclass(frozen=True)
class BacktestConfig:
    events: str = "core"
    ground_truth: Path = DEFAULT_GROUND_TRUTH
    data_dir: Path = field(default_factory=lambda: get_settings().data_dir)
    weeks: int = DEFAULT_BASELINE_WEEKS
    pad_hours: float = 1.0
    control_start: datetime | None = None
    control_end: datetime | None = None
    min_control_coverage: float = 0.95
    min_eligible_hours_per_day: int = 18
    match_tolerance: timedelta = timedelta(hours=1)
    output_dir: Path | None = None
    run_id: str | None = None
    write_artifacts: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.weeks, bool) or not isinstance(self.weeks, int) or self.weeks < 1:
            raise ValueError("weeks must be an integer >= 1")
        if not math.isfinite(self.pad_hours) or self.pad_hours < 0:
            raise ValueError("pad_hours must be finite and non-negative")
        if not math.isfinite(self.min_control_coverage) or not 0 <= self.min_control_coverage <= 1:
            raise ValueError("min_control_coverage must be finite and in [0, 1]")
        if (isinstance(self.min_eligible_hours_per_day, bool)
                or not isinstance(self.min_eligible_hours_per_day, int)
                or self.min_eligible_hours_per_day < 0):
            raise ValueError("min_eligible_hours_per_day must be an integer >= 0")
        if not math.isfinite(self.match_tolerance.total_seconds()) or self.match_tolerance.total_seconds() < 0:
            raise ValueError("match_tolerance must be finite and non-negative")
        for label, value in (("control_start", self.control_start), ("control_end", self.control_end)):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{label} must be timezone-aware UTC")
            if value is not None and value.utcoffset() != timedelta(0):
                raise ValueError(f"{label} must be UTC")
        if (self.control_start is None) != (self.control_end is None):
            raise ValueError("control-start and control-end must be supplied together")
        if self.control_start is not None and self.control_end <= self.control_start:
            raise ValueError("control-end must be after control-start")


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
    reason_counts: dict[str, int]
    missing_slots: tuple[str, ...]
    candidate_ids: tuple[str, ...]
    matched_candidate_id: str | None
    hit: bool | None
    signed_onset_offset_minutes: float | None
    status: str


@dataclass(frozen=True)
class ControlResult:
    airfield: str
    start: datetime
    end: datetime
    archive_covered_hours: int
    baseline_eligible_hours: int
    reason_counts: dict[str, int]
    missing_slots: tuple[str, ...]
    candidate_ids: tuple[str, ...]
    false_alarm_ids: tuple[str, ...]
    excluded_ground_truth_hours: int
    excluded_selected_event_training_hours: int
    excluded_control_baseline_sample_hours: int
    inadequate_hours: int
    status: str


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


def _hour_floor(value: datetime) -> datetime:
    value = value.astimezone(UTC)
    return value.replace(minute=0, second=0, microsecond=0)


def _truth_hours(start: datetime, end: datetime) -> list[datetime]:
    hour = _hour_floor(start)
    output: list[datetime] = []
    while hour < end:
        if hour + timedelta(hours=1) > start:
            output.append(hour)
        hour += timedelta(hours=1)
    return output


def _full_control_hours(start: datetime, end: datetime) -> list[datetime]:
    """Control negatives are whole UTC hours fully inside the requested [start, end)."""
    start = start.astimezone(UTC)
    end = end.astimezone(UTC)
    first = _hour_floor(start)
    if first < start:
        first += timedelta(hours=1)
    final = _hour_floor(end)
    output: list[datetime] = []
    hour = first
    while hour + timedelta(hours=1) <= end and hour < final + timedelta(hours=1):
        output.append(hour)
        hour += timedelta(hours=1)
    return output


def _archive_hours(data_dir: Path, airfield: str, hours: list[datetime]) -> set[datetime]:
    good: set[datetime] = set()
    for hour in hours:
        slots = slots_overlapping(hour, hour + timedelta(hours=1))
        if slots and all((meta := read_meta(data_dir, key)) is not None and airfield in meta.airfields for key in slots):
            good.add(hour)
    return good


def _series_hour_state(series: pl.DataFrame, target_hours: set[datetime]) -> tuple[set[datetime], set[datetime], Counter[str]]:
    if series.is_empty():
        return set(), set(), Counter()
    required = {"t", "eligible", "reason", "control_basis"}
    if not required <= set(series.columns):
        raise ValueError(f"T05 series missing required columns: {sorted(required - set(series.columns))}")
    rows: dict[datetime, list[dict]] = defaultdict(list)
    for row in series.iter_rows(named=True):
        moment = row["t"]
        moment = moment.astimezone(UTC)
        if moment in target_hours:
            rows[moment].append(row)
    baseline: set[datetime] = set()
    archive: set[datetime] = set()
    reasons: Counter[str] = Counter()
    reason_priority = {"outage": 6, "incomplete": 5, "control_unavailable": 4, "no_baseline": 3}
    for hour, entries in rows.items():
        if any(entry.get("eligible") is True for entry in entries):
            baseline.add(hour)
        usable = any(
            entry.get("reason") not in {"incomplete", "outage", "control_unavailable"}
            and entry.get("control_basis") in {"ground", "enroute"}
            for entry in entries
        )
        if usable:
            archive.add(hour)
        reasons_seen = {entry.get("reason") for entry in entries if entry.get("reason")}
        if reasons_seen:
            reasons[max(reasons_seen, key=lambda reason: reason_priority.get(reason, 0))] += 1
        elif any(entry.get("eligible") is True for entry in entries):
            reasons["eligible"] += 1
    return baseline, archive, reasons


def _baseline_sample_hours(series: pl.DataFrame) -> set[datetime]:
    """Return the actual T05 samples used, including target rows outside the label window."""
    if "baseline_samples" not in series.columns:
        return set()
    return {
        sample["t"].astimezone(UTC)
        for row in series.iter_rows(named=True)
        for sample in (row.get("baseline_samples") or [])
    }


def _candidate_interval(event: object) -> tuple[str, datetime, datetime, str, float, str]:
    airfield = event.subject.airfield
    start = event.time.start.astimezone(UTC)
    end = event.time.end.astimezone(UTC)
    detector = event.provenance.detector
    fingerprint = hashlib.sha256(json.dumps({
        "detector": detector,
        "baseline_window_days": event.baseline.window_days,
    }, sort_keys=True).encode()).hexdigest()
    key_tuple = (airfield, start.isoformat(), end.isoformat(), detector, fingerprint)
    key = json.dumps(key_tuple, separators=(",", ":"), ensure_ascii=True)
    return airfield, start, end, detector, float(event.score), key


def _dedupe_candidates(reports: list[tuple[str, DisruptionRunReport]]) -> tuple[dict[str, dict], list[dict]]:
    found: dict[str, dict] = {}
    collisions: list[dict] = []
    for source_id, report in reports:
        for event in report.events:
            airfield, start, end, detector, score, key = _candidate_interval(event)
            item = found.get(key)
            payload = {"key": key, "airfield": airfield, "start": start, "end": end,
                       "detector": detector, "score": score, "primary_metric": event.baseline.metric,
                       "source_event_ids": {source_id}, "event_ids": {event.id}}
            if item is None:
                found[key] = payload
                continue
            item["source_event_ids"].add(source_id)
            item["event_ids"].add(event.id)
            if score != item["score"] or event.baseline.metric != item["primary_metric"]:
                collisions.append({"candidate_key": key, "prior_score": item["score"],
                                   "score": score, "prior_primary_metric": item["primary_metric"],
                                   "primary_metric": event.baseline.metric})
                if score > item["score"] or (score == item["score"] and event.baseline.metric < item["primary_metric"]):
                    item["score"] = score
                    item["primary_metric"] = event.baseline.metric
    for item in found.values():
        item["source_event_ids"] = tuple(sorted(item["source_event_ids"]))
        item["event_ids"] = tuple(sorted(item["event_ids"]))
    return found, collisions


def _assign(events: list[GroundTruthEvent], candidates: dict[str, dict], tolerance: timedelta) -> dict[str, str]:
    """Exact deterministic maximum-cardinality/overlap/onset assignment."""
    ordered = sorted(events, key=lambda event: event.event_id)
    options: dict[str, list[tuple[str, float, float]]] = {}
    for truth in ordered:
        low = truth.start - tolerance
        high = truth.end + tolerance
        possible = []
        for key, candidate in candidates.items():
            if candidate["airfield"] != truth.airfield:
                continue
            overlap = (min(candidate["end"], high) - max(candidate["start"], low)).total_seconds()
            if overlap > 0:
                offset = abs((candidate["start"] - truth.start).total_seconds())
                possible.append((key, overlap, offset))
        options[truth.event_id] = sorted(possible)
    by_candidate: dict[str, set[str]] = defaultdict(set)
    for event_id, edges in options.items():
        for key, _, _ in edges:
            by_candidate[key].add(event_id)
    remaining = {event.event_id for event in ordered if options[event.event_id]}
    components: list[list[str]] = []
    while remaining:
        seed = min(remaining)
        component = {seed}
        frontier = [seed]
        while frontier:
            event_id = frontier.pop()
            neighbors = {neighbor for key, _, _ in options[event_id] for neighbor in by_candidate[key]}
            new = neighbors & remaining - component
            component.update(new)
            frontier.extend(sorted(new))
        remaining -= component
        components.append(sorted(component))

    assignment: dict[str, str] = {}
    for component in components:
        component_events = [event_id for event_id in component]
        best_assignment: dict[str, str] = {}
        best_score: tuple[int, float, float] = (-1, -1.0, math.inf)
        best_tie: tuple[tuple[str, str], ...] | None = None

        def visit(index: int, used: set[str], current: dict[str, str], overlap: float, offset: float) -> None:
            nonlocal best_assignment, best_score, best_tie
            if len(current) + len(component_events) - index < best_score[0]:
                return
            if index == len(component_events):
                score = (len(current), overlap, -offset)
                tie = tuple((event_id, current.get(event_id, "~")) for event_id in component_events)
                if score > best_score or (score == best_score and (best_tie is None or tie < best_tie)):
                    best_assignment = dict(current)
                    best_score = score
                    best_tie = tie
                return
            event_id = component_events[index]
            sorted_edges = sorted(options[event_id], key=lambda option: (-option[1], option[2], option[0]))
            for key, seconds, onset in sorted_edges:
                if key in used:
                    continue
                used.add(key)
                current[event_id] = key
                visit(index + 1, used, current, overlap + seconds, offset + onset)
                del current[event_id]
                used.remove(key)
            visit(index + 1, used, current, overlap, offset)

        visit(0, set(), {}, 0.0, 0.0)
        assignment.update(best_assignment)
    return assignment


def _assign_evaluable(events: list[GroundTruthEvent], candidates: dict[str, dict], statuses: dict[str, str],
                      tolerance: timedelta) -> dict[str, str]:
    return _assign([event for event in events if statuses.get(event.event_id) == "evaluated"], candidates, tolerance)


def _run_id(config: BacktestConfig, selected: list[GroundTruthEvent]) -> str:
    if config.run_id:
        return config.run_id
    payload = {"events": [event.event_id for event in selected],
               "ground_truth_sha256": hashlib.sha256(config.ground_truth.read_bytes()).hexdigest(),
               "weeks": config.weeks,
               "pad_hours": config.pad_hours, "control_start": _iso(config.control_start),
               "control_end": _iso(config.control_end),
               "min_control_coverage": config.min_control_coverage,
               "min_eligible_hours_per_day": config.min_eligible_hours_per_day,
               "match_tolerance_seconds": config.match_tolerance.total_seconds()}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]
    return f"backtest-{digest}"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def run_backtest(config: BacktestConfig = BacktestConfig(), *, detector: Callable[..., DisruptionRunReport] | None = None,
                 now: datetime | None = None) -> BacktestResult:
    del now  # Frozen run IDs do not depend on wall-clock execution time.
    truth_rows = load_ground_truth(config.ground_truth)
    selected = select_events(truth_rows, config.events)
    detector = detector or run_backtest_event
    run_id = _run_id(config, selected)
    reports: list[tuple[str, DisruptionRunReport]] = []
    raw_stats: dict[str, tuple[GroundTruthEvent, int, int, Counter[str], tuple[str, ...], str]] = {}
    manifest_slots: set[str] = set()
    manifest_missing: set[str] = set()
    airfield_slot_counts: dict[str, dict[str, int]] = defaultdict(lambda: {"planned": 0, "available": 0, "missing": 0})
    all_training_hours: set[tuple[str, datetime]] = set()
    for event in selected:
        call = detector(event, data_dir=config.data_dir, store=None, weeks=config.weeks,
                        pad_hours=config.pad_hours, run_id=run_id, dry_run=True, bypass_guard=True,
                        with_chips=False, evidence=None)
        reports.append((event.event_id, call))
        truth_hours = _truth_hours(event.start, event.end)
        archived = _archive_hours(config.data_dir, event.airfield, truth_hours)
        series_rows = call.series
        eligible, classified, reason_counts = _series_hour_state(series_rows, set(truth_hours))
        miss = missing_slots(config.data_dir, event.airfield, event.start, event.end)
        slots = slots_overlapping(event.start, event.end)
        for slot in slots:
            manifest_slots.add(f"{slot.day.isoformat()}/{slot.slot:02d}")
            airfield_slot_counts[event.airfield]["planned"] += 1
            meta = read_meta(config.data_dir, slot)
            if meta is not None and event.airfield in meta.airfields:
                airfield_slot_counts[event.airfield]["available"] += 1
        manifest_missing.update(f"{slot.day.isoformat()}/{slot.slot:02d}" for slot in miss)
        airfield_slot_counts[event.airfield]["missing"] += len(miss)
        all_training_hours.update((event.airfield, sample_hour)
                                  for sample_hour in _baseline_sample_hours(series_rows))
        skipped = call.skipped.get(event.airfield, "")
        raw_stats[event.event_id] = (event, len(archived), len(eligible & set(truth_hours)), reason_counts,
                                     tuple(sorted(f"{slot.day.isoformat()}/{slot.slot:02d}" for slot in miss)), skipped)

    candidates, collisions = _dedupe_candidates(reports)
    statuses: dict[str, str] = {}
    for event in selected:
        archived, eligible = raw_stats[event.event_id][1:3]
        skipped = raw_stats[event.event_id][5]
        truth_hour_count = len(_truth_hours(event.start, event.end))
        if archived == 0:
            statuses[event.event_id] = "no_data"
        elif eligible == 0 and skipped == "no_baseline":
            statuses[event.event_id] = "no_baseline"
        elif eligible < math.ceil(0.5 * truth_hour_count):
            statuses[event.event_id] = "insufficient_coverage"
        else:
            statuses[event.event_id] = "evaluated"
    assignment = _assign_evaluable(selected, candidates, statuses, config.match_tolerance)
    event_results: list[EventResult] = []
    for event in selected:
        archived, eligible, reasons = raw_stats[event.event_id][1:4]
        skipped = raw_stats[event.event_id][5]
        matching = assignment.get(event.event_id)
        status = statuses[event.event_id]
        hit = (matching is not None) if status == "evaluated" else None
        candidate = candidates.get(matching) if matching else None
        offset = ((candidate["start"] - event.start).total_seconds() / 60.0) if hit and candidate else None
        ids = tuple(sorted(key for key, candidate_item in candidates.items()
                           if candidate_item["airfield"] == event.airfield
                           and candidate_item["start"] < event.end + config.match_tolerance
                           and candidate_item["end"] > event.start - config.match_tolerance))
        event_results.append(EventResult(event.event_id, event.airfield, event.kind, event.time_confidence,
                                         event.start, event.end, archived, eligible, dict(reasons),
                                         raw_stats[event.event_id][4], ids, matching if hit else None,
                                         hit, offset, status))

    controls: list[ControlResult] = []
    control_slots: set[str] = set()
    control_missing: set[str] = set()
    if config.control_start is not None and config.control_end is not None:
        control_hours = _full_control_hours(config.control_start, config.control_end)
        airfields = sorted({event.airfield for event in selected})
        for airfield in airfields:
            days: dict[datetime, list[datetime]] = defaultdict(list)
            for hour in control_hours:
                days[_hour_floor(hour.replace(hour=0))].append(hour)
            day_runs: list[tuple[datetime, list[datetime], GroundTruthEvent, DisruptionRunReport]] = []
            sample_hours: set[datetime] = set()
            for day, requested in sorted(days.items()):
                synthetic = GroundTruthEvent(f"control-{airfield}-{day:%Y%m%d}", airfield,
                    requested[0], requested[-1] + timedelta(hours=1), None, None, 0.0, 0.0)
                report = detector(synthetic, data_dir=config.data_dir, store=None, weeks=config.weeks,
                                  pad_hours=0, run_id=run_id, dry_run=True, bypass_guard=True,
                                  with_chips=False, evidence=None)
                reports.append((synthetic.event_id, report))
                day_runs.append((day, requested, synthetic, report))
                sample_hours.update(_baseline_sample_hours(report.series))
            for day, requested, synthetic, report in day_runs:
                target = set(requested)
                eligible, classified, reasons = _series_hour_state(report.series, target)
                archived = _archive_hours(config.data_dir, airfield, requested)
                missing = missing_slots(config.data_dir, airfield, requested[0], requested[-1] + timedelta(hours=1))
                control_missing.update(f"{slot.day.isoformat()}/{slot.slot:02d}" for slot in missing)
                excluded_gt = {hour for hour in requested if any(
                    event.airfield == airfield and event.start - config.match_tolerance < hour + timedelta(hours=1)
                    and hour < event.end + config.match_tolerance for event in truth_rows)}
                excluded_training = {hour for hour in requested if (airfield, hour) in all_training_hours}
                excluded_samples = sample_hours & target
                excluded = excluded_gt | excluded_training | excluded_samples
                eligible_negative = eligible - excluded
                nonexcluded = len(target - excluded)
                day_coverage = len(eligible_negative) / nonexcluded if nonexcluded else 0.0
                adequate = len(eligible_negative) >= config.min_eligible_hours_per_day and day_coverage >= config.min_control_coverage
                control_candidates, new_collisions = _dedupe_candidates([(synthetic.event_id, report)])
                collisions.extend(new_collisions)
                closure_buffers = [(event.start - config.match_tolerance, event.end + config.match_tolerance)
                                   for event in truth_rows if event.airfield == airfield]
                keys = tuple(sorted(key for key, item in control_candidates.items()
                                    if item["airfield"] == airfield and item["start"] in eligible_negative
                                    and not any(item["start"] < end and start < item["end"] for start, end in closure_buffers)))
                false_ids = keys
                controls.append(ControlResult(airfield, requested[0], requested[-1] + timedelta(hours=1),
                    len(archived), len(eligible_negative), dict(reasons),
                    tuple(sorted(f"{slot.day.isoformat()}/{slot.slot:02d}" for slot in missing)), keys,
                    false_ids, len(excluded_gt), len(excluded_training), len(excluded_samples),
                    max(0, len(target) - len(eligible_negative)), "evaluated" if adequate else "insufficient_coverage"))
                control_slots.update(f"{slot.day.isoformat()}/{slot.slot:02d}" for slot in slots_overlapping(requested[0], requested[-1] + timedelta(hours=1)))

    from seclayer.backtest.metrics import render_summary, score_results, write_results

    metrics = score_results(event_results, controls)
    selected_ids = [event.event_id for event in selected]
    sha = hashlib.sha256(config.ground_truth.read_bytes()).hexdigest()
    manifest = {"selected_event_ids": selected_ids, "source_csv_sha256": sha,
                "t02_slot_keys": sorted(manifest_slots | control_slots),
                "missing_slots": sorted(manifest_missing | control_missing), "candidate_collisions": collisions,
                "candidate_keys": [{"key": item["key"], "source_event_ids": list(item["source_event_ids"]),
                                    "t05_event_ids": list(item["event_ids"]),
                                    "airfield": item["airfield"], "start": _iso(item["start"]), "end": _iso(item["end"])}
                                   for item in sorted(candidates.values(), key=lambda item: item["key"])],
                "airfield_slot_counts": {key: value for key, value in sorted(airfield_slot_counts.items())},
                "control_period_reason": "no_control_period" if config.control_start is None else None,
                "versions": _versions(),
                "config_defaults": {"t04_track": asdict(DEFAULT_CONFIG),
                                    "t05_weeks": DEFAULT_BASELINE_WEEKS,
                                    "t05_metrics": [asdict(metric) for metric in METRICS],
                                    "t05_disruption": asdict(DisruptionConfig())},
                "limitations": ["ADS-B anomaly evidence only; no drone/balloon identification.",
                    "Selected small case set; metrics are descriptive, not a general performance estimate.",
                    "Heatmap is decimated volunteer-feeder data; detector is hourly and closure times may be approximate.",
                    "Baseline is thin and UTC-aligned; archive slot presence does not guarantee airfield reception."]}
    if {event.airfield for event in selected} & {"EKCH", "EBBR", "EBLG"}:
        manifest["limitations"].append("Nearby-airfield overlap among EKCH, EBBR, and EBLG may affect attribution.")
    output_dir = config.output_dir or config.data_dir / "backtest"
    event_path, control_path, summary_path = output_dir / "events.csv", output_dir / "controls.csv", output_dir / "summary.json"
    result = BacktestResult(run_id, config, tuple(event_results), tuple(controls), metrics, manifest,
                            event_path, control_path, summary_path)
    # CLI controls artifact writing; library runs write deterministic artifacts by default.
    if config.write_artifacts:
        write_results(result, output_dir)
    return result


def _versions() -> dict[str, object]:
    import importlib.metadata

    versions: dict[str, object] = {}
    for package in ("seclayer", "polars"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "unknown"
    return versions
