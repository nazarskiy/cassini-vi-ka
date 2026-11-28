"""Schema v1 core: maritime domain, vessel subject fields, extended EventFilter, store compat."""

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from pydantic import ValidationError

from seclayer.filters import EventFilter
from seclayer.models import Baseline, Event, Subject, new_event_id
from seclayer.store import EVENT_SCHEMA, EventStore, event_to_row
from seclayer.testing import make_event, make_vessel_event

NEW5 = ("subject_mmsi", "subject_imo", "subject_name", "subject_flag", "subject_port")
BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def test_subject_vessel_fields_normalised():
    s = Subject(kind="vessel", mmsi=" 273272850 ", imo="IMO 9302139", name="  GEFEST ", flag="ru", port="fihmn")
    assert (s.mmsi, s.imo, s.name, s.flag, s.port) == ("273272850", "9302139", "GEFEST", "RU", "FIHMN")
    assert Subject(kind="vessel", imo="imo9302139").imo == "9302139"
    assert Subject(kind="vessel", imo=" 9302139").imo == "9302139"
    assert Subject(kind="vessel", name="  ").name is None


@pytest.mark.parametrize("field,value", [
    ("mmsi", "12345678"), ("mmsi", "1234567890"), ("mmsi", "27327285A"),
    ("imo", "930213"), ("imo", "IMO"), ("imo", "93021399"),
    ("flag", "RUS"), ("flag", "R1"),
    ("port", "FIHM"), ("port", "FIHMN1"), ("port", "FI-MN"),
])
def test_subject_bad_values(field, value):
    with pytest.raises(ValidationError):
        Subject(kind="vessel", **{field: value})


def test_air_event_unchanged():
    e = make_event()
    assert e.domain == "air"
    assert all(getattr(e.subject, k) is None for k in ("mmsi", "imo", "name", "flag", "port"))
    sub = e.model_dump(mode="json")["subject"]
    assert all(k in sub and sub[k] is None for k in ("mmsi", "imo", "name", "flag", "port"))


def test_vessel_event_valid_and_roundtrips_json():
    e = make_vessel_event()
    assert Event.model_validate_json(e.model_dump_json()) == e
    assert e.domain == "maritime"


@pytest.mark.parametrize("build,fragment", [
    (lambda: make_event(type="watchlist_vessel"), "requires domain maritime"),
    (lambda: make_vessel_event(type="watchlist_flight"), "requires domain air"),
    (lambda: make_vessel_event(type="airport_disruption", baseline=Baseline(metric="m", observed=1, expected=1, ratio=1, window_days=7)), "requires domain air"),
    (lambda: make_event(type="gnss_interference", domain="maritime"), "need subject.kind vessel or port"),
    (lambda: make_event(kind="vessel"), "requires domain maritime"),
    (lambda: make_vessel_event(domain="sea"), "domain"),
])
def test_cross_checks_fail(build, fragment):
    with pytest.raises(ValidationError, match=fragment):
        build()


def test_cross_checks_valid():
    e = make_vessel_event(kind="port", mmsi=None, imo=None, name=None, flag=None)
    assert e.subject.kind == "port"
    e2 = make_event(type="gnss_interference", domain="maritime", kind="vessel", airfield=None)
    assert e2.domain == "maritime"


def test_store_roundtrip_maritime(tmp_path):
    store = EventStore(tmp_path / "events")
    e = make_vessel_event()
    store.append([e])
    assert store.get(e.id) == e
    assert store.query().items == [e]
    assert list(event_to_row(e)) == list(EVENT_SCHEMA)
    f = next(store.events_dir.glob("dt=*/part-*.parquet"))
    schema = pl.read_parquet(f).schema
    assert dict(schema) == dict(pl.Schema(EVENT_SCHEMA)) and "subject_mmsi" in schema


