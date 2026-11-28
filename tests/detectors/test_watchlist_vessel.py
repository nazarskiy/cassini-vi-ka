import hashlib
import json
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from vessel_helpers import D0, HAMINA, HELSINKI, IMO_A, IMO_B, NM, Port, make_states, make_static, make_watchlist, pos

from seclayer.evidence import EvidenceStore
from seclayer.filters import EventFilter
from seclayer.models import Event, EventType
from seclayer.store import MAX_LIMIT, EventStore
from seclayer.detectors.watchlist_vessel import (
    SYNTHETIC_RUN_PREFIX,
    RunReport,
    VesselDetectorConfig,
    detect_watchlist_vessels,
    find_visits,
    nav_text,
    run_detection,
    suppress_continuations,
    synthetic_vessel_replay_states,
    synthetic_vessel_static,
)
from seclayer.watchlist.vessels import synthetic_vessel_watchlist

MMSI = "273272850"
H = timedelta(hours=1)
M = timedelta(minutes=1)
WL = make_watchlist({"entity_id": "X", "name": "Gefest", "imo": IMO_A, "mmsi": MMSI, "flag": "RU"})
STATIC = make_static((MMSI, IMO_A, "GEFEST", "UBCD", 80, D0))
META = {"dataset_version": "20261128", "retrieved_at": "2026-11-28T06:00:00Z", "license": "CC-BY-NC-4.0"}


def run(rows, store, *, wl=WL, static=STATIC, ports=(HAMINA,), **kw):
    kw.setdefault("run_id", "t")
    kw.setdefault("detected_at", D0 + 100 * H)
    return run_detection(make_states(rows), static, wl, list(ports), store, **kw)


@pytest.fixture
def store(tmp_path):
    return EventStore(tmp_path / "events")


@pytest.fixture
def ev_store(tmp_path):
    return EvidenceStore(tmp_path / "evidence")


def test_in_zone_vs_out_of_zone():
    rows = [pos(HAMINA, 11.9, D0), pos(HAMINA, 12.1, D0 + M)]
    (v,) = find_visits(make_states(rows), STATIC, WL, [HAMINA])
    assert v.n == 1 and v.rows["t"].to_list() == [D0]
    assert find_visits(make_states([pos(HAMINA, 12.1, D0)]), STATIC, WL, [HAMINA]) == []
    assert find_visits(make_states([pos(HAMINA, 1, D0, mmsi="219000001")]), STATIC, WL, [HAMINA]) == []


def test_visit_split_at_six_hours():
    def n(last):
        rows = [pos(HAMINA, 1, D0), pos(HAMINA, 1, D0 + 10 * M), pos(HAMINA, 1, D0 + last)]
        return len(find_visits(make_states(rows), STATIC, WL, [HAMINA]))
    assert n(6 * H + 10 * M) == 2
    assert n(6 * H + 9 * M) == 1
    rows = [pos(HAMINA, 1, D0), pos(HAMINA, 30, D0 + H), pos(HAMINA, 1, D0 + 3 * H)]
    assert len(find_visits(make_states(rows), STATIC, WL, [HAMINA])) == 1


def test_two_ports_two_events(store):
    rows = [pos(HAMINA, 1, D0), pos(HELSINKI, 1, D0 + H)]
    rep = run(rows, store, ports=(HAMINA, HELSINKI))
    assert rep.inserted == 2
    assert sorted(e.subject.port for e in rep.events) == ["FIHEL", "FIHMN"]


def test_no_duplicate_on_rerun(store):
    base = [pos(HAMINA, 1, D0), pos(HAMINA, 1, D0 + 10 * M)]
    first = run(base, store)
    assert first.inserted == 1
    again = run(base, store)
    assert (again.inserted, again.suppressed_by_guard) == (0, 1)
    end = D0 + 10 * M
    assert run([pos(HAMINA, 1, end + 3 * H)], store).inserted == 0
    assert run([pos(HAMINA, 1, end + 23 * H)], store).inserted == 0
    assert run([pos(HAMINA, 1, end + 25 * H)], store).inserted == 1
    assert run(base, store, bypass_guard=True).inserted == 1


def test_long_stay_live_windows(store):
    allrows = [pos(HAMINA, 2, D0 + i * 10 * M) for i in range(0, 36 * 6 + 1)]
    for hour in range(1, 37):
        t = D0 + hour * H
        win = [r for r in allrows if t - 6 * H <= r[1] <= t]
        run(win, store, detected_at=t)
    events = store.query(EventFilter(type=[EventType.watchlist_vessel]), limit=MAX_LIMIT).items
    spans = sorted((e.time.start, e.time.end) for e in events)
    assert spans == [(D0, D0 + H), (D0 + 25 * H, D0 + 31 * H)]


