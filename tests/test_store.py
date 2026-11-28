import random
import threading
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from seclayer.airfields import MONITORED
from seclayer.filters import EventFilter
from seclayer.models import Evidence, EvidenceKind, EventType, Location, new_event_id
from seclayer.store import (
    EVENT_SCHEMA,
    MAX_LIMIT,
    EventPage,
    EventStore,
    InvalidCursorError,
    event_to_row,
    row_to_event,
)
from seclayer.testing import make_event

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def t(h, m=0, s=0):
    return datetime(2026, 11, 28, h, m, s, tzinfo=UTC)


def at_airfield(icao, when, **kw):
    a = MONITORED[icao]
    return make_event(id=new_event_id(when), lon=a.lon, lat=a.lat, airfield=icao, detected_at=when, **kw)


@pytest.fixture
def store(tmp_path):
    return EventStore(tmp_path / "events")


def ids(page):
    return [e.id for e in page.items]


def test_roundtrip_single(store):
    e = make_event()
    assert store.append([e]) == 1
    assert store.get(e.id) == e
    geom = {"type": "Polygon", "coordinates": [[[12.0, 55.0], [13.0, 55.0], [13.0, 56.0], [12.0, 55.0]]]}
    ev2 = Evidence(id="ev2", kind=EvidenceKind.coverage, uri="x/ev2", sha256=SHA, source="adsb.lol",
                   captured_at=t(14))
    e2 = make_event(type=EventType.watchlist_flight, airfield=None, icao24="4ca7b3", baseline=None,
                    location=Location.from_point(12.656, 55.6179, geometry=geom),
                    evidence=[make_event().evidence[0], ev2], related=[e.id])
    assert e2.baseline is None and e2.subject.kind == "aircraft"
    assert store.append([e2]) == 1
    assert store.get(e2.id) == e2


def test_row_roundtrip():
    rng = random.Random(1)
    for i in range(20):
        et = rng.choice([EventType.airport_disruption, EventType.watchlist_flight])
        kw = {}
        if et == EventType.watchlist_flight:
            kw = dict(airfield=None, icao24=f"{rng.randrange(16**6):06x}")
        e = make_event(type=et, lon=rng.uniform(-10, 30), lat=rng.uniform(40, 65),
                       score=rng.random(), confidence=rng.random(),
                       start=BASE + timedelta(seconds=rng.randrange(100000), microseconds=rng.randrange(10**6)),
                       **kw)
        row = event_to_row(e)
        assert list(row) == list(EVENT_SCHEMA)
        assert row_to_event(row) == e


def test_parquet_files_and_partitioning(store):
    e1 = make_event(id=new_event_id(BASE))
    e2 = make_event(id=new_event_id(BASE + timedelta(days=1)))
    store.append([e1, e2])
    dirs = sorted(p.name for p in store.events_dir.glob("dt=*"))
    assert dirs == ["dt=2026-11-28", "dt=2026-11-29"]
    for d in dirs:
        assert len(list((store.events_dir / d).glob("part-*.parquet"))) == 1
    assert not list(store.events_dir.rglob("*.tmp"))
    f = next(store.events_dir.glob("dt=*/part-*.parquet"))
    assert dict(pl.read_parquet(f).schema) == dict(pl.Schema(EVENT_SCHEMA))


def test_dedupe_same_batch(store):
    e = make_event()
    assert store.append([e, e]) == 1
    assert store.count() == 1


def test_all_duplicate_append_writes_no_file(store):
    e = make_event()
    assert store.append([e]) == 1
    assert store.append([e]) == 0
    assert len(list(store.events_dir.glob("dt=*/part-*.parquet"))) == 1


def test_dedupe_across_appends(store):
    e = make_event()
    e2 = make_event(start=t(15))
    store.append([e])
    assert store.append([e, e2]) == 1
    assert store.count() == 2
    changed = e.model_copy(update={"summary": "changed"})
    assert store.append([changed]) == 0
    assert store.get(e.id).summary == e.summary


def test_get_unknown_and_malformed(store):
    assert store.get("evt_" + 26 * "0") is None
    assert store.get("garbage") is None
    store.append([make_event()])
    assert store.get("evt_" + 26 * "0") is None
    assert store.get(make_event().id.lower()) is None


