import json
import os
import threading
from pathlib import Path

import polars as pl
import pytest

from seclayer.facilities import store as store_mod
from seclayer.facilities.model import Facility, FacilityQuery
from seclayer.facilities.store import FacilityStore
from seclayer.facilities.testing import make_facility, write_facilities_parquet

PRAGUE = (14.42, 50.08)
BRNO = (16.61, 49.20)


def _mk(i, **kw):
    return make_facility(id=f"osm-way-{i}", **kw)


@pytest.fixture
def facs():
    out = [
        _mk(1, name="Fakultní nemocnice v Motole", point=(14.34, 50.07), specialities=["trauma", "paediatrics"],
            emergency=True),
        _mk(2, name="Dětská nemocnice v Motole", point=(14.35, 50.075), specialities=["paediatrics"], emergency=False),
        _mk(3, name="Nemocnice Brno", point=BRNO, emergency=None, specialities=None, speciality_source=None),
        _mk(4, name="Hospital Dresden", point=(13.74, 51.05), country="DE", emergency=True),
        _mk(5, name="Policie Praha 6", kind="police", point=(14.39, 50.1)),
        _mk(6, name="Městská policie Brno", kind="police", point=(16.62, 49.19), subtype="municipal"),
        _mk(7, name="HZS Praha", kind="fire_station", point=(14.43, 50.09)),
        _mk(8, name="Alpha hospital", point=(14.5, 50.0), country=None, emergency=True),
    ]
    for i in range(9, 31):
        out.append(_mk(i, name=f"Station {i:02d}", kind="fire_station", point=(14.0 + i * 0.01, 50.0)))
    return out


@pytest.fixture
def path(tmp_path, facs):
    p = tmp_path / "facilities.parquet"
    write_facilities_parquet(p, facs)
    return p


@pytest.fixture
def store(path):
    return FacilityStore(path)


def test_missing_file_is_empty_store_and_never_raises(tmp_path):
    s = FacilityStore(tmp_path / "nope.parquet")
    s.reload_if_changed()
    assert len(s) == 0 and s.get("x") is None
    assert s.query(FacilityQuery()) == ([], None)
    assert set(s.nearest(PRAGUE)) == {"hospital", "police", "fire_station"}


def test_corrupt_file_is_empty_store(tmp_path):
    p = tmp_path / "facilities.parquet"
    p.write_bytes(b"not parquet")
    s = FacilityStore(p)
    assert len(s) == 0 and s.query(FacilityQuery())[0] == []


def test_get_known_and_unknown_id(store):
    f = store.get("osm-way-3")
    assert f is not None and f.name == "Nemocnice Brno"
    assert store.get("osm-way-999") is None


def test_query_filter_kinds_country_bbox(store):
    hits, _ = store.query(FacilityQuery(kinds=["police"]))
    assert {h.facility.id for h in hits} == {"osm-way-5", "osm-way-6"}
    hits, _ = store.query(FacilityQuery(country="de"))
    assert [h.facility.id for h in hits] == ["osm-way-4"]
    hits, _ = store.query(FacilityQuery(kinds=["hospital"], bbox=(16, 49, 17, 50)))
    assert [h.facility.id for h in hits] == ["osm-way-3"]
    # null-country rows are excluded by a country filter
    ids = {h.facility.id for h in store.query(FacilityQuery(country="CZ"))[0]}
    assert "osm-way-8" not in ids


def test_query_emergency_true_false_and_null_excluded(store):
    t = {h.facility.id for h in store.query(FacilityQuery(emergency=True))[0]}
    f = {h.facility.id for h in store.query(FacilityQuery(emergency=False))[0]}
    assert t == {"osm-way-1", "osm-way-4", "osm-way-8"}
    assert f == {"osm-way-2"}


