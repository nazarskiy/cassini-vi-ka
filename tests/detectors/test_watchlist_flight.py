import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import h3
import polars as pl
import pytest

from seclayer.detectors.watchlist_flight import (
    DetectorConfig,
    build_event,
    detect_watchlist_flights,
    find_sightings,
    main,
    run_detection,
    synthetic_replay_states,
    synthetic_watchlist,
)
from seclayer.ingest.schema import conform
from seclayer.models import Event, Evidence, EvidenceKind, EventType, is_valid_event_id
from seclayer.regions import region_mask
from seclayer.store import EventStore
from seclayer.testing import make_event
from seclayer.watchlist import build_watchlist
from seclayer.watchlist.build import load_aircraft_db, parse_airplane_lines

FIX = Path(__file__).parent.parent / "fixtures" / "watchlist"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
T0 = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
VILNIUS = (25.2858, 54.6341)
MOSCOW = (37.62, 55.75)


@pytest.fixture(scope="module")
def wl():
    entities, _ = parse_airplane_lines((FIX / "opensanctions_airplanes_sample.jsonl").read_text().splitlines())
    return build_watchlist(entities, load_aircraft_db(FIX / "aircraft_db_sample.csv"), retrieved_at=NOW, min_entities=1)


def make_states(rows):
    out = [{"lon": VILNIUS[0], "lat": VILNIUS[1], "on_ground": False, "source": "adsb.lol", **r} for r in rows]
    return conform(pl.DataFrame(out))


def burst(icao24, n=5, start=T0, step=15, **kw):
    return [{"icao24": icao24, "t": start + timedelta(seconds=step * i), **kw} for i in range(n)]


def detect(states, wl, **kw):
    return detect_watchlist_flights(states, wl, run_id="test", detected_at=NOW, **kw)


class FakeWriter:
    def __init__(self):
        self.calls = []

    def put_track_geojson(self, states, *, source, captured_at, evidence_id="ev1", **kw):
        self.calls.append(("track", states, source))
        return Evidence(id=evidence_id, kind=EvidenceKind.track, uri="evidence:sha256/" + "a" * 64 + ".geojson",
                        sha256="a" * 64, source=source, captured_at=captured_at)

    def put_json(self, obj, *, kind, source, captured_at, evidence_id="ev1", ext="json"):
        self.calls.append(("json", obj, source))
        return Evidence(id=evidence_id, kind=kind, uri="evidence:sha256/" + "b" * 64 + ".json",
                        sha256="b" * 64, source=source, captured_at=captured_at)


def stored(store, icao24, start, end):
    store.append([make_event(type=EventType.watchlist_flight, icao24=icao24, airfield=None, start=start, end=end)])


def test_basis_hex_and_reg_and_reg_only(wl):
    (e,) = detect(make_states(burst("152b8e", registration="RA-76686")), wl)
    assert e.confidence == 0.90 and e.type == EventType.watchlist_flight and e.subject.kind == "aircraft"
    (e,) = detect(make_states(burst("0a0a0a", registration="YV3033")), wl)
    assert e.confidence == 0.75 and e.subject.icao24 == "0a0a0a"


def test_basis_hex_only_historical(wl):
    (e,) = detect(make_states(burst("152b8e")), wl)
    assert e.confidence == 0.80 and e.subject.registration == "RA-76686" and e.subject.type_code == "IL76"


def test_hex_reregistered_alias_and_conflict(wl):
    (e,) = detect(make_states(burst("15405b", registration="RA-82011")), wl)
    assert e.confidence == 0.60 and e.subject.registration == "RA-82011"
    for text in ("re-registered: listed as RF-82011, now RA-82011", "hex inferred via RA/RF alias", "Russian-registered"):
        assert text in e.summary
    (e,) = detect(make_states(burst("ffffff", registration="RA-76686")), wl)
    assert e.confidence == 0.40


def test_confidence_penalties_floor_cap(wl):
    (e,) = detect(make_states(burst("424b32")), wl)
    assert e.confidence == 0.70 and "hex taken from the sanctions record" in e.summary
    (e,) = detect(make_states(burst("152b8e", n=1)), wl)
    assert e.confidence == 0.65
    (e,) = detect(make_states(burst("ffffff", n=1, registration="RA-76686")), wl)
    assert e.confidence == 0.30
    (e,) = detect(make_states(burst("152b8e", registration="RA-76686")), wl, config=DetectorConfig(confidence_cap=0.85))
    assert e.confidence == 0.85


