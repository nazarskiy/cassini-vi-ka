from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from disruption_synth import hourly_frame, hourly_row
from seclayer.airfields import MONITORED
from seclayer.detectors.airport_disruption import (
    build_event,
    coverage_payload,
    other_monitored,
    run_backtest_event,
    run_window,
    select_track_states,
    suppress_continuations,
    link_related,
)
from seclayer.detectors import airport_disruption
from seclayer.detectors.disruption import DisruptionConfig, detect_disruptions
from seclayer.detectors.features import FeatureResult
from seclayer.detectors.schemas import empty_manoeuvres, empty_segments
from seclayer.evidence import EvidenceStore
from seclayer.ingest.history import GroundTruthEvent
from seclayer.models import Location, Subject, SubjectKind, new_event_id
from seclayer.store import EventStore


def _candidate():
    target_time = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", target_time, movements=0)])
    history = hourly_frame([
        hourly_row("EKCH", target_time - timedelta(days=7 * week), movements=30)
        for week in (1, 2)
    ])
    return detect_disruptions(target, history)[0]


def test_event_contains_airfield_baseline_and_detector_provenance():
    candidate = _candidate()

    event = build_event(candidate, run_id="backtest-test", detected_at=datetime(2025, 9, 23, tzinfo=UTC))

    assert event.type.value == "airport_disruption"
    assert event.subject.airfield == "EKCH"
    assert event.location.h3 == MONITORED["EKCH"].h3
    assert event.baseline.metric == "movements_per_hour"
    assert event.baseline.observed == 0
    assert event.baseline.expected == 30
    assert event.baseline.window_days == 14
    assert event.provenance.detector == "airport_disruption@0.1"
    assert event.provenance.run_id == "backtest-test"


def test_other_monitored_excludes_target_by_icao():
    assert {a.icao for a in other_monitored(MONITORED["EKCH"])} == set(MONITORED) - {"EKCH"}


def test_select_track_states_empty_when_no_relevant_manoeuvres():
    states = pl.DataFrame({"icao24": ["abc123"], "t": [datetime(2025, 9, 22, 19, tzinfo=UTC)]})
    manoeuvres = pl.DataFrame(schema={"airfield": pl.String, "kind": pl.String, "t_key": pl.Datetime("us", "UTC")})

    selected = select_track_states(states, manoeuvres, _candidate())

    assert selected.is_empty()


def test_dry_run_backtest_does_not_create_data_path(tmp_path: Path):
    event = GroundTruthEvent(
        event_id="test-event",
        airfield="EKCH",
        start=datetime(2025, 9, 22, 19, tzinfo=UTC),
        end=datetime(2025, 9, 22, 20, tzinfo=UTC),
        kind="drone",
        time_confidence="high",
        pad_before_h=0,
        pad_after_h=0,
    )
    data_dir = tmp_path / "data"

    report = run_backtest_event(event, data_dir=data_dir, dry_run=True)

    assert report.series.columns
    assert report.series_rows == 0
    assert not data_dir.exists()


def test_coverage_copies_exact_used_baseline_samples():
    target_time = datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", target_time, movements=0)])
    history = hourly_frame([
        hourly_row("EKCH", target_time - timedelta(days=7 * week), movements=30)
        for week in (1, 2)
    ]).with_columns(pl.Series("source", ["history", "adsb.fi"]))
    candidate = detect_disruptions(target, history)[0]

    payload = coverage_payload(candidate, target, airport_disruption.DisruptionConfig(), baseline_sources=[])

    used = payload["baseline_weeks_used"][0]
    assert used["samples"] == [
        {"t": "2025-09-15T19:00:00Z", "source": "history"},
        {"t": "2025-09-08T19:00:00Z", "source": "adsb.fi"},
    ]
    assert payload["baseline_sources"] == ["adsb.fi", "adsb.lol-history"]


def test_guard_keeps_escalation_and_related_links_nearby_airfields(tmp_path: Path):
    candidate = _candidate()
    initial = build_event(candidate, run_id="first", detected_at=candidate.start)
    store = EventStore(tmp_path / "events")
    store.append([initial])
    escalated = replace(candidate, score=round(candidate.score + 0.2, 3))

    kept, suppressed = suppress_continuations([escalated], store)

    assert suppressed == 0
    assert kept[0][1] == [initial.id]
    near = build_event(escalated, run_id="second", detected_at=candidate.start + timedelta(minutes=1))
    brussels = near.model_copy(update={
        "subject": Subject(kind=SubjectKind.airfield, airfield="EBBR"),
        "location": Location.from_point(MONITORED["EBBR"].lon, MONITORED["EBBR"].lat),
    })
    liege = near.model_copy(update={
        "id": new_event_id(candidate.start + timedelta(minutes=2)),
        "subject": Subject(kind=SubjectKind.airfield, airfield="EBLG"),
        "location": Location.from_point(MONITORED["EBLG"].lon, MONITORED["EBLG"].lat),
    })

    linked = link_related([brussels, liege])

    assert linked[1].id in linked[0].related
    assert linked[0].id in linked[1].related


def test_live_partial_fetches_chips_after_guard_before_single_append(tmp_path: Path, monkeypatch):
    now = datetime(2025, 9, 22, 20, 30, tzinfo=UTC)
    hourly = hourly_frame([
        hourly_row("EKCH", now.replace(hour=18, minute=0), movements=30, n_samples_ground=100),
        hourly_row("EKCH", now.replace(hour=19, minute=0), movements=30, n_samples_ground=100),
        hourly_row("EKCH", now.replace(hour=20, minute=0), movements=0, complete=False,
                   covered_frac=0.5, n_samples_ground=50),
    ])
    history = hourly_frame([
        hourly_row("EKCH", now.replace(hour=hour, minute=0) - timedelta(days=7 * week),
                   movements=30, n_samples_ground=100)
        for hour in (18, 19, 20)
        for week in (1, 2)
    ])
    data_dir = tmp_path / "data"
    from seclayer.detectors.baselines import HourlyFeatureStore

    HourlyFeatureStore.from_data_dir(data_dir).upsert(history, source="history")
    result = FeatureResult(empty_segments(), empty_manoeuvres(), hourly, {}, None)
    monkeypatch.setattr(airport_disruption, "compute_airfield_features", lambda *args, **kwargs: result)
    calls = []
    evidence = EvidenceStore(tmp_path / "evidence")
    store = EventStore(tmp_path / "events")
    original_append = store.append

    def append(events):
        calls.append("append")
        return original_append(events)

    monkeypatch.setattr(store, "append", append)
    original_query = store.query

    def query(filters, *args, **kwargs):
        calls.append("guard")
        return original_query(filters, *args, **kwargs)

    monkeypatch.setattr(store, "query", query)
    def fetch_chips(*args, **kwargs):
        calls.append("chips")
        return []

    monkeypatch.setattr(airport_disruption, "fetch_chips", fetch_chips)

    report = run_window(
        pl.DataFrame(), now, store=store, data_dir=data_dir, airfields=["EKCH"],
        data_intervals=[(now - timedelta(hours=3), now)], evidence=evidence,
        with_chips=True, config=DisruptionConfig(min_confidence=0.10),
    )

    assert len(report.events) == 1
    assert report.events[0].time.end == now
    assert "partial hour" in report.events[0].summary
    assert calls == ["guard", "chips", "append"]