def test_empty_store(store):
    assert store.query() == EventPage([], None)
    assert store.count() == 0
    assert store.latest_detected_at() is None


def test_query_newest_first(store):
    evs = [make_event(id=new_event_id(BASE + timedelta(seconds=i))) for i in range(10)]
    store.append(evs[:5])
    store.append(evs[5:])
    got = ids(store.query(limit=100))
    assert got == sorted((e.id for e in evs), reverse=True)


def test_filter_type(store):
    a = make_event()
    b = make_event(type=EventType.watchlist_flight, airfield=None, icao24="4ca7b3")
    store.append([a, b])
    assert ids(store.query(EventFilter(type="watchlist_flight"))) == [b.id]
    assert store.count(EventFilter(type=["airport_disruption", "watchlist_flight"])) == 2


def test_filter_airfield(store):
    a = at_airfield("EKCH", BASE)
    b = at_airfield("EDDM", BASE + timedelta(seconds=1))
    c = make_event(type=EventType.watchlist_flight, airfield=None, icao24="4ca7b3")
    store.append([a, b, c])
    assert ids(store.query(EventFilter(airfield="ekch"))) == [a.id]
    assert store.count(EventFilter(airfield="EKCH,EDDM")) == 2


def test_filter_icao24(store):
    a = make_event(type=EventType.watchlist_flight, airfield=None, icao24="4ca7b3")
    b = make_event(type=EventType.watchlist_flight, airfield=None, icao24="aaaaaa")
    c = make_event()
    store.append([a, b, c])
    assert ids(store.query(EventFilter(icao24="4CA7B3"))) == [a.id]


def test_filter_bbox(store):
    a = at_airfield("EKCH", BASE)
    b = at_airfield("EDDM", BASE + timedelta(seconds=1))
    store.append([a, b])
    assert ids(store.query(EventFilter(bbox="12,55,13,56"))) == [a.id]
    assert store.count(EventFilter(bbox="0,0,1,1")) == 0
    ekch = MONITORED["EKCH"]
    edge = f"{ekch.lon},{ekch.lat},{ekch.lon},{ekch.lat}"
    assert ids(store.query(EventFilter(bbox=edge))) == [a.id]


def test_filter_since_until(store):
    e = make_event(start=t(13), end=t(15))
    store.append([e])
    assert store.count(EventFilter(since=t(14))) == 1
    assert store.count(EventFilter(until=t(13, 30))) == 1
    assert store.count(EventFilter(since=t(15, 0, 0))) == 1
    assert store.count(EventFilter(since=t(15, 0, 1))) == 0
    assert store.count(EventFilter(until=t(13, 0, 0))) == 1
    assert store.count(EventFilter(until=t(12, 59, 59))) == 0


def test_filter_min_score(store):
    a = make_event(score=0.9)
    b = make_event(score=0.5)
    store.append([a, b])
    assert ids(store.query(EventFilter(min_score=0.9))) == [a.id]


def test_filter_min_confidence(store):
    a = make_event(confidence=0.9)
    b = make_event(confidence=0.5)
    store.append([a, b])
    assert ids(store.query(EventFilter(min_confidence=0.9))) == [a.id]


def test_filter_h3_exact_res7(store):
    a = at_airfield("EKCH", BASE)
    b = at_airfield("EDDM", BASE + timedelta(seconds=1))
    store.append([a, b])
    assert ids(store.query(EventFilter(h3="871f05818ffffff"))) == [a.id]
    assert ids(store.query(EventFilter(h3="871F05818FFFFFF"))) == [a.id]


def test_filter_h3_parent_matching(store):
    a = at_airfield("EKCH", BASE)
    b = at_airfield("EDDM", BASE + timedelta(seconds=1))
    store.append([a, b])
    # res 7, 4, 2 and 1 parents of EKCH select only EKCH (res 1 also splits Munich off)
    for cell in ("871f05818ffffff", "841f059ffffffff", "821f07fffffffff", "811f3ffffffffff", "841F059FFFFFFFF"):
        assert ids(store.query(EventFilter(h3=cell))) == [a.id], cell
    # EKCH and EDDM share the same res-0 cell (801ffffffffffff): both match
    assert set(ids(store.query(EventFilter(h3="801ffffffffffff")))) == {a.id, b.id}
    # a res-4 cell elsewhere returns none
    assert store.count(EventFilter(h3=MONITORED["EBBR"].h3)) == 0
    assert store.count(EventFilter(h3="841fa45ffffffff")) == 0
    # OR across a res-7 cell of EKCH and a res-4 cell of Munich returns both
    both = EventFilter(h3=["871f05818ffffff", "841f8d1ffffffff"])
    assert set(ids(store.query(both))) == {a.id, b.id}