def _stored(store, end, start=None):
    from seclayer.testing import make_vessel_event
    store.append([make_vessel_event(start=start or end, end=end, mmsi=MMSI, port="FIHMN")])


def test_guard_boundary(store):
    E = D0
    _stored(store, E)

    def visit_at(start, **cfg):
        (v,) = find_visits(make_states([pos(HAMINA, 1, start)]), STATIC, WL, [HAMINA])
        return suppress_continuations([v], store, VesselDetectorConfig(**cfg))

    assert visit_at(E + 24 * H)[1] == 0
    assert visit_at(E + 24 * H - M)[1] == 1
    short = {"continuation_horizon": H}
    assert visit_at(E + 6 * H, **short)[1] == 0
    assert visit_at(E + 6 * H - M, **short)[1] == 1
    # stored event that starts after the visit
    (v,) = find_visits(make_states([pos(HAMINA, 1, E - 10 * H)]), STATIC, WL, [HAMINA])
    assert suppress_continuations([v], store)[1] == 1


class CountingStore(EventStore):
    calls = 0

    def query(self, *a, **k):
        type(self).calls += 1
        return super().query(*a, **k)


def test_guard_single_query(tmp_path):
    s = CountingStore(tmp_path / "e")
    mm = [f"27327285{i}" for i in range(5)]
    wl = make_watchlist(*[{"entity_id": f"E{i}", "mmsi": m} for i, m in enumerate(mm)])
    rows = [pos(HAMINA if i % 2 else HELSINKI, 1, D0 + i * M, mmsi=m) for i, m in enumerate(mm)]
    visits = find_visits(make_states(rows), make_static(), wl, [HAMINA, HELSINKI])
    assert len(visits) == 5
    CountingStore.calls = 0
    suppress_continuations(visits, s)
    assert CountingStore.calls == 1
    CountingStore.calls = 0
    run_detection(make_states(rows), make_static(), wl, [HAMINA, HELSINKI], s, run_id="t")
    assert CountingStore.calls == 2
    CountingStore.calls = 0
    assert suppress_continuations([], s) == ([], 0)
    assert CountingStore.calls == 0


def test_config_validation():
    with pytest.raises(ValueError):
        VesselDetectorConfig(max_track_points=1)
    with pytest.raises(ValueError):
        VesselDetectorConfig(min_samples=0)
    with pytest.raises(ValueError):
        VesselDetectorConfig(visit_gap=timedelta(0))


def test_min_samples():
    cfg = VesselDetectorConfig(min_samples=3)
    two = make_states([pos(HAMINA, 1, D0), pos(HAMINA, 1, D0 + M)])
    three = make_states([pos(HAMINA, 1, D0 + i * M) for i in range(3)])
    assert find_visits(two, STATIC, WL, [HAMINA], cfg) == []
    assert len(find_visits(three, STATIC, WL, [HAMINA], cfg)) == 1


def test_overlapping_zones(store):
    other = Port("FIXXX", "Other", HAMINA.lat + 10 * NM, HAMINA.lon, 12.0)
    rep = run([pos(HAMINA, 5, D0)], store, ports=(HAMINA, other))
    assert sorted(e.subject.port for e in rep.events) == ["FIHMN", "FIXXX"]


def test_static_latest_row_and_invalid_imo():
    wl = make_watchlist({"entity_id": "A", "imo": IMO_A}, {"entity_id": "B", "imo": IMO_B})
    st = make_static((MMSI, IMO_A, "OLD", None, 80, D0), (MMSI, IMO_B, "NEW", None, 80, D0 + H))
    (e,) = detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), st, wl, [HAMINA], run_id="t")
    assert e.subject.imo == IMO_B and e.confidence == 0.75
    bad = make_static((MMSI, "9074720", "X", None, 80, D0))  # wrong check digit
    wl2 = make_watchlist({"entity_id": "A", "imo": IMO_A})
    assert detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), bad, wl2, [HAMINA], run_id="t") == []
    wl3 = make_watchlist({"entity_id": "A", "mmsi": MMSI})
    (e,) = detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), bad, wl3, [HAMINA], run_id="t")
    assert e.subject.imo is None


def test_naive_t_raises():
    df = make_states([pos(HAMINA, 1, D0)]).with_columns(pl.col("t").dt.replace_time_zone(None))
    with pytest.raises(ValueError):
        find_visits(df, STATIC, WL, [HAMINA])


def test_guard_runs_before_evidence(store, ev_store, tmp_path):
    rows = [pos(HAMINA, 1, D0)]
    run(rows, store, evidence=ev_store)
    before = sorted(p for p in (tmp_path / "evidence").rglob("*") if p.is_file())
    assert before
    rep = run(rows, store, evidence=ev_store)
    assert rep.suppressed_by_guard == 1
    assert sorted(p for p in (tmp_path / "evidence").rglob("*") if p.is_file()) == before


