import base64
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from seclayer.hazards import Hazard, HazardQuery, HazardStore
from seclayer.hazards.model import HazardSource
from seclayer.hazards.store import read_records, write_records
from seclayer.hazards.testing import (
    FARO,
    FIXED_NOW,
    make_hazard,
    square_polygon,
    write_hazards_parquet,
)


def store_for(tmp_path, records=(), meta=None):
    path = tmp_path / "hazards.parquet"
    if records is not None:
        write_hazards_parquet(path, records)
    if meta is not None:
        (tmp_path / "hazards_meta.json").write_text(json.dumps(meta))
    return HazardStore(path, now=lambda: FIXED_NOW)


def pt(id, lon, lat, **kw):
    return make_hazard(id=id, geometry={"type": "Point", "coordinates": [lon, lat]}, **kw)


def test_missing_file_is_empty(tmp_path):
    s = HazardStore(tmp_path / "nope.parquet", now=lambda: FIXED_NOW)
    assert len(s) == 0
    assert s.get("x") is None
    assert s.query(HazardQuery()) == ([], None)
    assert s.nearest((0, 0)) == []
    assert s.meta() == {}


def test_corrupt_file_is_empty_and_never_raises(tmp_path):
    p = tmp_path / "hazards.parquet"
    p.write_bytes(b"not parquet at all")
    s = HazardStore(p, now=lambda: FIXED_NOW)
    assert len(s) == 0
    s.reload_if_changed()
    assert read_records(p) == []
    (tmp_path / "hazards_meta.json").write_text("{broken")
    assert s.meta() == {}


def test_reload_if_changed_picks_up_new_file(tmp_path):
    s = store_for(tmp_path, [make_hazard(id="a")])
    assert len(s) == 1
    write_hazards_parquet(s.path, [make_hazard(id="a"), make_hazard(id="b")])
    st = os.stat(s.path)
    os.utime(s.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    assert len(s) == 1  # not yet reloaded
    s.reload_if_changed()
    assert len(s) == 2
    s.path.unlink()
    s.reload_if_changed()
    assert len(s) == 0


def test_get_includes_geometry_query_omits_by_default(tmp_path):
    s = store_for(tmp_path, [make_hazard(id="a")])
    g = s.get("a")
    assert g.geometry["type"] == "Polygon"
    hits, _ = s.query(HazardQuery())
    assert hits[0].hazard.geometry is None
    hits, _ = s.query(HazardQuery(), include_geometry=True)
    assert hits[0].hazard.geometry == g.geometry
    assert s.get("zzz") is None


def test_status_recomputed_with_injected_clock(tmp_path):
    recs = [
        make_hazard(id="act"),
        make_hazard(id="rec", ref_at=FIXED_NOW - timedelta(days=5)),
        make_hazard(id="past", ref_at=FIXED_NOW - timedelta(days=60)),
        make_hazard(id="notcur", is_current=False, ref_at=FIXED_NOW - timedelta(hours=1)),
    ]
    s = store_for(tmp_path, recs)
    assert {h.id: h.status for h in map(s.get, ["act", "rec", "past", "notcur"])} == {
        "act": "active", "rec": "recent", "past": "past", "notcur": "recent"}
    later = HazardStore(s.path, now=lambda: FIXED_NOW + timedelta(days=4))
    assert later.get("act").status == "recent"


def test_filter_kind_status_country_bbox_since(tmp_path):
    recs = [
        make_hazard(id="a", kind="wildfire", country="PT"),
        make_hazard(id="b", kind="flood", country="ES", ref_at=FIXED_NOW - timedelta(days=5),
                    geometry=square_polygon(-5.0, 40.0)),
        make_hazard(id="c", kind="burnt_area", country="PT", ref_at=FIXED_NOW - timedelta(days=60),
                    geometry=square_polygon(-8.5, 38.0)),
    ]
    s = store_for(tmp_path, recs)

    def ids(**kw):
        return sorted(h.hazard.id for h in s.query(HazardQuery(**kw))[0])

    assert ids() == ["a", "b", "c"]
    assert ids(kinds=["flood"]) == ["b"]
    assert ids(kinds=["flood", "burnt_area"]) == ["b", "c"]
    assert ids(statuses=["active", "past"]) == ["a", "c"]
    assert ids(country="pt") == ["a", "c"]
    assert ids(bbox=(-8.0, 36.9, -7.9, 37.1)) == ["a"]
    assert ids(bbox=(-6.0, 39.0, -4.0, 41.0)) == ["b"]
    assert ids(bbox=(20, 20, 30, 30)) == []
    assert ids(since=FIXED_NOW - timedelta(days=1)) == ["a"]
    assert ids(since=FIXED_NOW - timedelta(days=10)) == ["a", "b"]
    assert ids(kinds=["wildfire"], country="ES") == []


def test_since_requires_tz_aware():
    with pytest.raises(ValueError):
        HazardQuery(since=datetime(2026, 11, 1))
    assert HazardQuery(since=datetime(2026, 11, 1, tzinfo=UTC)).since is not None
    with pytest.raises(ValueError):
        HazardQuery(radius_km=501)
    with pytest.raises(ValueError):
        HazardQuery(limit=501)


def test_near_distance_zero_inside_polygon(tmp_path):
    s = store_for(tmp_path, [make_hazard(id="a")])
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=5))
    assert [(h.hazard.id, h.distance_km) for h in hits] == [("a", 0.0)]