def test_store_reads_v0_partition_file(tmp_path):
    air = [make_event(id=new_event_id(BASE + timedelta(minutes=i)), start=BASE + timedelta(minutes=i)) for i in range(2)]
    part = tmp_path / "events" / "dt=2026-11-28"
    part.mkdir(parents=True)
    rows = [{k: v for k, v in event_to_row(e).items() if k not in NEW5} for e in air]
    schema = {k: v for k, v in EVENT_SCHEMA.items() if k not in NEW5}
    pl.DataFrame(rows, schema=schema).write_parquet(part / "part-OLD.parquet")
    store = EventStore(tmp_path / "events")
    assert sorted(e.id for e in store.query().items) == sorted(e.id for e in air)
    assert all(e.subject.mmsi is None and e.subject.port is None for e in store.query().items)
    assert store.count() == 2
    assert store.get(air[0].id) == air[0]
    assert store.latest_detected_at() is not None
    assert store.query(EventFilter(port="FIHMN")).items == []
    assert len(store.query(EventFilter(domain="air")).items) == 2

    vessel = make_vessel_event(id=new_event_id(BASE + timedelta(minutes=10)), start=BASE + timedelta(minutes=10))
    assert store.append([vessel]) == 1
    assert len(list(part.glob("part-*.parquet"))) == 2
    got = store.query().items
    assert len(got) == 3 and got[0].id == vessel.id
    assert [e.id for e in store.query(EventFilter(mmsi="273272850")).items] == [vessel.id]
    assert store.append([air[0]]) == 0


def test_filter_new_fields_normalised():
    assert EventFilter(domain="MARITIME").domain == ["maritime"]
    assert EventFilter(port="fihmn,FIHEL").port == ["FIHMN", "FIHEL"]
    assert EventFilter(imo="IMO9302139,9302139").imo == ["9302139", "9302139"]
    assert EventFilter(mmsi=["273272850"]).mmsi == ["273272850"]
    for bad in ({"domain": "sea"}, {"port": "FIH"}, {"mmsi": "123"}, {"imo": "12345"}, {"imo": "IMO"}):
        with pytest.raises(ValidationError):
            EventFilter(**bad)


def test_matches_new_fields():
    v, a = make_vessel_event(), make_event()
    cases = [
        (dict(domain="maritime"), dict(domain="air")),
        (dict(port="FIHMN"), dict(port="FIHEL")),
        (dict(mmsi="273272850"), dict(mmsi="273000000")),
        (dict(imo="9302139"), dict(imo="9999999")),
    ]
    for ok, bad in cases:
        assert EventFilter(**ok).matches(v), ok
        assert not EventFilter(**bad).matches(v), bad
    assert EventFilter(domain="air").matches(a)
    for kw in (dict(port="FIHMN"), dict(mmsi="273272850"), dict(imo="9302139")):
        assert not EventFilter(**kw).matches(a)


def _mixed():
    evs = []
    for i in range(3):
        s = BASE + timedelta(minutes=10 * i)
        evs.append(make_event(start=s, id=new_event_id(s), airfield="EKCH"))
    specs = [("273272850", "9302139", "FIHMN"), ("273999111", "9074729", "FIHEL"), ("273000222", None, None)]
    for i, (m, imo, p) in enumerate(specs):
        s = BASE + timedelta(minutes=5 + 10 * i)
        evs.append(make_vessel_event(start=s, id=new_event_id(s), mmsi=m, imo=imo, port=p,
                                     score=0.4 + 0.2 * i))
    return evs


@pytest.mark.parametrize("kw", [
    dict(domain="maritime"), dict(domain="air"), dict(port="FIHMN"), dict(port="FIHMN,FIHEL"),
    dict(mmsi="273999111"), dict(imo="IMO9074729"),
    dict(domain="maritime", port="FIHEL"), dict(port="FIHMN", type="watchlist_vessel"),
])
def test_store_filter_parity_new_fields(tmp_path, kw):
    store = EventStore(tmp_path / "events")
    events = _mixed()
    store.append(events)
    flt = EventFilter(**kw)
    expected = sorted((e.id for e in events if flt.matches(e)), reverse=True)
    assert expected
    assert [e.id for e in store.query(flt, limit=100).items] == expected
    assert store.count(flt) == len(expected)


def test_make_event_default_unchanged():
    e = make_event()
    assert e.subject.kind == "airfield" and e.subject.airfield == "EKCH" and e.domain == "air"