def test_imo_only_match_via_static(store, ev_store, tmp_path):
    wl = make_watchlist({"entity_id": "I", "imo": IMO_A})
    rep = run([pos(HAMINA, 1, D0)], store, wl=wl, evidence=ev_store)
    (e,) = rep.events
    assert e.confidence == 0.75
    ev2 = json.loads(ev_store.open(e.evidence[1])[0])
    assert ev2["matches"][0]["match_kind"] == "imo"
    assert run([pos(HAMINA, 1, D0)], EventStore(tmp_path / "e2"), wl=wl, static=make_static()).events == []


def test_mmsi_only_match_confidence(store, ev_store, tmp_path):
    wl = make_watchlist({"entity_id": "M", "mmsi": MMSI})
    (e,) = run([pos(HAMINA, 1, D0)], store, wl=wl, static=make_static()).events
    assert e.confidence == 0.6
    wl2 = make_watchlist({"entity_id": "M", "mmsi": MMSI, "imo": IMO_B})
    (e2,) = run([pos(HAMINA, 1, D0)], EventStore(tmp_path / "e2"), wl=wl2, evidence=ev_store).events
    ev2 = json.loads(ev_store.open(e2.evidence[1])[0])
    assert ev2["matches"][0]["imo_conflict"] is True and ev2["matches"][0]["match_kind"] == "mmsi"
    assert e2.confidence == 0.6


def test_mmsi_and_imo_confidence():
    (e,) = detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), STATIC, WL, [HAMINA], run_id="t")
    assert e.confidence == 0.9


def test_score_by_risk_class():
    for risk, score in (("sanction", 0.9), ("shadow_fleet", 0.75)):
        wl = make_watchlist({"entity_id": "X", "mmsi": MMSI, "imo": IMO_A, "risk_class": risk})
        (e,) = detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), STATIC, wl, [HAMINA], run_id="t")
        assert e.score == score


def test_multi_entity_score_max(ev_store):
    wl = make_watchlist(
        {"entity_id": "S", "mmsi": MMSI, "risk_class": "shadow_fleet", "flag": "RU"},
        {"entity_id": "T", "mmsi": MMSI, "imo": IMO_A, "risk_class": "sanction", "flag": "PA"},
    )
    evs = detect_watchlist_vessels(make_states([pos(HAMINA, 1, D0)]), STATIC, wl, [HAMINA],
                                   run_id="t", evidence=ev_store)
    assert len(evs) == 1
    e = evs[0]
    assert e.score == 0.9 and e.confidence == 0.9
    ev2 = json.loads(ev_store.open(e.evidence[1])[0])
    assert {m["entity_id"] for m in ev2["matches"]} == {"S", "T"}


def test_event_fields_and_summary():
    rows = [pos(HAMINA, 3.0, D0 + 9 * H, nav=0), pos(HAMINA, 3.0, D0 + 9 * H + 10 * M, nav=0),
            pos(HAMINA, 3.0, D0 + 9 * H + 20 * M, nav=1), pos(HAMINA, 25, D0 + 4 * H)]
    st = make_static((MMSI, IMO_A, "GEFEST", "UBCD", 80, D0))
    det = D0 + 10 * H
    (e,) = detect_watchlist_vessels(make_states(rows), st, WL, [HAMINA], run_id="r1", detected_at=det,
                                    watchlist_meta=META)
    assert e.domain == "maritime" and e.type == EventType.watchlist_vessel and e.baseline is None
    assert e.subject.model_dump(exclude_none=True) == {
        "kind": "vessel", "mmsi": MMSI, "imo": IMO_A, "name": "GEFEST", "flag": "RU", "callsign": "UBCD",
        "port": "FIHMN"}
    assert (e.score, e.confidence) == (0.75, 0.9)
    assert e.summary == "Shadow-fleet tanker GEFEST (RU) inside Hamina port zone (FIHMN), 3.0 nm from port, at anchor"
    assert e.time.start == D0 + 9 * H and e.time.end == D0 + 9 * H + 20 * M and e.time.detected_at == det
    assert e.location.point[1] == pytest.approx(HAMINA.lat + 3 * NM, abs=1e-6)
    assert Event.model_validate_json(e.model_dump_json()) == e
    assert e.provenance.detector == "watchlist_vessel@0.1"
    assert {(s.name, s.license) for s in e.provenance.sources} == {
        ("digitraffic", "CC BY 4.0"), ("opensanctions-maritime", "CC-BY-NC-4.0")}
    wl = make_watchlist({"entity_id": "X", "mmsi": MMSI, "imo": IMO_A, "flag": None})
    (e2,) = detect_watchlist_vessels(make_states(rows[:2] + [pos(HAMINA, 3.0, D0 + 9 * H + 20 * M, nav=15)]),
                                     st, wl, [HAMINA], run_id="r")
    assert e2.summary == "Shadow-fleet tanker GEFEST inside Hamina port zone (FIHMN), 3.0 nm from port"