def test_near_sorted_by_distance_and_radius_cut(tmp_path):
    recs = [
        pt("far", FARO[0] + 0.5, FARO[1]),
        pt("mid", FARO[0] + 0.2, FARO[1]),
        make_hazard(id="poly", geometry=square_polygon(FARO[0], FARO[1] + 0.3, 0.05)),
    ]
    s = store_for(tmp_path, recs)
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=100))
    assert [h.hazard.id for h in hits] == ["mid", "poly", "far"]
    d = {h.hazard.id: h.distance_km for h in hits}
    assert d["mid"] == pytest.approx(0.2 * 0.7986 * 111.195, rel=0.02)
    assert d["poly"] == pytest.approx(0.25 * 111.195, rel=0.02)
    assert d == {k: round(v, 3) for k, v in d.items()}
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=30))
    assert [h.hazard.id for h in hits] == ["mid", "poly"]
    # boundary: radius exactly the rounded distance is included, just below is not
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=d["mid"]))
    assert "mid" in [h.hazard.id for h in hits]
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=d["mid"] - 0.01))
    assert "mid" not in [h.hazard.id for h in hits]
    # near combined with bbox and kind
    hits, _ = s.query(HazardQuery(near=FARO, radius_km=100, bbox=(FARO[0] + 0.4, 36, FARO[0] + 0.6, 38)))
    assert [h.hazard.id for h in hits] == ["far"]


def test_default_order_status_severity_observed(tmp_path):
    day = timedelta(days=1)
    recs = [
        make_hazard(id="past-high", ref_at=FIXED_NOW - 60 * day, severity="high"),
        make_hazard(id="rec-low", ref_at=FIXED_NOW - 5 * day, severity="low"),
        make_hazard(id="act-null", severity=None),
        make_hazard(id="act-med-old", severity="medium", observed_at=FIXED_NOW - 5 * day),
        make_hazard(id="act-med-new", severity="medium", observed_at=FIXED_NOW - day),
        make_hazard(id="act-high", severity="high"),
        make_hazard(id="act-med-new-b", severity="medium", observed_at=FIXED_NOW - day),
        make_hazard(id="rec-high", ref_at=FIXED_NOW - 5 * day, severity="high"),
    ]
    s = store_for(tmp_path, recs)
    hits, _ = s.query(HazardQuery())
    assert [h.hazard.id for h in hits] == [
        "act-high", "act-med-new", "act-med-new-b", "act-med-old", "act-null", "rec-high", "rec-low", "past-high"]


def test_cursor_keyset_paging_no_dupes(tmp_path):
    recs = [make_hazard(id=f"h{i:02d}", severity=("high", "medium", "low", None)[i % 4],
                        observed_at=FIXED_NOW - timedelta(hours=i)) for i in range(11)]
    recs += [make_hazard(id="old", ref_at=FIXED_NOW - timedelta(days=50))]
    s = store_for(tmp_path, recs)
    seen, cur, pages = [], None, 0
    while True:
        hits, cur = s.query(HazardQuery(limit=5, cursor=cur))
        seen += [h.hazard.id for h in hits]
        pages += 1
        if cur is None:
            break
    full = [h.hazard.id for h in s.query(HazardQuery(limit=100))[0]]
    assert seen == full and len(set(seen)) == 12 and pages == 3
    assert s.query(HazardQuery(limit=12))[1] is None
    # near paging
    recs = [pt(f"n{i}", FARO[0] + 0.01 * i, FARO[1]) for i in range(7)]
    (tmp_path / "x").mkdir()
    s = store_for(tmp_path / "x", recs)
    seen, cur = [], None
    while True:
        hits, cur = s.query(HazardQuery(near=FARO, radius_km=50, limit=3, cursor=cur))
        seen += [h.hazard.id for h in hits]
        if cur is None:
            break
    assert seen == [f"n{i}" for i in range(7)]


