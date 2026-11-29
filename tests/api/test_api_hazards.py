"""REST hazards routes and the hazards part of the event context (T36a)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from facilities_fixture import build_store as build_facilities
from hazards_fixture import (
    ACTIVE, ALL_IDS, EKCH, FIXED_NOW, H_BURNT_LPFR, H_FIRE_ES, H_FIRE_LPFR, H_FLOOD_EKCH, H_FLOOD_PT,
    H_INSIDE_EKCH, H_OTHER, LPFR, build_store, empty_store, hazards,
)
from seclayer.hazards.testing import make_hazard, square_polygon, write_hazards_parquet
from seclayer.testing import make_event

KEY = {"X-API-Key": "test-key-0123456789"}


@pytest.fixture
def hclient(build_app, tmp_path):
    app = build_app(hazard_store=build_store(tmp_path), facility_store=build_facilities(tmp_path))
    with TestClient(app, headers=KEY, raise_server_exceptions=False) as c:
        c.app_ = app
        yield c


def ids(r):
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


def ordered(r):
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def test_hazards_requires_api_key(build_app, tmp_path):
    c = TestClient(build_app(hazard_store=build_store(tmp_path)), raise_server_exceptions=False)
    for path in ("/v1/hazards", "/v1/hazards/geojson", f"/v1/hazards/{H_FIRE_ES}", "/v1/events/evt_x/context"):
        assert c.get(path).status_code == 401


def test_list_no_filter(hclient):
    body = hclient.get("/v1/hazards").json()
    assert {i["id"] for i in body["items"]} == ALL_IDS and body["next_cursor"] is None
    assert all(i["distance_km"] is None and i["geometry"] is None for i in body["items"])
    first = body["items"][0]
    assert first["status"] == "active" and first["severity"] == "high"


def test_list_geometry_true(hclient):
    items = hclient.get("/v1/hazards?geometry=true").json()["items"]
    assert len(items) == 7 and all(i["geometry"]["type"] in ("Polygon", "Point") for i in items)


def test_list_kind_status_repeat_and_comma(hclient):
    a = ids(hclient.get("/v1/hazards?kind=wildfire&kind=flood"))
    assert a == ids(hclient.get("/v1/hazards?kind=wildfire,flood")) == ids(hclient.get("/v1/hazards?kind=Wildfire,FLOOD"))
    assert a == {H_FIRE_LPFR, H_FLOOD_PT, H_FLOOD_EKCH, H_INSIDE_EKCH, H_FIRE_ES}
    r = hclient.get("/v1/hazards?status=active")
    assert ids(r) == {H_FIRE_LPFR, H_INSIDE_EKCH, H_FIRE_ES} and all(i["status"] == "active" for i in r.json()["items"])


def test_list_near_sorted_with_distance(hclient):
    items = hclient.get(f"/v1/hazards?near={EKCH[0]},{EKCH[1]}&radius_km=50").json()["items"]
    d = [i["distance_km"] for i in items]
    assert d == sorted(d) and all(isinstance(x, float) and x <= 50 for x in d)
    assert items[0]["id"] == H_INSIDE_EKCH and items[0]["distance_km"] == 0.0
    got = {i["id"] for i in items}
    assert H_FIRE_ES not in got and H_FLOOD_EKCH in got


def test_list_filters(hclient):
    assert ids(hclient.get("/v1/hazards?country=pt")) == {H_FIRE_LPFR, H_BURNT_LPFR, H_FLOOD_PT}
    assert ids(hclient.get("/v1/hazards?bbox=-9,36,-7,38")) == {H_FIRE_LPFR, H_BURNT_LPFR}
    # since compares with ref_at (latest activity): H_BURNT_LPFR was observed 1 h ago but is 10 days old
    since = "2026-11-27T10:00:00Z"
    assert ids(hclient.get(f"/v1/hazards?since={since}")) == {H_FIRE_LPFR, H_INSIDE_EKCH, H_FIRE_ES}
    assert ids(hclient.get("/v1/hazards?since=2026-11-01T00:00:00")) == ALL_IDS - {H_FLOOD_PT}  # naive = UTC
    near_and_bbox = hclient.get(f"/v1/hazards?near={LPFR[0]},{LPFR[1]}&radius_km=500&bbox=-9,36,-7,38")
    assert ids(near_and_bbox) == {H_FIRE_LPFR, H_BURNT_LPFR}
    assert ids(hclient.get(f"/v1/hazards?near={LPFR[0]},{LPFR[1]}&radius_km=100&bbox=12,55,13,56")) == set()


def test_list_pagination(hclient):
    seen, cursor = [], None
    for _ in range(10):
        r = hclient.get("/v1/hazards?limit=3" + (f"&cursor={cursor}" if cursor else ""))
        body = r.json()
        assert len(body["items"]) <= 3
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 7 and set(seen) == ALL_IDS


def test_list_param_errors(hclient):
    r = hclient.get("/v1/hazards?foo=1")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_parameter"
    for q in ("kind=fire", "status=old", "near=abc", "near=200,10", "bbox=1,2,3", "bbox=1,1,1,2"):
        r = hclient.get(f"/v1/hazards?{q}")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_parameter", q
    for q in ("radius_km=0", "radius_km=501", "limit=0", "limit=501", "since=abc"):
        r = hclient.get(f"/v1/hazards?{q}")
        assert r.status_code == 422 and not (isinstance(r.json()["detail"], dict) and "code" in r.json()["detail"]), q
    r = hclient.get("/v1/hazards?cursor=garbage")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_cursor"


def test_get_hazard_with_geometry_and_404(hclient):
    r = hclient.get(f"/v1/hazards/{H_FIRE_LPFR}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == H_FIRE_LPFR and body["geometry"]["type"] == "Polygon" and body["distance_km"] is None
    assert body["status"] == "active" and body["source"]["name"] == "EFFIS"
    r = hclient.get("/v1/hazards/nope")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "hazard_not_found"
    r = hclient.get(f"/v1/hazards/{H_FIRE_LPFR}?limit=1")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_parameter"


def test_geojson_route_not_captured_by_id(hclient):
    body = hclient.get("/v1/hazards/geojson").json()
    assert body["type"] == "FeatureCollection" and body["truncated"] is False and len(body["features"]) == 7
    for f in body["features"]:
        assert f["type"] == "Feature" and f["id"] and f["geometry"] is not None
        assert f["properties"]["kind"] and "geometry" not in f["properties"] and "distance_km" in f["properties"]
    assert {f["properties"]["kind"] for f in hclient.get("/v1/hazards/geojson?kind=flood").json()["features"]} == {"flood"}
    for q in ("cursor=x", "geometry=true"):
        r = hclient.get(f"/v1/hazards/geojson?{q}")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_parameter"
    two = hclient.get("/v1/hazards/geojson?limit=2").json()
    assert two["truncated"] is True and len(two["features"]) == 2
    near = hclient.get(f"/v1/hazards/geojson?near={EKCH[0]},{EKCH[1]}").json()["features"]
    assert near[0]["id"] == H_INSIDE_EKCH and near[0]["properties"]["distance_km"] == 0.0


def test_context_has_hazards(hclient):
    lp = make_event(lon=LPFR[0], lat=LPFR[1], airfield="LPFR")
    ek = make_event()
    hclient.app_.state.event_store.append([lp, ek])
    body = hclient.get(f"/v1/events/{lp.id}/context").json()
    assert [h["id"] for h in body["hazards"]] == [H_FIRE_LPFR, H_BURNT_LPFR]
    assert [h["status"] for h in body["hazards"]] == ["active", "recent"]
    assert all(h["distance_km"] <= 50 and h["geometry"] is None for h in body["hazards"])
    body = hclient.get(f"/v1/events/{ek.id}/context").json()
    assert [h["id"] for h in body["hazards"]] == [H_INSIDE_EKCH, H_FLOOD_EKCH]
    assert body["hazards"][0]["distance_km"] == 0.0
    small = hclient.get(f"/v1/events/{ek.id}/context?radius_km=5").json()
    assert small["radius_km"] == 5.0 and [h["id"] for h in small["hazards"]] == [H_INSIDE_EKCH, H_FLOOD_EKCH]
    assert sum(len(v) for v in small["responders"].values()) < sum(len(v) for v in body["responders"].values())


def test_context_hazards_cap_and_far_active_kept(build_app, tmp_path):
    recs = [make_hazard(id=f"gdacs-fl-{i}", kind="flood", name=f"near {i}", geometry=square_polygon(EKCH[0] + 0.01 * i, EKCH[1] + 0.05),
                        ref_at=FIXED_NOW - timedelta(days=5 + i), is_current=False) for i in range(11)]
    recs.append(make_hazard(id="gdacs-wf-far", kind="wildfire", name="far active",
                            geometry=square_polygon(EKCH[0], EKCH[1] + 0.445, 0.01), ref_at=ACTIVE, is_current=True))
    app = build_app(hazard_store=build_store(tmp_path, recs), facility_store=build_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    with TestClient(app, headers=KEY) as c:
        hz = c.get(f"/v1/events/{ev.id}/context").json()["hazards"]
    assert len(hz) == 10 and hz[0]["id"] == "gdacs-wf-far" and hz[0]["status"] == "active"
    assert 45 < hz[0]["distance_km"] <= 50


def test_empty_store(build_app, tmp_path):
    app = build_app(hazard_store=empty_store(tmp_path), facility_store=build_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    with TestClient(app, headers=KEY) as c:
        assert c.get("/v1/hazards").json() == {"items": [], "next_cursor": None}
        g = c.get("/v1/hazards/geojson")
        assert g.status_code == 200 and g.json()["features"] == [] and g.json()["truncated"] is False
        ctx = c.get(f"/v1/events/{ev.id}/context")
        assert ctx.status_code == 200 and ctx.json()["hazards"] == []
        assert c.get("/v1/hazards/x").status_code == 404


def test_reload_on_change(build_app, tmp_path):
    store = build_store(tmp_path, [hazards()[0]])
    app = build_app(hazard_store=store)
    with TestClient(app, headers=KEY) as c:
        assert ids(c.get("/v1/hazards")) == {H_FIRE_LPFR}
        write_hazards_parquet(tmp_path / "hazards.parquet", hazards()[:5])
        assert len(c.get("/v1/hazards").json()["items"]) == 5