def test_nav_text():
    assert (nav_text(0), nav_text(1), nav_text(5)) == ("underway", "at anchor", "moored")
    assert nav_text(None) is None and nav_text(15) is None


def test_evidence_sha256_and_content(ev_store):
    rows = [pos(HAMINA, 3, D0 + i * M, nav=0) for i in range(4)]

    def go():
        return detect_watchlist_vessels(make_states(rows), STATIC, WL, [HAMINA], run_id="t",
                                        detected_at=D0 + 5 * H, evidence=ev_store, watchlist_meta=META)[0]
    e = go()
    assert [x.id for x in e.evidence] == ["ev1", "ev2"]
    for x in e.evidence:
        assert ev_store.verify(x)
        assert x.sha256 == hashlib.sha256(ev_store.open(x)[0]).hexdigest()
    geo = json.loads(ev_store.open(e.evidence[0])[0])
    f = geo["features"][0]
    assert f["geometry"]["type"] == "LineString" and len(f["geometry"]["coordinates"]) == 4
    assert f["properties"]["mmsi"] == MMSI and f["properties"]["times"] == sorted(f["properties"]["times"])
    ev2 = json.loads(ev_store.open(e.evidence[1])[0])
    m = ev2["matches"][0]
    assert m["entity_id"] == "X" and m["risk_tags"] == ["mare.shadow"] and m["datasets"] == ["ds1"]
    assert m["source_url"] and m["match_kind"] == "mmsi+imo"
    assert ev2["watchlist"]["dataset_version"] == "20261128"
    e_again = detect_watchlist_vessels(make_states(rows), STATIC, WL, [HAMINA], run_id="t",
                                       detected_at=D0 + 6 * H, evidence=ev_store, watchlist_meta=META)[0]
    assert [x.sha256 for x in e_again.evidence] == [x.sha256 for x in e.evidence]


def test_track_downsampled_keeps_first_last(ev_store):
    rows = [(MMSI, D0 + i * timedelta(seconds=10), HAMINA.lat + (1 + i / 1000) * NM, HAMINA.lon, 0,
             "digitraffic", 1.0) for i in range(1200)]
    (e,) = detect_watchlist_vessels(make_states(rows), STATIC, WL, [HAMINA], run_id="t", evidence=ev_store)
    geo = json.loads(ev_store.open(e.evidence[0])[0])
    c = geo["features"][0]["geometry"]["coordinates"]
    assert len(c) == 500 and geo["seclayer"]["downsampled"] is True
    assert c[0][1] == round(rows[0][2], 5) and c[-1][1] == round(rows[-1][2], 5)


def test_synthetic_replay_one_labelled_event(store, ev_store):
    now = D0 + 30 * H
    st, wl = synthetic_vessel_replay_states(now, HAMINA), synthetic_vessel_watchlist(now)
    sv = synthetic_vessel_static(now)

    def go(**kw):
        return run_detection(st, sv, wl, [HAMINA], store, run_id=f"{SYNTHETIC_RUN_PREFIX}x", evidence=ev_store,
                             detected_at=now, **kw)
    rep = go()
    (e,) = rep.events
    assert e.summary.startswith("SYNTHETIC: ") and e.provenance.run_id.startswith("synthetic-")
    assert [s.name for s in e.provenance.sources] == ["synthetic-replay"]
    assert json.loads(ev_store.open(e.evidence[1])[0])["synthetic"] is True
    assert st.height == 12
    assert go().inserted == 0
    assert go(bypass_guard=True).inserted == 1


def test_missing_columns_and_empty(store):
    with pytest.raises(ValueError, match="lat"):
        find_visits(make_states([pos(HAMINA, 1, D0)]).drop("lat"), STATIC, WL, [HAMINA])
    empty = make_states([])
    assert find_visits(empty, STATIC, WL, [HAMINA]) == []
    z = run_detection(empty, STATIC, WL, [HAMINA], store, run_id="t")
    assert (z.candidates, z.suppressed_by_guard, z.inserted, z.events) == (0, 0, 0, [])
    assert isinstance(z, RunReport)
    s = make_states([pos(HAMINA, 1, D0)])
    assert find_visits(s, STATIC, WL.clear(), [HAMINA]) == []
    assert find_visits(s, STATIC, WL, []) == []
    minimal = s.select("mmsi", "t", "lat", "lon")
    assert len(find_visits(minimal, STATIC, WL, [HAMINA])) == 1


def test_related_filled_from_store(store):
    first = run([pos(HAMINA, 1, D0)], store).events[0]
    (e2,) = run([pos(HAMINA, 1, D0 + 40 * H)], store).events
    assert e2.related == [first.id]
