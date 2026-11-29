import copy
from datetime import timedelta

import pytest

from seclayer.hazards.gdacs import GeomCache, _pick_footprint, fetch_gdacs, parse_gdacs_list
from seclayer.hazards.geometry import geom_bbox

from .fakes import (
    GDACS_GEOM,
    GDACS_LIST,
    NOW,
    FakeTransport,
    jbytes,
    load_bytes,
    load_json,
    make_http,
)

EUROPE = (-25.0, 34.0, 45.0, 72.0)


def by_id(records):
    return {r.hazard.id: r for r in records}


def list_transport(*pages):
    """Routes the list endpoint to successive pages by `pagenumber`; geometry from fixtures."""
    t = FakeTransport()
    t.add(GDACS_LIST, lambda url, params: jbytes(pages[int(params["pagenumber"]) - 1]))
    t.add(f"{GDACS_GEOM}?eventtype=FL", load_bytes("gdacs_geom_fl.json"))
    t.add(f"{GDACS_GEOM}?eventtype=WF", load_bytes("gdacs_geom_wf.json"))
    return t


def fetch(t, **kw):
    kw.setdefault("geom_cache", GeomCache(None))
    return by_id(fetch_gdacs(make_http(t), now=NOW, **kw))


def test_parse_list_fields_and_ids():
    pairs = parse_gdacs_list(load_json("gdacs_list_p1.json"), now=NOW)
    recs = by_id(r for _, r in pairs)
    fl = recs["gdacs-fl-1104285"]
    h = fl.hazard
    assert (h.kind, h.status, h.severity, h.country, h.area_ha) == ("flood", "active", "low", "HR", None)
    assert h.name == "Flood in Croatia" and h.point == (13.9151, 45.1934)
    assert h.geometry == {"type": "Point", "coordinates": [13.9151, 45.1934]}
    assert h.source.name == "GDACS" and h.source.url == "https://www.gdacs.org/report.aspx?eventid=1104285&episodeid=4&eventtype=FL"
    assert fl.is_current is True and fl.ref_at.isoformat().startswith("2026-11-27T01:00")
    assert h.observed_at.isoformat().startswith("2026-11-12T01:00")
    ie = recs["gdacs-fl-1104295"]
    assert ie.is_current is False and ie.hazard.status == "recent"
    rs = recs["gdacs-wf-1040001"].hazard
    assert (rs.kind, rs.severity, rs.country, rs.area_ha) == ("wildfire", "medium", "RS", 1500.0)
    assert recs["gdacs-wf-1040002"].hazard.severity == "high"


def test_bbox_filter_drops_australia():
    pages = load_json("gdacs_list_p1.json")
    all_ids = {r.hazard.id for _, r in parse_gdacs_list(pages, now=NOW)}
    eu_ids = {r.hazard.id for _, r in parse_gdacs_list(pages, now=NOW, bbox=EUROPE)}
    assert "gdacs-wf-1033859" in all_ids and "gdacs-wf-1033859" not in eu_ids
    t = list_transport(pages)
    assert "gdacs-wf-1033859" not in fetch(t, max_geometries=0)


def test_alertlevel_param_includes_green():
    t = list_transport(load_json("gdacs_list_p1.json"))
    fetch(t, max_geometries=0)
    (url, params), = t.calls
    assert "geteventlist/SEARCH" in url
    assert params["alertlevel"] == "Green;Orange;Red" and params["eventlist"] == "WF;FL"
    assert params["fromdate"] == "2026-10-30" and params["todate"] == "2026-11-29" and params["pagenumber"] == "1"


def _generated_page(count, start=2_000_000):
    base = load_json("gdacs_list_p1.json")["features"][1]  # FL Slovenia, inside the bbox
    feats = []
    for i in range(count):
        f = copy.deepcopy(base)
        f["properties"]["eventid"] = start + i
        f["properties"]["url"] = {"geometry": f"https://x/{GDACS_GEOM}?eventtype=FL&eventid={start + i}&episodeid=1",
                                  "report": "r"}
        feats.append(f)
    return {"type": "FeatureCollection", "features": feats}