def test_query_speciality_or_semantics_excludes_non_hospitals(store):
    ids = {h.facility.id for h in store.query(FacilityQuery(specialities=["trauma", "paediatrics"]))[0]}
    assert {"osm-way-1", "osm-way-2"} <= ids
    assert "osm-way-3" not in ids and "osm-way-5" not in ids and "osm-way-7" not in ids
    only = {h.facility.id for h in store.query(FacilityQuery(specialities=["paediatrics"]))[0]}
    assert only == {"osm-way-2", "osm-way-1"}


def test_query_q_accent_insensitive_tokens(store):
    ids = [h.facility.id for h in store.query(FacilityQuery(q="detska motol"))[0]]
    assert ids == ["osm-way-2"]
    assert store.query(FacilityQuery(q="DĚTSKÁ  nemocnice"))[0][0].facility.id == "osm-way-2"
    assert store.query(FacilityQuery(q="zzz"))[0] == []


def test_query_near_sorted_by_distance_with_distance_km(store):
    hits, _ = store.query(FacilityQuery(near=PRAGUE, radius_km=25))
    ds = [h.distance_km for h in hits]
    assert ds == sorted(ds) and all(d is not None for d in ds)
    assert all(round(d, 3) == d for d in ds)
    assert "osm-way-3" not in {h.facility.id for h in hits}


def test_query_near_radius_cutoff(store):
    ids = {h.facility.id for h in store.query(FacilityQuery(near=PRAGUE, radius_km=1))[0]}
    assert ids == set() or ids <= {"osm-way-7", "osm-way-5"}
    big = {h.facility.id for h in store.query(FacilityQuery(near=PRAGUE, radius_km=100, kinds=["hospital"]))[0]}
    assert "osm-way-3" not in big and "osm-way-1" in big


def test_query_near_distance_matches_haversine_within_1m(store):
    hits, _ = store.query(FacilityQuery(near=PRAGUE, radius_km=100, kinds=["hospital"], q="brno"))
    assert hits == []  # Brno is ~184 km away
    d = store_mod.haversine_km(PRAGUE[0], PRAGUE[1], BRNO[0], BRNO[1])
    assert abs(d - 185.6) < 1.0  # PRAGUE/BRNO test coordinates (city centres are ~184.5 km)
    # an exact known small distance: 0.01 deg of latitude
    assert abs(store_mod.haversine_km(14.0, 50.0, 14.0, 50.01) - 1.11195) < 0.001
    hit = store.query(FacilityQuery(near=PRAGUE, radius_km=100, q="dresden"))[0]
    assert hit == []  # Dresden is ~110 km away
    h = store.query(FacilityQuery(near=PRAGUE, radius_km=100, q="station 09"))[0][0]
    ref = store_mod.haversine_km(PRAGUE[0], PRAGUE[1], *h.facility.point)
    assert abs(h.distance_km - ref) < 0.001


def test_query_without_near_sorted_by_kind_name_id_and_distance_none(store):
    hits, _ = store.query(FacilityQuery(limit=500))
    assert all(h.distance_km is None for h in hits)
    kinds = [h.facility.kind for h in hits]
    rank = {"hospital": 0, "police": 1, "fire_station": 2}
    assert [rank[k] for k in kinds] == sorted(rank[k] for k in kinds)
    names = [h.facility.name for h in hits if h.facility.kind == "hospital"]
    assert names == ["Alpha hospital", "Dětská nemocnice v Motole", "Fakultní nemocnice v Motole",
                     "Hospital Dresden", "Nemocnice Brno"]


def test_capped_bbox_view_keeps_hospitals_first(store):
    hits, nxt = store.query(FacilityQuery(bbox=(13, 49, 17, 52), limit=5))
    assert [h.facility.kind for h in hits] == ["hospital"] * 5
    assert nxt is not None


def test_kinds_filter_applied_before_limit(store):
    hits, _ = store.query(FacilityQuery(kinds=["fire_station"], limit=3))
    assert len(hits) == 3 and all(h.facility.kind == "fire_station" for h in hits)