def test_cursor_malformed_or_fingerprint_mismatch_is_value_error(tmp_path):
    s = store_for(tmp_path, [make_hazard(id=f"h{i}") for i in range(4)])
    _, cur = s.query(HazardQuery(limit=2))
    assert cur
    for bad in ("!!!", "", base64.urlsafe_b64encode(b"[1,2]").decode(),
                base64.urlsafe_b64encode(b'{"k":[0],"f":"x"}').decode()):
        if bad == "":
            continue  # empty cursor means "no cursor"
        with pytest.raises(ValueError, match="invalid_cursor"):
            s.query(HazardQuery(cursor=bad))
    with pytest.raises(ValueError, match="invalid_cursor"):
        s.query(HazardQuery(limit=2, kinds=["flood"], cursor=cur))
    with pytest.raises(ValueError, match="invalid_cursor"):
        s.query(HazardQuery(limit=2, near=FARO, cursor=cur))
    # since is not part of the fingerprint
    s.query(HazardQuery(limit=2, since=FIXED_NOW - timedelta(days=9), cursor=cur))


def test_nearest_limit_and_filters(tmp_path):
    recs = [pt(f"p{i}", FARO[0] + 0.05 * i, FARO[1], kind="flood" if i % 2 else "wildfire") for i in range(6)]
    recs.append(pt("p-past", FARO[0] + 0.01, FARO[1], ref_at=FIXED_NOW - timedelta(days=70)))
    s = store_for(tmp_path, recs)
    near = s.nearest(FARO, radius_km=200, limit=3)
    assert [h.hazard.id for h in near] == ["p0", "p-past", "p1"]
    assert all(h.hazard.geometry is None for h in near)
    assert [h.hazard.id for h in s.nearest(FARO, kinds=["flood"], limit=10)] == ["p1", "p3", "p5"]
    assert [h.hazard.id for h in s.nearest(FARO, statuses=["past"])] == ["p-past"]
    assert [h.hazard.id for h in s.nearest(FARO, radius_km=0.5)] == ["p0"]
    with pytest.raises(ValueError):
        s.nearest(FARO, radius_km=501)


def test_coverage_counts(tmp_path):
    meta = {"sources": {"gdacs": {"status": "ok", "last_ok_at": "2026-11-29T09:50:00Z", "count": 2},
                        "effis": {"status": "failed", "last_ok_at": "2026-11-29T09:35:00Z"}}}
    recs = [make_hazard(id="a"), make_hazard(id="b", kind="flood", ref_at=FIXED_NOW - timedelta(days=5)),
            make_hazard(id="c", kind="burnt_area", ref_at=FIXED_NOW - timedelta(days=60),
                        source={"name": "EFFIS"})]
    cov = store_for(tmp_path, recs, meta).coverage()
    assert cov == {
        "retrieved_at": "2026-11-29T09:50:00Z", "total": 3,
        "counts": {"by_kind": {"wildfire": 1, "flood": 1, "burnt_area": 1},
                   "by_status": {"active": 1, "recent": 1, "past": 1},
                   "by_source": {"GDACS": 2, "EFFIS": 1}},
        "sources": meta["sources"]}


def test_coverage_empty_store_exact_shape(tmp_path):
    empty = {"retrieved_at": None, "total": 0, "counts": {"by_kind": {}, "by_status": {}, "by_source": {}},
             "sources": {}}
    assert HazardStore(tmp_path / "none.parquet").coverage() == empty
    assert store_for(tmp_path, [], {"sources": {"gdacs": {"status": "failed", "last_ok_at": None}}}).coverage() \
        == empty


def test_coverage_all_failed_first_run_retrieved_at_none(tmp_path):
    (tmp_path / "hazards_meta.json").write_text(json.dumps(
        {"sources": {"effis": {"status": "failed", "last_ok_at": None, "error": "x: 503"}}}))
    s = HazardStore(tmp_path / "hazards.parquet", now=lambda: FIXED_NOW)  # meta only, no Parquet
    cov = s.coverage()
    assert cov["retrieved_at"] is None and cov["total"] == 0