def test_filter_combined_and(store):
    a = at_airfield("EKCH", t(13), start=t(13), score=0.9)
    b = at_airfield("EKCH", t(14), start=t(14), score=0.5)
    c = at_airfield("EDDM", t(15), start=t(15), score=0.9)
    d = at_airfield("EKCH", t(16), start=t(16), score=0.9, type=EventType.watchlist_flight, baseline=None)
    store.append([a, b, c, d])
    f = EventFilter(type="airport_disruption", airfield="EKCH", min_score=0.8, since=t(12, 30), until=t(13, 30))
    assert ids(store.query(f)) == [a.id]


def test_store_matches_python_filter(tmp_path):
    store = EventStore(tmp_path)
    rng = random.Random(0)
    events = []
    for i in range(60):
        icao = rng.choice(list(MONITORED))
        a = MONITORED[icao]
        when = BASE + timedelta(days=rng.choice([0, 1, 2]), seconds=rng.randrange(80000), microseconds=i)
        et = rng.choice([EventType.airport_disruption, EventType.watchlist_flight])
        kw = {}
        if et == EventType.watchlist_flight:
            kw = dict(icao24=f"{rng.randrange(16**6):06x}", baseline=None)
        start = BASE + timedelta(seconds=rng.randrange(0, 200000))
        events.append(make_event(
            id=new_event_id(when), type=et, lon=a.lon + rng.uniform(-0.5, 0.5), lat=a.lat + rng.uniform(-0.5, 0.5),
            airfield=icao, start=start, end=start + timedelta(minutes=rng.randrange(0, 180)),
            detected_at=when, score=rng.random(), confidence=rng.random(), **kw))
    assert len({e.partition_date for e in events}) >= 2
    for chunk in (events[:20], events[20:40], events[40:]):
        store.append(chunk)
    ekch_cell = MONITORED["EKCH"].h3.upper()
    filters = [
        EventFilter(),
        EventFilter(type="watchlist_flight"),
        EventFilter(airfield="EKCH,EDDM"),
        EventFilter(icao24=[e.subject.icao24 for e in events if e.subject.icao24][:3]),
        EventFilter(h3=ekch_cell),
        EventFilter(h3=["841f059ffffffff", "801ffffffffffff"]),
        EventFilter(bbox="4,50,13,56"),
        EventFilter(since=BASE + timedelta(hours=10), until=BASE + timedelta(hours=30)),
        EventFilter(min_score=0.5, min_confidence=0.3),
        EventFilter(type="airport_disruption", airfield="EKCH,EBBR,EBLG", min_score=0.2),
        EventFilter(h3="871f05818ffffff", since=BASE, bbox="12,55,13,56"),
        EventFilter(airfield="LKPR", until=BASE + timedelta(days=1), min_confidence=0.1),
    ]
    for f in filters:
        want = sorted((e.id for e in events if f.matches(e)), reverse=True)
        assert [e.id for e in store.query(f, limit=500).items] == want, f
        assert store.count(f) == len(want), f
    assert any(store.count(f) not in (0, 60) for f in filters)


def test_pagination_walk(store):
    evs = [make_event(id=new_event_id(BASE + timedelta(seconds=i))) for i in range(25)]
    store.append(evs)
    full = sorted((e.id for e in evs), reverse=True)
    p1 = store.query(limit=10)
    p2 = store.query(limit=10, cursor=p1.next_cursor)
    p3 = store.query(limit=10, cursor=p2.next_cursor)
    assert (len(p1.items), len(p2.items), len(p3.items)) == (10, 10, 5)
    assert p1.next_cursor and p2.next_cursor and p3.next_cursor is None
    assert ids(p1) + ids(p2) + ids(p3) == full
    exact = store.query(limit=25)
    assert len(exact.items) == 25 and exact.next_cursor is None


