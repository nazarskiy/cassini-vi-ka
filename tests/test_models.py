from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from seclayer.models import (
    Baseline,
    Event,
    EventType,
    EVENT_ID_RE,
    Location,
    Subject,
    SubjectKind,
    is_valid_event_id,
    new_event_id,
)
from seclayer.testing import make_event

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
BAD_IDS = [
    "abc",
    "evt_123",
    "01M8H7JTE0XESK79KPSFVY8Q4V",
    "evt_01m8h7jte0xesk79kpsfvy8q4v",
    "evt_" + "8" + "0" * 25,
]


def dump(e):
    return e.model_dump(mode="json")


def rebuild(e, **changes):
    d = dump(e)
    d.update(changes)
    return Event.model_validate(d)


def test_event_json_matches_schema():
    d = dump(make_event())
    assert set(d) == {"id", "type", "domain", "time", "location", "subject", "score", "confidence",
                      "baseline", "summary", "evidence", "provenance", "related"}
    assert d["location"]["point"] == [12.656, 55.6179]
    assert d["time"]["start"].endswith("Z") and d["time"]["detected_at"].endswith("Z")
    assert d["evidence"][0]["captured_at"].endswith("Z")
    assert d["provenance"]["sources"][0]["retrieved_at"].endswith("Z")
    assert "+00:00" not in str(d)
    assert d["type"] == "airport_disruption"


def test_event_json_roundtrip():
    e = make_event()
    assert Event.model_validate_json(e.model_dump_json()) == e


def test_new_event_id_format_and_order():
    base = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    whens = [base + timedelta(seconds=i) for i in range(5)]
    ids = [new_event_id(w) for w in whens]
    assert all(EVENT_ID_RE.match(i) for i in ids)
    assert ids == sorted(ids)
    for i, w in zip(ids, whens):
        e = make_event(id=i)
        assert abs((e.ulid_time - w).total_seconds()) < 0.001
        assert e.partition_date == w.date()


def test_bad_ids_rejected():
    e = make_event()
    for bad in BAD_IDS:
        assert not is_valid_event_id(bad)
        with pytest.raises(ValidationError):
            rebuild(e, id=bad)
        with pytest.raises(ValidationError):
            rebuild(e, related=[bad])


def test_new_event_id_naive_rejected():
    with pytest.raises(ValueError):
        new_event_id(datetime(2026, 11, 28, 12, 0))


@pytest.mark.parametrize("field", ["score", "confidence"])
def test_invalid_score_rejected(field):
    for bad in (1.01, -0.1, float("nan")):
        with pytest.raises(ValidationError):
            make_event(**{field: bad})
    make_event(**{field: 0.0})
    make_event(**{field: 1.0})


def test_naive_datetime_rejected():
    with pytest.raises(ValidationError):
        make_event(id=new_event_id(BASE), start=datetime(2026, 11, 28, 14, 0))


def test_offset_datetime_converted_to_utc():
    e = rebuild(make_event(), time={"start": "2026-11-28T16:00:00+02:00", "end": "2026-11-28T16:00:00+02:00",
                                    "detected_at": "2026-11-28T16:05:00+02:00"})
    assert e.time.start.tzinfo == UTC
    assert e.time.start == datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    e2 = make_event(start=datetime(2026, 11, 28, 16, 0, tzinfo=timezone(timedelta(hours=2))))
    assert e2.time.start.tzinfo == UTC and e2.time.start.hour == 14


def test_h3_must_be_res7():
    with pytest.raises(ValidationError):
        Location(h3="861f0581fffffff", point=(12.656, 55.6179))
    with pytest.raises(ValidationError):
        Location(h3="zzz", point=(12.656, 55.6179))
    assert Location(h3="871F05818FFFFFF", point=(12.656, 55.6179)).h3 == "871f05818ffffff"
    assert Location.from_point(12.656, 55.6179).h3 == "871f05818ffffff"


def test_point_range_and_order():
    h = "871f05818ffffff"
    for bad in ((200, 10), (10, 95)):
        with pytest.raises(ValidationError):
            Location(h3=h, point=bad)
    loc = Location.from_point(12.656, 55.6179)
    assert loc.point == (12.656, 55.6179)


def test_time_end_before_start_rejected():
    s = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        make_event(start=s, end=s - timedelta(seconds=1))


def test_enums_reject_unknown_values():
    e = make_event()
    d = dump(e)
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "type": "nonsense"})
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "subject": {**d["subject"], "kind": "boat"}})
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "evidence": [{**d["evidence"][0], "kind": "video"}]})


def test_extra_field_rejected():
    d = dump(make_event())
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "bogus": 1})
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "location": {**d["location"], "bogus": 1}})


def test_subject_normalisation():
    s = Subject(kind=SubjectKind.aircraft, icao24="4CA7B3", airfield="ekch", callsign=" ryr12ab ",
                registration="", operator="  ", type_code=" a320 ")
    assert s.icao24 == "4ca7b3"
    assert s.airfield == "EKCH"
    assert s.callsign == "RYR12AB"
    assert s.registration is None
    assert s.operator is None
    assert s.type_code == "A320"
    with pytest.raises(ValidationError):
        Subject(kind=SubjectKind.aircraft, icao24="xyz")
    with pytest.raises(ValidationError):
        Subject(kind=SubjectKind.aircraft, icao24="~a1b2c3")


def test_baseline_rules():
    make_event(type=EventType.watchlist_flight, icao24="4ca7b3", airfield=None)
    with pytest.raises(ValidationError):
        make_event(type=EventType.airport_disruption, baseline=None)
    make_event(type=EventType.gnss_interference, baseline=None)
    Baseline(metric="m", observed=1, expected=0, ratio=None, window_days=1)
    with pytest.raises(ValidationError):
        Baseline(metric="m", observed=1, expected=0, ratio=3.0, window_days=1)
    with pytest.raises(ValidationError):
        Baseline(metric="m", observed=1, expected=1.2, ratio=None, window_days=1)
    with pytest.raises(ValidationError):
        Baseline(metric="m", observed=-1, expected=1.2, ratio=1.0, window_days=1)


def test_duplicate_evidence_ids_rejected():
    d = dump(make_event())
    with pytest.raises(ValidationError):
        Event.model_validate({**d, "evidence": [d["evidence"][0], d["evidence"][0]]})


def test_related_self_reference_rejected():
    e = make_event()
    with pytest.raises(ValidationError):
        rebuild(e, related=[e.id])


def test_event_is_frozen():
    e = make_event()
    with pytest.raises(ValidationError):
        e.score = 0.1