def test_write_facilities_parquet_helper_roundtrip_and_atomic(tmp_path, facs):
    p = tmp_path / "sub" / "facilities.parquet"
    write_facilities_parquet(p, facs)
    df = pl.read_parquet(p)
    assert df["id"].to_list() == sorted(f.id for f in facs)
    assert set(df["region_ids"].to_list()[0]) == {"test"}
    assert [x.name for x in p.parent.iterdir()] == ["facilities.parquet"]
    # failing writer leaves the old file intact and no tmp behind
    bad = make_facility(id="osm-way-77")
    object.__setattr__(bad, "point", ("x", "y"))
    before = p.read_bytes()
    with pytest.raises(Exception):
        write_facilities_parquet(p, [bad])
    assert p.read_bytes() == before
    assert [x.name for x in p.parent.iterdir()] == ["facilities.parquet"]


def test_pagination_cursor_walks_all_items_without_dupes(store):
    seen, cur = [], None
    while True:
        hits, cur = store.query(FacilityQuery(limit=7, cursor=cur))
        seen += [h.facility.id for h in hits]
        if cur is None:
            break
    assert len(seen) == 30 == len(set(seen))
    # near-mode pagination too
    seen, cur = [], None
    while True:
        hits, cur = store.query(FacilityQuery(limit=2, cursor=cur, near=PRAGUE, radius_km=50))
        seen += [h.facility.id for h in hits]
        if cur is None:
            break
    assert len(seen) == len(set(seen)) > 4


def test_cursor_invalid_raises_value_error(store):
    for bad in ("!!!", "e30=", "bm90anNvbg=="):
        with pytest.raises(ValueError, match="invalid_cursor"):
            store.query(FacilityQuery(cursor=bad))


def test_cursor_rejected_after_filter_change(store):
    _, cur = store.query(FacilityQuery(limit=2))
    assert cur
    with pytest.raises(ValueError, match="invalid_cursor"):
        store.query(FacilityQuery(limit=2, cursor=cur, kinds=["police"]))


def test_limit_bounds_validation():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        FacilityQuery(limit=501)
    with pytest.raises(ValidationError):
        FacilityQuery(limit=0)


def test_nearest_has_all_kind_keys_even_when_empty(store):
    r = store.nearest((0.0, 0.0))
    assert r == {"hospital": [], "police": [], "fire_station": []}
    with pytest.raises(ValueError):
        store.nearest(PRAGUE, radius_km=0)
    with pytest.raises(ValueError):
        store.nearest(PRAGUE, radius_km=101)


def test_nearest_hospital_emergency_first_then_distance(tmp_path):
    p = tmp_path / "f.parquet"
    near_no = _mk(1, point=(14.42, 50.081), emergency=False)
    far_yes = _mk(2, point=(14.50, 50.10), emergency=True)
    unk = _mk(3, point=(14.421, 50.08), emergency=None)
    write_facilities_parquet(p, [near_no, far_yes, unk])
    r = FacilityStore(p).nearest(PRAGUE)
    assert [h.facility.id for h in r["hospital"]] == ["osm-way-2", "osm-way-3", "osm-way-1"]
    assert all(h.distance_km is not None for h in r["hospital"])


def test_nearest_per_kind_cap_and_kinds_subset(store):
    r = store.nearest(PRAGUE, radius_km=50, per_kind=2)
    assert len(r["fire_station"]) == 2 and len(r["hospital"]) == 2
    assert set(store.nearest(PRAGUE, kinds=["police"])) == {"police"}
    ds = [h.distance_km for h in r["fire_station"]]
    assert ds == sorted(ds)


def _bump(p: Path, ns=2_000_000_000):
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + ns))


def test_reload_if_changed_picks_up_new_file(path):
    s = FacilityStore(path)
    assert len(s) == 30
    write_facilities_parquet(path, [make_facility()])
    _bump(path)
    s.reload_if_changed()
    assert len(s) == 1


def test_reload_noop_when_unchanged(path, monkeypatch):
    s = FacilityStore(path)
    calls = []
    orig = s._loader
    monkeypatch.setattr(s, "_loader", lambda p: calls.append(p) or orig(p))
    s.reload_if_changed()
    s.reload_if_changed()
    assert calls == []
    _bump(path)
    s.reload_if_changed()
    assert len(calls) == 1


