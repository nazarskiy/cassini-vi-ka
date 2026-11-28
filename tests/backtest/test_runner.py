from datetime import UTC, datetime, timedelta

import polars as pl

from seclayer.backtest.runner import (
    _assign,
    _assign_evaluable,
    _baseline_sample_hours,
    _full_control_hours,
    _truth_hours,
)
from seclayer.ingest.history import GroundTruthEvent


def _time(hour: int, minute: int = 0) -> datetime:
    return datetime(2025, 9, 22, hour, minute, tzinfo=UTC)


def _truth(event_id: str, airfield: str, start: datetime, end: datetime) -> GroundTruthEvent:
    return GroundTruthEvent(event_id, airfield, start, end, None, None, None, None)


def test_truth_hours_are_distinct_and_ignore_padding() -> None:
    assert _truth_hours(_time(18, 30), _time(20, 30)) == [_time(18), _time(19), _time(20)]


def test_assignment_is_maximum_cardinality_and_airfield_local() -> None:
    truths = [
        _truth("a", "EBBR", _time(19), _time(21)),
        _truth("b", "EBBR", _time(20), _time(22)),
        _truth("c", "EBLG", _time(19), _time(21)),
    ]
    candidates = {
        "one": {"airfield": "EBBR", "start": _time(19), "end": _time(21)},
        "two": {"airfield": "EBBR", "start": _time(21), "end": _time(22)},
        "three": {"airfield": "EBLG", "start": _time(19), "end": _time(21)},
    }
    matched = _assign(truths, candidates, timedelta(0))
    assert matched == {"a": "one", "b": "two", "c": "three"}


def test_assign_tie_break_is_deterministic() -> None:
    truths = [_truth("a", "EKCH", _time(19), _time(21))]
    candidates = {
        "z": {"airfield": "EKCH", "start": _time(19), "end": _time(20)},
        "a": {"airfield": "EKCH", "start": _time(19), "end": _time(20)},
    }
    assert _assign(truths, candidates, timedelta(0)) == {"a": "a"}


def test_excluded_truth_cannot_steal_candidate_from_evaluable_event() -> None:
    excluded = _truth("a-excluded", "EKCH", _time(19), _time(21))
    evaluated = _truth("b-evaluated", "EKCH", _time(19), _time(21))
    candidates = {"candidate": {"airfield": "EKCH", "start": _time(19), "end": _time(20)}}
    result = _assign_evaluable([excluded, evaluated], candidates,
                               {"a-excluded": "insufficient_coverage", "b-evaluated": "evaluated"},
                               timedelta(0))
    assert result == {"b-evaluated": "candidate"}


def test_training_exclusions_use_exact_t05_baseline_samples() -> None:
    sampled = datetime(2025, 9, 8, 19, tzinfo=UTC)
    series = pl.DataFrame({"baseline_samples": [[{"t": sampled, "source": "history"}]]},
                          schema={"baseline_samples": pl.List(pl.Struct({"t": pl.Datetime("us", "UTC"),
                                                                             "source": pl.String}))})
    assert _baseline_sample_hours(series) == {sampled}


def test_control_hours_stay_inside_explicit_half_open_window() -> None:
    assert _full_control_hours(_time(12, 30), _time(14, 30)) == [_time(13)]


def test_assignment_partitions_unrelated_cases() -> None:
    truths = [_truth(f"event-{index:02d}", "EKCH", _time(1) + timedelta(hours=index - 1),
                     _time(1) + timedelta(hours=index)) for index in range(1, 30)]
    candidates = {f"candidate-{index:02d}": {"airfield": "EKCH",
                 "start": _time(1) + timedelta(hours=index - 1),
                 "end": _time(1) + timedelta(hours=index)} for index in range(1, 30)}
    matches = _assign(truths, candidates, timedelta(0))
    assert len(matches) == 29
    assert matches["event-01"] == "candidate-01"