def test_pages_until_short_page_and_dedupes():
    croatia = load_json("gdacs_list_p1.json")["features"][0]
    newer = copy.deepcopy(croatia)
    newer["properties"].update(episodeid=5, name="Flood in Croatia (episode 5)", todate="2026-11-28T01:00:00")
    older = copy.deepcopy(croatia)
    older["properties"].update(episodeid=2, name="Flood in Croatia (old)")
    page1 = _generated_page(99)
    page1["features"].append(croatia)  # 100 features -> another page is requested
    page2 = {"features": [newer, older]}  # short page -> stop
    t = list_transport(page1, page2)
    recs = fetch(t, max_geometries=0)
    assert [c[1]["pagenumber"] for c in t.calls] == ["1", "2"]
    assert len(recs) == 100  # 99 generated + one Croatia
    assert recs["gdacs-fl-1104285"].hazard.name == "Flood in Croatia (episode 5)"


def test_max_pages_caps_requests():
    full = _generated_page(100)
    t = list_transport(full, _generated_page(100, 3_000_000), _generated_page(100, 4_000_000))
    recs = fetch(t, max_pages=2, max_geometries=0)
    assert len(t.calls) == 2 and len(recs) == 200


def test_geometry_priority_affected_then_area_then_global():
    fl = load_json("gdacs_geom_fl.json")
    classes = {f["properties"]["Class"]: f["geometry"] for f in fl["features"]}
    aff = _pick_footprint(fl)
    assert aff["type"] == "Polygon" and geom_bbox(aff) == pytest.approx(geom_bbox(classes["Poly_Affected"]), abs=1e-4)
    no_aff = {"features": [f for f in fl["features"] if f["properties"]["Class"] != "Poly_Affected"]}
    assert _pick_footprint(no_aff)["type"] == "MultiPolygon"  # Poly_Global
    wf = load_json("gdacs_geom_wf.json")
    assert _pick_footprint(wf)["type"] == "Polygon"  # Poly_area
    both = {"features": [f for f in fl["features"] if f["properties"]["Class"] == "Poly_Global"] + wf["features"]}
    assert geom_bbox(_pick_footprint(both)) == pytest.approx(geom_bbox(
        next(f["geometry"] for f in wf["features"] if f["properties"]["Class"] == "Poly_area")), abs=1e-4)
    assert _pick_footprint({"features": [f for f in fl["features"] if f["geometry"]["type"] == "Point"]}) is None
    t = list_transport(load_json("gdacs_list_p1.json"))
    recs = fetch(t)
    assert recs["gdacs-fl-1104285"].hazard.geometry["type"] == "Polygon"
    assert recs["gdacs-wf-1040001"].hazard.geometry["type"] == "Polygon"


def test_geometry_failure_keeps_point():
    t = FakeTransport()
    t.add(GDACS_LIST, load_bytes("gdacs_list_p1.json"))
    t.add(GDACS_GEOM, (500, b"boom"))
    recs = fetch(t)
    assert recs["gdacs-fl-1104285"].hazard.geometry["type"] == "Point"
    assert len(recs) == 6  # the source did not fail


def test_geometry_cache_hit_skips_request_and_changed_datemodified_refetches(tmp_path):
    cache = GeomCache(tmp_path / "raw")
    page = load_json("gdacs_list_p1.json")
    t = list_transport(page)
    fetch(t, geom_cache=cache)
    first = len(t.calls_to(GDACS_GEOM))
    assert first == 6
    t2 = list_transport(page)
    recs = fetch(t2, geom_cache=cache)
    assert t2.calls_to(GDACS_GEOM) == []
    assert recs["gdacs-fl-1104285"].hazard.geometry["type"] == "Polygon"
    changed = copy.deepcopy(page)
    changed["features"][0]["properties"]["datemodified"] = "2026-11-29T09:30:00"
    t3 = list_transport(changed)
    fetch(t3, geom_cache=cache)
    refetched = t3.calls_to(GDACS_GEOM)
    assert len(refetched) == 1 and "eventid=1104285" in refetched[0][0]


def test_corrupt_cache_file_is_a_miss(tmp_path):
    cache = GeomCache(tmp_path)
    (tmp_path / "k.json").write_text("{not json")
    assert cache.get("k") is None and cache.get("absent") is None
    cache.put("k", {"type": "Point", "coordinates": [1, 2]})
    assert cache.get("k") == {"type": "Point", "coordinates": [1, 2]}
    assert not list(tmp_path.glob("*.tmp"))


def test_max_geometries_cap_orders_orange_red_first():
    t = list_transport(load_json("gdacs_list_p1.json"))
    fetch(t, max_geometries=2)
    urls = [c[0] for c in t.calls_to(GDACS_GEOM)]
    assert len(urls) == 2
    assert "eventid=1040002" in urls[0]  # Red first
    assert "eventid=1040001" in urls[1]  # then Orange