def test_coverage_ok_but_empty_snapshot_retrieved_at_set(tmp_path):
    meta = {"sources": {"effis": {"status": "ok", "last_ok_at": "2026-11-29T09:50:00Z", "count": 0},
                        "gdacs": {"status": "ok", "last_ok_at": "2026-11-29T09:51:00Z", "count": 0}}}
    cov = store_for(tmp_path, [], meta).coverage()
    assert cov["retrieved_at"] == "2026-11-29T09:51:00Z"
    assert cov["total"] == 0
    assert cov["sources"] == meta["sources"]
    assert cov["counts"] == {"by_kind": {}, "by_status": {}, "by_source": {}}


def test_make_hazard_defaults_and_overrides():
    r = make_hazard()
    h = r.hazard
    assert (h.id, h.kind, h.status, h.severity, h.source.name) == ("gdacs-wf-1", "wildfire", "active", "medium", "GDACS")
    assert r.ref_at == FIXED_NOW - timedelta(hours=1) and r.is_current is True
    assert h.observed_at == FIXED_NOW - timedelta(days=2)
    assert h.point == pytest.approx((-7.93, 37.02), abs=1e-6)
    assert h.bbox == pytest.approx((-7.98, 36.97, -7.88, 37.07))
    assert h.h3 and h.geometry["type"] == "Polygon"
    assert h.source.license.startswith("GDACS")
    r2 = make_hazard(id="e-1", source={"name": "EFFIS"}, ref_at=FIXED_NOW - timedelta(days=5), is_current=False,
                     kind="burnt_area", geometry=None, point=(1.0, 2.0))
    assert r2.hazard.status == "recent" and r2.hazard.source.name == "EFFIS"
    assert r2.hazard.source.license.startswith("Copernicus EMS, attribution: EFFIS")
    assert r2.hazard.geometry is None and r2.hazard.bbox == (1.0, 2.0, 1.0, 2.0)
    r3 = make_hazard(source=HazardSource(name="CEMS-RM", license="x", retrieved_at=FIXED_NOW))
    assert r3.hazard.source.license == "x"
    assert make_hazard(ref_at=FIXED_NOW - timedelta(days=60)).hazard.status == "past"
    assert isinstance(r.hazard, Hazard)


def test_write_records_atomic_no_tmp_left(tmp_path):
    path = tmp_path / "sub" / "hazards.parquet"
    write_records(path, [make_hazard(id="b"), make_hazard(id="a")])
    assert [p.name for p in path.parent.iterdir()] == ["hazards.parquet"]
    assert [r.hazard.id for r in read_records(path, now=FIXED_NOW)] == ["a", "b"]
    write_records(path, [])  # empty file is written (schema only)
    assert read_records(path) == []
    assert [p.name for p in path.parent.iterdir()] == ["hazards.parquet"]
    # failure leaves no tmp and keeps the previous file
    write_records(path, [make_hazard(id="a")])
    bad = make_hazard(id="z")
    object.__setattr__(bad.hazard, "geometry", {"type": "Polygon", "coordinates": object()})
    with pytest.raises(TypeError):
        write_records(path, [bad])
    assert [p.name for p in path.parent.iterdir()] == ["hazards.parquet"]
    assert len(read_records(path)) == 1


def test_round_trip_records_microseconds_truncated_by_build_not_store(tmp_path):
    obs = datetime(2026, 11, 3, 1, 21, 0, 949183, tzinfo=UTC)
    rec = make_hazard(id="rt", observed_at=obs, updated_at=obs, ref_at=obs, is_current=False,
                      source={"retrieved_at": obs}, area_ha=1327.0, country="PT", severity="high")
    path = tmp_path / "hazards.parquet"
    write_records(path, [rec])
    back = read_records(path, now=FIXED_NOW)[0]
    assert back.ref_at == obs and back.is_current is False
    assert back.hazard.observed_at == obs and back.hazard.updated_at == obs
    assert back.hazard.source.retrieved_at == obs
    assert back.hazard.model_copy(update={"status": rec.hazard.status}) == rec.hazard
    store = HazardStore(path, now=lambda: FIXED_NOW)
    assert store.get("rt").observed_at == obs
    assert store.get("rt").model_dump(mode="json")["observed_at"] == "2026-11-03T01:21:00.949183Z"
