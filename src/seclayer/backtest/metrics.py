"""Metrics and stable artifact serialization for T06."""

from __future__ import annotations

import csv
import json
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from .runner import BacktestResult, ControlResult, EventResult

SCHEMA_VERSION = "seclayer.backtest@1"


def score_results(events: Sequence[EventResult], controls: Sequence[ControlResult]) -> dict[str, int | float | None]:
    evaluated = [event for event in events if event.status == "evaluated"]
    hits = sum(event.hit is True for event in evaluated)
    offsets = [event.signed_onset_offset_minutes for event in evaluated if event.hit and event.signed_onset_offset_minutes is not None]
    adequate = [control for control in controls if control.status == "evaluated"]
    false_alarm_numerator = len({key for control in adequate for key in control.false_alarm_ids})
    return {
        "evaluated_events": len(evaluated),
        "hits": hits,
        "misses": len(evaluated) - hits,
        "excluded_events": len(events) - len(evaluated),
        "hit_rate": hits / len(evaluated) if evaluated else None,
        "median_signed_onset_offset_minutes": statistics.median(offsets) if offsets else None,
        "false_alarm_candidates": false_alarm_numerator,
        "adequately_covered_control_days": len(adequate),
        "observed_false_alarms_per_day": false_alarm_numerator / len(adequate) if adequate else None,
        "control_days": len(controls),
        "control_eligible_hours": sum(control.baseline_eligible_hours for control in controls),
        "control_archive_covered_hours": sum(control.archive_covered_hours for control in controls),
        "excluded_ground_truth_hours": sum(control.excluded_ground_truth_hours for control in controls),
        "excluded_selected_event_training_hours": sum(control.excluded_selected_event_training_hours for control in controls),
        "excluded_control_baseline_sample_hours": sum(control.excluded_control_baseline_sample_hours for control in controls),
        "inadequate_control_hours": sum(control.inadequate_hours for control in controls),
    }


def _utc(value: datetime | None) -> str:
    if value is None:
        return ""
    value = value.astimezone(UTC)
    return value.isoformat().replace("+00:00", "Z")


def _event_row(event: EventResult) -> dict[str, str | int | float]:
    return {
        "event_id": event.event_id,
        "airfield": event.airfield,
        "kind": event.kind or "",
        "time_confidence": event.time_confidence or "",
        "truth_start": _utc(event.truth_start),
        "truth_end": _utc(event.truth_end),
        "archive_covered_hours": event.archive_covered_hours,
        "baseline_eligible_hours": event.baseline_eligible_hours,
        "reason_counts": json.dumps(event.reason_counts, sort_keys=True, separators=(",", ":")),
        "missing_slots": json.dumps(event.missing_slots, separators=(",", ":")),
        "candidate_ids": json.dumps(tuple(sorted(event.candidate_ids)), separators=(",", ":")),
        "matched_candidate_id": event.matched_candidate_id or "",
        "hit": "" if event.hit is None else str(event.hit).lower(),
        "signed_onset_offset_minutes": "" if event.signed_onset_offset_minutes is None else event.signed_onset_offset_minutes,
        "status": event.status,
    }


def _control_row(control: ControlResult) -> dict[str, str | int | float]:
    return {
        "airfield": control.airfield,
        "start": _utc(control.start),
        "end": _utc(control.end),
        "archive_covered_hours": control.archive_covered_hours,
        "baseline_eligible_hours": control.baseline_eligible_hours,
        "reason_counts": json.dumps(control.reason_counts, sort_keys=True, separators=(",", ":")),
        "missing_slots": json.dumps(control.missing_slots, separators=(",", ":")),
        "candidate_ids": json.dumps(tuple(sorted(control.candidate_ids)), separators=(",", ":")),
        "false_alarm_ids": json.dumps(tuple(sorted(control.false_alarm_ids)), separators=(",", ":")),
        "excluded_ground_truth_hours": control.excluded_ground_truth_hours,
        "excluded_selected_event_training_hours": control.excluded_selected_event_training_hours,
        "excluded_control_baseline_sample_hours": control.excluded_control_baseline_sample_hours,
        "inadequate_hours": control.inadequate_hours,
        "status": control.status,
    }


def write_results(result: BacktestResult, output_dir: Path) -> tuple[Path, Path, Path]:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    event_path = output_dir / "events.csv"
    control_path = output_dir / "controls.csv"
    summary_path = output_dir / "summary.json"
    event_fields = list(_event_row(result.events[0]).keys()) if result.events else [
        "event_id", "airfield", "kind", "time_confidence", "truth_start", "truth_end", "archive_covered_hours",
        "baseline_eligible_hours", "reason_counts", "missing_slots", "candidate_ids", "matched_candidate_id", "hit",
        "signed_onset_offset_minutes", "status",
    ]
    control_fields = list(_control_row(result.controls[0]).keys()) if result.controls else [
        "airfield", "start", "end", "archive_covered_hours", "baseline_eligible_hours", "reason_counts", "missing_slots",
        "candidate_ids", "false_alarm_ids", "excluded_ground_truth_hours", "excluded_selected_event_training_hours",
        "excluded_control_baseline_sample_hours", "inadequate_hours", "status",
    ]
    with event_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=event_fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(_event_row(event) for event in result.events)
    with control_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=control_fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(_control_row(control) for control in result.controls)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "run_id": result.run_id,
        "config": {
            "events": result.config.events,
            "ground_truth": str(result.config.ground_truth),
            "data_dir": str(result.config.data_dir),
            "weeks": result.config.weeks,
            "pad_hours": result.config.pad_hours,
            "control_start": _utc(result.config.control_start) or None,
            "control_end": _utc(result.config.control_end) or None,
            "min_control_coverage": result.config.min_control_coverage,
            "min_eligible_hours_per_day": result.config.min_eligible_hours_per_day,
            "match_tolerance_seconds": result.config.match_tolerance.total_seconds(),
        },
        "metrics": result.summary,
        "events": [_event_row(event) for event in result.events],
        "controls": [_control_row(control) for control in result.controls],
        "data_manifest": result.data_manifest,
        "limitations": result.data_manifest.get("limitations", []),
    }
    summary_path.write_text(json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return event_path, control_path, summary_path


def render_summary(result: BacktestResult) -> str:
    metrics = result.summary
    hit_rate = metrics["hit_rate"]
    false_rate = metrics["observed_false_alarms_per_day"]
    lines = [
        f"Backtest {result.run_id}",
        f"Events: {metrics['hits']} hits / {metrics['evaluated_events']} evaluated; "
        f"{metrics['misses']} misses, {metrics['excluded_events']} excluded; "
        f"hit rate {hit_rate:.3f}" if hit_rate is not None else
        f"Events: {metrics['hits']} hits / {metrics['evaluated_events']} evaluated; "
        f"{metrics['misses']} misses, {metrics['excluded_events']} excluded; hit rate unavailable (no evaluated denominator)",
        f"Approximate signed onset offset median: {metrics['median_signed_onset_offset_minutes']} minutes "
        "(negative means candidate onset precedes the label; not detection latency).",
    ]
    if false_rate is None:
        lines.append("Held-out controls: false alarms/day unavailable (no adequately covered control day or no control period).")
    else:
        lines.append(f"Held-out controls: {metrics['false_alarm_candidates']} false alarms / "
                     f"{metrics['adequately_covered_control_days']} adequately covered days = {false_rate:.3f}/day.")
    lines.append("ADS-B anomaly evidence only; no drone/balloon identification. Small selected case set; not a general performance estimate.")
    return "\n".join(lines)