def test_outside_region_and_reenter(wl):
    assert detect(make_states(burst("152b8e", lon=MOSCOW[0], lat=MOSCOW[1])), wl) == []
    rows = (
        burst("152b8e", n=1)
        + burst("152b8e", n=1, start=T0 + timedelta(minutes=20), lon=MOSCOW[0], lat=MOSCOW[1])
        + burst("152b8e", n=1, start=T0 + timedelta(minutes=40))
    )
    w = FakeWriter()
    (e,) = detect(make_states(rows), wl, evidence=w)
    assert e.time.end == T0 + timedelta(minutes=40)
    assert w.calls[0][1].height == 2 and (w.calls[0][1]["lon"] < 30).all()
    assert find_sightings(make_states(rows), wl)[0].n == 2


def test_gap_boundary(wl):
    two_h = burst("152b8e", n=1) + burst("152b8e", n=1, start=T0 + timedelta(hours=2))
    assert len(find_sightings(make_states(two_h), wl)) == 1
    over = burst("152b8e", n=1) + burst("152b8e", n=1, start=T0 + timedelta(hours=2, seconds=1))
    assert len(find_sightings(make_states(over), wl)) == 2
    dup = burst("152b8e", n=3) + burst("152b8e", n=3, source="adsb.fi")
    assert find_sightings(make_states(dup), wl)[0].n == 3


def test_score_rules(wl):
    def one(hexv, n=20, **kw):
        return detect(make_states(burst(hexv, n=n, **kw)), wl)[0]

    assert one("152b8e", n=21).score == 0.90  # 5 min airborne
    assert one("152b8e", n=121).score == 0.95  # 30 min airborne
    g = one("152b8e", on_ground=True)
    assert g.score == 0.80 and "on the ground" in g.summary
    assert one("0a0a0a", registration="YV3033").score == 0.70  # US-VEN 0.60 + 0.10
    assert one("abc123").score == 0.85  # US-NK 0.75 + 0.10
    multi = wl.with_columns(pl.lit(["US-VEN", "US-IRAN"]).alias("programs"))
    assert detect(make_states(burst("152b8e")), multi)[0].score == 0.80  # max(0.60, 0.70) + 0.10
    top = wl.with_columns(pl.lit(["US-RUSHAR"]).alias("programs"))
    assert detect(make_states(burst("152b8e", n=121)), top)[0].score <= 1.0


def test_event_validates_baseline_none_and_provenance(wl):
    (e,) = detect(make_states(burst("152b8e", registration="RA-76686")), wl)
    assert Event.model_validate(e.model_dump()) == e
    assert set(json.loads(e.model_dump_json())) == {
        "id", "type", "domain", "time", "location", "subject", "score", "confidence", "baseline",
        "summary", "evidence", "provenance", "related"}
    assert e.baseline is None and is_valid_event_id(e.id) and e.ulid_time.replace(microsecond=0) == NOW
    assert e.provenance.detector == "watchlist_flight@0.1"
    lic = {s.name: s.license for s in e.provenance.sources}
    assert lic == {"adsb.lol": "ODbL-1.0", "opensanctions": "CC-BY-NC-4.0",
                   "tar1090-db": "unstated (Mictronics / tar1090-db)"}
    assert e.location.h3 == h3.latlng_to_cell(VILNIUS[1], VILNIUS[0], 7)
    (e,) = detect(make_states(burst("152b8e", source="foo")), wl)
    assert {s.name: s.license for s in e.provenance.sources}["foo"] == "unstated"
    long_wl = wl.with_columns(pl.lit(["US-RUSHAR"] + [f"PROGRAM-{i:02d}" for i in range(60)]).alias("programs"))
    (e,) = detect(make_states(burst("152b8e")), long_wl)
    assert len(e.summary) == 500 and e.summary.endswith("…")


def test_evidence_via_fake_writer(wl):
    w = FakeWriter()
    (e,) = detect(make_states(burst("152b8e")), wl, evidence=w, watchlist_meta={"opensanctions_version": "v1"})
    assert [x.id for x in e.evidence] == ["ev1", "ev2"]
    assert [x.kind for x in e.evidence] == [EvidenceKind.track, EvidenceKind.watchlist_hit]
    payload = w.calls[1][1]
    assert {"basis", "entity_id", "icao24", "match", "name", "programs", "registration_norm", "source_url"} <= set(payload)
    assert payload["versions"]["opensanctions"] == "v1"
    (e,) = detect(make_states(burst("152b8e")), wl)
    assert e.evidence == []