def test_pagination_stable_under_insert(store):
    evs = [make_event(id=new_event_id(BASE + timedelta(seconds=i))) for i in range(25)]
    store.append(evs)
    full = sorted((e.id for e in evs), reverse=True)
    p1 = store.query(limit=10)
    new = [make_event(id=new_event_id(BASE + timedelta(hours=1, seconds=i))) for i in range(3)]
    store.append(new)
    p2 = store.query(limit=10, cursor=p1.next_cursor)
    assert ids(p2) == full[10:20]
    assert not {e.id for e in new} & set(ids(p2))


def test_pagination_with_filter(store):
    evs = [at_airfield("EKCH" if i % 2 else "EDDM", BASE + timedelta(seconds=i)) for i in range(20)]
    store.append(evs)
    f = EventFilter(airfield="EKCH")
    got, cur = [], None
    while True:
        p = store.query(f, limit=3, cursor=cur)
        got += ids(p)
        cur = p.next_cursor
        if cur is None:
            break
    assert got == sorted((e.id for e in evs if f.matches(e)), reverse=True)
    assert len(got) == 10


def test_invalid_cursor(store):
    store.append([make_event()])
    real = make_event().id
    for bad in ("nope", real.lower(), "evt_" + "8" + "0" * 25):
        with pytest.raises(InvalidCursorError):
            store.query(cursor=bad)
    for lim in (0, MAX_LIMIT + 1):
        with pytest.raises(ValueError):
            store.query(limit=lim)


def test_count_with_filter(store):
    store.append([at_airfield("EKCH", BASE), at_airfield("EDDM", BASE + timedelta(seconds=1))])
    assert store.count() == 2
    assert store.count(EventFilter(airfield="EKCH")) == 1


def test_latest_detected_at(store):
    a = make_event(detected_at=t(14))
    b = make_event(detected_at=t(16), id=new_event_id(t(16)))
    store.append([a, b])
    r = store.latest_detected_at()
    assert r == t(16)
    assert r.tzinfo == UTC


def test_tmp_files_ignored(store):
    e = make_event()
    store.append([e])
    part_dir = next(store.events_dir.glob("dt=*"))
    (part_dir / "part-x.parquet.tmp").write_bytes(b"garbage")
    assert ids(store.query()) == [e.id]
    assert store.count() == 1
    assert store.get(e.id) == e


def test_concurrent_appends(tmp_path):
    shared = [make_event(id=new_event_id(BASE + timedelta(seconds=i))) for i in range(10)]
    per_thread = [
        [make_event(id=new_event_id(BASE + timedelta(hours=1 + n, seconds=i))) for i in range(25)]
        for n in range(4)
    ]
    errors = []

    def work(n):
        try:
            EventStore(tmp_path).append(per_thread[n] + shared)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
    s = EventStore(tmp_path)
    assert s.count() == 110
    assert len(set(ids(s.query(limit=MAX_LIMIT)))) == 110


def test_two_stores_same_dir(tmp_path):
    a, b = EventStore(tmp_path), EventStore(tmp_path)
    e = make_event()
    assert a.append([e]) == 1
    assert b.append([e]) == 0
    assert a.count() == 1 and b.count() == 1
    assert b.get(e.id) == e


def test_count_by(store):
    from seclayer.testing import make_vessel_event
    evs = [at_airfield("EKCH", BASE + timedelta(minutes=i)) for i in range(2)]
    evs.append(at_airfield("EBBR", BASE + timedelta(minutes=5)))
    evs.append(make_event(id=new_event_id(BASE + timedelta(minutes=6)), type=EventType.watchlist_flight,
                          icao24="00ffee", airfield=None))
    evs += [make_vessel_event(id=new_event_id(BASE + timedelta(minutes=10 + i)), port="FIHEL") for i in range(3)]
    assert store.count_by("subject_airfield", None) == {}
    store.append(evs)
    assert store.count_by("subject_airfield", None) == {"EKCH": 2, "EBBR": 1}
    assert store.count_by("subject_port", None) == {"FIHEL": 3}
    late = EventFilter(since=BASE + timedelta(days=2))
    assert store.count_by("subject_port", late) == {}
    assert store.count_by("subject_airfield", EventFilter(airfield=["EKCH"])) == {"EKCH": 2}
    with pytest.raises(ValueError):
        store.count_by("type", None)
