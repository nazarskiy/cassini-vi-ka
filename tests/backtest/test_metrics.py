from datetime import UTC, datetime

from seclayer.backtest.metrics import render_summary, score_results
from seclayer.backtest.runner import BacktestConfig, BacktestResult, ControlResult, EventResult


def _event(status: str, hit: bool | None, offset: float | None = None) -> EventResult:
    t = datetime(2025, 9, 22, tzinfo=UTC)
    return EventResult("ekch-1", "EKCH", "drone", "medium", t, t, 3, 2, {}, (), (), None,
                       hit, offset, status)


def test_score_results_excludes_inaccessible_and_uses_adequate_control_days() -> None:
    control = ControlResult("EKCH", datetime(2025, 9, 1, tzinfo=UTC), datetime(2025, 9, 2, tzinfo=UTC),
        24, 20, {}, (), (), ("candidate-a",), 0, 0, 0, 4, "evaluated")
    summary = score_results([_event("evaluated", True, -30), _event("no_data", None)], [control])
    assert summary["evaluated_events"] == 1
    assert summary["hits"] == 1
    assert summary["excluded_events"] == 1
    assert summary["hit_rate"] == 1.0
    assert summary["median_signed_onset_offset_minutes"] == -30
    assert summary["observed_false_alarms_per_day"] == 1.0


def test_false_alarm_numerator_excludes_inadequately_covered_days() -> None:
    t = datetime(2025, 9, 1, tzinfo=UTC)
    adequate = ControlResult("EKCH", t, t, 24, 20, {}, (), (), (), 0, 0, 0, 4, "evaluated")
    inadequate = ControlResult("EKCH", t, t, 4, 2, {}, (), (), ("eligible-candidate",), 0, 0, 0, 2,
                               "insufficient_coverage")
    summary = score_results([], [adequate, inadequate])
    assert summary["false_alarm_candidates"] == 0
    assert summary["adequately_covered_control_days"] == 1
    assert summary["observed_false_alarms_per_day"] == 0.0


def test_summary_labels_onset_offset_and_unavailable_control() -> None:
    result = BacktestResult("run", BacktestConfig(), (_event("evaluated", False),), (),
                            score_results([_event("evaluated", False)], []), {},
                            __import__("pathlib").Path("e.csv"), __import__("pathlib").Path("c.csv"),
                            __import__("pathlib").Path("s.json"))
    text = render_summary(result)
    assert "not detection latency" in text
    assert "unavailable" in text