@pytest.mark.parametrize(
    "offset_min,expected_inserted",
    [(0, 0), (30, 0), (180, 0), (181, 1)],  # stored 09:00-10:00, gap 2 h inclusive
)
def test_guard_parametrised(wl, tmp_path, offset_min, expected_inserted):
    store = EventStore(tmp_path / "events")
    stored(store, "152b8e", T0, T0 + timedelta(hours=1))
    rep = run_detection(make_states(burst("152b8e", start=T0 + timedelta(minutes=offset_min))),
                        wl, store, run_id="r", detected_at=NOW)
    assert rep.inserted == expected_inserted and rep.suppressed_by_guard == 1 - expected_inserted


def test_guard_other_icao_and_rerun(wl, tmp_path):
    store = EventStore(tmp_path / "events")
    stored(store, "152b8e", T0, T0 + timedelta(hours=1))
    assert run_detection(make_states(burst("15405b")), wl, store, run_id="r", detected_at=NOW).inserted == 1
    empty = EventStore(tmp_path / "e2")
    states = make_states(burst("152b8e"))
    assert run_detection(states, wl, empty, run_id="r", detected_at=NOW).inserted == 1
    again = run_detection(states, wl, empty, run_id="r", detected_at=NOW)
    assert (again.inserted, again.suppressed_by_guard) == (0, 1)


def test_guard_runs_before_evidence(wl, tmp_path):
    store = EventStore(tmp_path / "events")
    stored(store, "152b8e", T0, T0 + timedelta(hours=1))
    w = FakeWriter()
    run_detection(make_states(burst("152b8e")), wl, store, run_id="r", evidence=w, detected_at=NOW)
    assert w.calls == []
    run_detection(make_states(burst("15405b")), wl, store, run_id="r", evidence=w, detected_at=NOW)
    assert len(w.calls) == 2


def test_related_filled_from_store(wl, tmp_path):
    store = EventStore(tmp_path / "events")
    for h in (10, 8):
        o = T0 - timedelta(hours=h)
        stored(store, "152b8e", o, o + timedelta(minutes=5))
    ids = [x.id for x in store.query().items]  # newest first
    rep = run_detection(make_states(burst("152b8e", start=T0 + timedelta(hours=5))), wl, store,
                        run_id="r", detected_at=NOW, max_related=1)
    assert rep.events[0].related == ids[:1]
    rep = run_detection(make_states(burst("15405b")), wl, store, run_id="r", detected_at=NOW)
    assert rep.events[0].related == []


def test_replay_labels_and_store(wl, tmp_path):
    s = synthetic_replay_states(NOW)
    assert s.height == 20 and s["t"][-1] == NOW and (s["source"] == "synthetic-replay").all()
    assert all(region_mask(s["lon"].to_list(), s["lat"].to_list()))
    assert main(["replay", "--data-dir", str(tmp_path)]) == 0  # no watchlist file present
    (e,) = EventStore(tmp_path / "events").query().items
    assert e.provenance.run_id.startswith("synthetic-") and e.summary.startswith("SYNTHETIC: ")
    assert [x.name for x in e.provenance.sources] == ["synthetic-replay"]
    assert e.provenance.sources[0].license == "synthetic"
    assert e.subject.icao24 == "00ffee" and e.subject.operator == "Synthetic Demo Operator"
    assert (e.score, e.confidence) == (0.70, 0.90)
    assert "sanctions" not in e.summary and "alias" not in e.summary
    assert {x.source for x in e.evidence} == {"synthetic-replay"}
    assert not (tmp_path / "states").exists()
    assert not wl["synthetic"].any() and "00ffee" not in wl["icao24"].to_list()
    # the real watchlist never matches the synthetic track
    assert find_sightings(s, wl) == []
    # prefix survives truncation
    long_wl = synthetic_watchlist(NOW).with_columns(pl.lit(["S" * 600]).alias("programs"))
    ev = build_event(find_sightings(s, long_wl)[0], run_id="synthetic-x", detected_at=NOW)
    assert ev.summary.startswith("SYNTHETIC: ") and len(ev.summary) <= 500


def test_replay_repeat_flag(tmp_path, capsys):
    args = ["replay", "--data-dir", str(tmp_path)]
    assert main(args) == 0
    capsys.readouterr()
    assert main(args) == 0
    assert "inserted=0" in capsys.readouterr().out
    assert main(args + ["--allow-repeat"]) == 0
    assert "inserted=1" in capsys.readouterr().out
    assert EventStore(tmp_path / "events").count() == 2