def test_reload_when_file_deleted_becomes_empty(path):
    s = FacilityStore(path)
    path.unlink()
    s.reload_if_changed()
    assert len(s) == 0 and s.coverage()["total"] == 0


def test_concurrent_reads_during_reload(path, facs):
    s = FacilityStore(path)
    errors, stop = [], threading.Event()

    def reader():
        try:
            for _ in range(200):
                s.reload_if_changed()
                s.query(FacilityQuery(near=PRAGUE, radius_km=50))
                s.nearest(PRAGUE)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def writer():
        n = 0
        while not stop.is_set():
            write_facilities_parquet(path, facs[: 10 + n % 15])
            _bump(path, ns=(n + 1) * 1_000_000)
            n += 1

    ts = [threading.Thread(target=reader) for _ in range(8)]
    w = threading.Thread(target=writer)
    w.start()
    [t.start() for t in ts]
    [t.join() for t in ts]
    stop.set()
    w.join()
    assert errors == []


def test_coverage_counts_and_regions_from_meta(path):
    meta = {
        "regions": [{"id": "area:CZ", "kind": "area", "status": "ok", "counts": {"hospital": 3},
                     "fetched_at": "2026-11-28T12:00:00Z", "centre": [1, 2]}],
    }
    (path.parent / "facilities_meta.json").write_text(json.dumps(meta))
    c = FacilityStore(path).coverage()
    assert c["total"] == 30 and c["retrieved_at"] == "2026-11-28T12:00:00Z"
    assert c["counts"]["hospital"] == {"CZ": 3, "DE": 1, "??": 1}
    assert c["regions"] == [{"id": "area:CZ", "kind": "area", "status": "ok", "counts": {"hospital": 3},
                             "fetched_at": "2026-11-28T12:00:00Z"}]
    assert FacilityStore(path).meta()["regions"][0]["id"] == "area:CZ"


def test_coverage_without_meta(path):
    c = FacilityStore(path).coverage()
    assert c["regions"] == [] and c["total"] == 30 and c["retrieved_at"] and c["counts"]["police"] == {"CZ": 2}


def test_coverage_empty_store_exact_shape(tmp_path):
    assert FacilityStore(tmp_path / "x.parquet").coverage() == {
        "retrieved_at": None, "regions": [], "counts": {}, "total": 0}


def test_make_facility_defaults_and_overrides():
    f = make_facility()
    assert f.id == "osm-way-1" and f.kind == "hospital" and f.point == (14.42, 50.08)
    assert f.h3 == "871e3541effffff" or len(f.h3) == 15
    p = make_facility(kind="fire_station", point=(16.6, 49.2), beds=5, emergency=True)
    assert p.beds is None and p.emergency is None and p.subtype == "professional"
    assert p.h3 != f.h3
    assert make_facility(h3="871e3541effffff", point=(1.0, 2.0)).h3 == "871e3541effffff"


def test_roundtrip_facility_fields_exact(tmp_path):
    p = tmp_path / "f.parquet"
    full = make_facility(id="osm-relation-5", name_en="X", operator="Op", operator_type="public", phone="1",
                         website="https://a", email="a@b", opening_hours="24/7", wikidata="Q1", beds=100,
                         helipad=True, address={"street": "S", "housenumber": "1", "postcode": "1", "city": "C"})
    bare = make_facility(id="osm-node-2", specialities=None, speciality_source=None, emergency=None, helipad=None,
                         beds=None)
    police = make_facility(id="osm-node-3", kind="police")
    write_facilities_parquet(p, [full, bare, police])
    s = FacilityStore(p)
    for f in (full, bare, police):
        g = s.get(f.id)
        assert g == f and isinstance(g, Facility)
        assert g.source.retrieved_at.tzinfo is not None and g.source.retrieved_at.utcoffset().total_seconds() == 0
    assert s.get("osm-node-2").specialities is None
