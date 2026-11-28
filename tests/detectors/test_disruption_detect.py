from datetime import UTC, datetime, timedelta

import polars as pl

from disruption_synth import hourly_frame, hourly_row
from seclayer.detectors.baselines import build_baseline_series
from seclayer.detectors.disruption import DisruptionConfig, detect_disruptions, find_candidates


def test_movement_drop_becomes_candidate_with_primary_metric():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", t, movements=0)])
    history = hourly_frame([hourly_row("EKCH", t - timedelta(days=7 * week), movements=30) for week in (1, 2)])
    result = detect_disruptions(target, history)
    assert len(result) == 1
    assert result[0].primary.metric == "movements_per_hour"
    assert result[0].score >= 0.2
    assert result[0].confidence >= 0.25
    assert result[0].end == t + timedelta(hours=1)


def test_baseline_drop_does_not_flag_when_control_fails():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", t, movements=0, n_samples_enroute=0)])
    history = hourly_frame([hourly_row("EKCH", t - timedelta(days=7 * week), movements=30) for week in (1, 2)])
    assert detect_disruptions(target, history) == []


def test_spike_metrics_can_support_and_bridge_quiet_hour():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target_rows = [hourly_row("EKCH", t, movements=0, holding=3), hourly_row("EKCH", t + timedelta(hours=1), movements=3),
                   hourly_row("EKCH", t + timedelta(hours=2), movements=0)]
    targets = hourly_frame(target_rows)
    expected = [30, 4, 30]
    history_rows = [
        hourly_row("EKCH", row["hour"] - timedelta(days=7 * week), movements=expected[index])
        for index, row in enumerate(target_rows) for week in (1, 2)
    ]
    history = hourly_frame(history_rows)
    candidates = find_candidates(build_baseline_series(targets, history), DisruptionConfig(bridge_hours=1))
    assert len(candidates) == 1
    assert any(hit.metric == "holds_per_hour" for hit in candidates[0].supporting)
    assert candidates[0].n_hours == 3
    assert len(candidates[0].hours) == 3


def test_subthreshold_drop_is_continuation_only_and_does_not_seed():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", t, movements=0)])
    history = hourly_frame([
        hourly_row("EKCH", t - timedelta(days=7 * week), movements=12)
        for week in (1, 2)
    ])
    assert detect_disruptions(target, history) == []


def test_normal_middle_hour_separates_flagged_runs():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    targets = hourly_frame([
        hourly_row("EKCH", t, movements=0),
        hourly_row("EKCH", t + timedelta(hours=1), movements=40),
        hourly_row("EKCH", t + timedelta(hours=2), movements=0),
    ])
    history = hourly_frame([
        hourly_row("EKCH", hour - timedelta(days=7 * week), movements=42)
        for hour in targets["hour"].to_list() for week in (1, 2)
    ])
    candidates = detect_disruptions(targets, history, config=DisruptionConfig(bridge_hours=2))
    assert len(candidates) == 2


def test_normative_three_hour_spread_bridges_two_quiet_hours():
    t = datetime(2025, 9, 22, 19, tzinfo=UTC)
    targets = hourly_frame([
        hourly_row("EKCH", t, movements=0),
        hourly_row("EKCH", t + timedelta(hours=1), movements=0),
        hourly_row("EKCH", t + timedelta(hours=2), movements=0),
        hourly_row("EKCH", t + timedelta(hours=3), movements=0),
    ])
    expected = [30, 4, 4, 30]
    history = hourly_frame([
        hourly_row("EKCH", hour - timedelta(days=7 * week), movements=expected[index])
        for index, hour in enumerate(targets["hour"].to_list()) for week in (1, 2)
    ])
    candidates = detect_disruptions(targets, history, config=DisruptionConfig(bridge_hours=2))
    assert len(candidates) == 1
    assert candidates[0].start == t
    assert candidates[0].end == t + timedelta(hours=4)
    assert candidates[0].n_hours == 4
