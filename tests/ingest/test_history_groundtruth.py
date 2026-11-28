from datetime import UTC, datetime
from pathlib import Path

import pytest

from seclayer.ingest.history import PRESET_CORE, GroundTruthError, load_ground_truth, select_events

SEED = Path(__file__).parent.parent / "fixtures" / "history" / "ground_truth_seed.csv"
HEADER = "event_id,airfield,start_utc,end_utc,kind,time_confidence,pad_before_h,pad_after_h,extra\n"


def write(tmp_path, body, header=HEADER):
    p = tmp_path / "gt.csv"
    p.write_text(header + body, encoding="utf-8")
    return p


def test_load_valid_seed(tmp_path):
    events = load_ground_truth(SEED)
    assert len(events) == 9
    assert events[0].event_id == "ekch-2025-09-22"
    ev = events[0]
    assert ev.start == datetime(2025, 9, 22, 18, 30, tzinfo=UTC)
    assert ev.airfield == "EKCH" and ev.kind == "drone" and ev.time_confidence == "medium"
    assert ev.pad_before_h is None and ev.pad_after_h is None

    p = write(
        tmp_path,
        "\n# a comment\n"
        "my-event,ekch,2025-09-22T20:30:00+02:00,2025-09-22T23:30:00+02:00,,,1.5,,ignored\n"
        "\n",
    )
    (e,) = load_ground_truth(p)
    assert e.start == datetime(2025, 9, 22, 18, 30, tzinfo=UTC)
    assert e.airfield == "EKCH" and e.kind is None and e.pad_before_h == 1.5 and e.pad_after_h is None


@pytest.mark.parametrize(
    ("body", "header", "line"),
    [
        ("e-naive,EKCH,2025-09-22T18:30:00,2025-09-22T19:30:00Z,,,,,\n", HEADER, 2),
        ("e-order,EKCH,2025-09-22T19:30:00Z,2025-09-22T19:30:00Z,,,,,\n", HEADER, 2),
        ("e-unknown,EGLL,2025-09-22T18:30:00Z,2025-09-22T19:30:00Z,,,,,\n", HEADER, 2),
        (
            "e-dup,EKCH,2025-09-22T18:30:00Z,2025-09-22T19:30:00Z,,,,,\n"
            "e-dup,EKCH,2025-09-23T18:30:00Z,2025-09-23T19:30:00Z,,,,,\n",
            HEADER,
            3,
        ),
        ("e-col,EKCH,2025-09-22T18:30:00Z\n", "event_id,airfield,start_utc\n", 1),
        ("e-pad,EKCH,2025-09-22T18:30:00Z,2025-09-22T19:30:00Z,,,-1,,\n", HEADER, 2),
    ],
    ids=["naive", "end-before-start", "unknown-airfield", "duplicate", "missing-column", "negative-pad"],
)
def test_invalid_rows_rejected(tmp_path, body, header, line):
    with pytest.raises(GroundTruthError, match=f":{line}:"):
        load_ground_truth(write(tmp_path, body, header))


def test_select_events_presets(tmp_path):
    events = load_ground_truth(SEED)
    assert [e.event_id for e in select_events(events, "core")] == list(PRESET_CORE)
    assert len(select_events(events, "all")) == 9
    picked = select_events(events, "eddm-2025-10-03,ekch-2025-09-22")
    assert [e.event_id for e in picked] == ["eddm-2025-10-03", "ekch-2025-09-22"]
    with pytest.raises(GroundTruthError):
        select_events(events, "nonsense")
    without_core = [e for e in events if e.event_id != "eddm-2025-10-02"]
    with pytest.raises(GroundTruthError):
        select_events(without_core, "core")
