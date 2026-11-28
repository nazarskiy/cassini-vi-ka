"""REST facilities routes and event context (T29)."""

import pytest
from fastapi.testclient import TestClient

from facilities_fixture import (
    EKCH, FIRE_EKCH, HOSP_CZ, HOSP_EM_A, HOSP_EM_B, HOSP_NEAR_NONEM, POLICE_EKCH, build_store, empty_store,
    facilities,
)
from seclayer.facilities.testing import write_facilities_parquet
from seclayer.testing import make_event

API_KEY = "test-key-0123456789"
KEY = {"X-API-Key": API_KEY}


@pytest.fixture
def store(tmp_path):
    return build_store(tmp_path)


@pytest.fixture
def fclient(build_app, store):
    app = build_app(facility_store=store)
    with TestClient(app, headers=KEY, raise_server_exceptions=False) as c:
        c.app_ = app
        yield c


def ids(r):
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


def test_facilities_requires_api_key(build_app, store):
    c = TestClient(build_app(facility_store=store), raise_server_exceptions=False)
    for path in ("/v1/facilities", "/v1/facilities/coverage", f"/v1/facilities/{HOSP_CZ}", "/v1/events/evt_x/context"):
        assert c.get(path).status_code == 401


def test_list_no_filter_returns_all_default_limit(fclient):
    body = fclient.get("/v1/facilities").json()
    assert len(body["items"]) == 8 and body["next_cursor"] is None
    assert all(i["distance_km"] is None for i in body["items"])


def test_list_kind_repeat_and_comma(fclient):
    a = ids(fclient.get("/v1/facilities?kind=hospital&kind=police"))
    b = ids(fclient.get("/v1/facilities?kind=hospital,police"))
    assert a == b and len(a) == 6
    assert a == ids(fclient.get("/v1/facilities?kind=Hospital,POLICE"))


def test_list_near_sorted_with_distance(fclient):
    items = fclient.get("/v1/facilities?near=12.656,55.618&radius_km=10").json()["items"]
    d = [i["distance_km"] for i in items]
    assert items and d == sorted(d) and all(isinstance(x, float) and x <= 10 for x in d)
    got = {i["id"] for i in items}
    assert HOSP_CZ not in got and HOSP_EM_B not in got  # Roskilde is > 10 km away


def test_list_flat_shape(fclient):
    item = fclient.get(f"/v1/facilities?kind=hospital&limit=1").json()["items"][0]
    keys = set(facilities()[0].model_dump(mode="json")) | {"distance_km"}
    assert set(item) == keys and "facility" not in item


def test_list_filters(fclient):
    assert ids(fclient.get("/v1/facilities?country=cz")) == {HOSP_CZ}
    assert ids(fclient.get("/v1/facilities?speciality=trauma")) == {HOSP_EM_A, HOSP_CZ}
    assert ids(fclient.get("/v1/facilities?emergency=true")) == {HOSP_EM_A, HOSP_EM_B, HOSP_CZ}
    assert ids(fclient.get("/v1/facilities?emergency=false")) == {HOSP_NEAR_NONEM}
    assert ids(fclient.get("/v1/facilities?q=NEMOCNICE")) == {HOSP_CZ}
    assert ids(fclient.get("/v1/facilities?bbox=14,50,15,51")) == {HOSP_CZ}
    assert ids(fclient.get("/v1/facilities?near=12.656,55.618&radius_km=100&bbox=12,55,12.69,56&kind=hospital")) == {
        HOSP_NEAR_NONEM}


def test_list_pagination(fclient):
    seen, cursor = [], None
    for _ in range(10):
        url = "/v1/facilities?limit=3" + (f"&cursor={cursor}" if cursor else "")
        body = fclient.get(url).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 8 == len(set(seen))


@pytest.mark.parametrize("q", ["kind=hospitall", "near=abc", "near=200,10", "near=14,NaN", "bbox=1,2,3", "bbox=1,1,1,2"])
def test_list_custom_422(fclient, q):
    r = fclient.get(f"/v1/facilities?{q}")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_parameter"


@pytest.mark.parametrize("q", ["radius_km=0", "radius_km=101", "limit=0", "limit=501", "emergency=maybe"])
def test_list_native_422(fclient, q):
    r = fclient.get(f"/v1/facilities?{q}")
    assert r.status_code == 422 and not isinstance(r.json()["detail"], dict)  # native list-style detail, no code


def test_list_param_errors(fclient):
    r = fclient.get("/v1/facilities?foo=1")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_parameter"
    r = fclient.get("/v1/facilities?cursor=garbage")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_cursor"
    assert fclient.get("/v1/facilities?near=14.26%2C%2050.10").status_code == 200


def test_get_facility_rejects_params(fclient):
    r = fclient.get(f"/v1/facilities/{HOSP_CZ}?limit=1")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_parameter"


def test_get_facility_and_404(fclient):
    r = fclient.get(f"/v1/facilities/{HOSP_CZ}")
    assert r.status_code == 200 and r.json()["name"] == "Nemocnice Na Homolce" and r.json()["distance_km"] is None
    r = fclient.get("/v1/facilities/osm-way-999")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "facility_not_found"


def test_coverage_route_not_captured_by_id(fclient):
    r = fclient.get("/v1/facilities/coverage")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 8
    assert body["counts"] == {"hospital": {"DK": 3, "CZ": 1}, "police": {"DK": 1, "FI": 1},
                              "fire_station": {"DK": 1, "FI": 1}}
    assert fclient.get("/v1/facilities/coverage?x=1").status_code == 422


def _seed_event(client):
    ev = make_event()
    client.app_.state.event_store.append([ev])
    return ev


def test_context_ok(fclient):
    ev = _seed_event(fclient)
    r = fclient.get(f"/v1/events/{ev.id}/context")
    assert r.status_code == 200
    body = r.json()
    assert body["event_id"] == ev.id and body["point"] == [EKCH[0], EKCH[1]] and body["radius_km"] == 25.0
    assert set(body["responders"]) == {"hospital", "police", "fire_station"}
    hosp = body["responders"]["hospital"]
    assert len(hosp) == 3 and hosp[-1]["id"] == HOSP_NEAR_NONEM  # non-emergency last
    assert [h["emergency"] for h in hosp] == [True, True, False]
    assert all(f["distance_km"] <= 25 for v in body["responders"].values() for f in v)
    assert [f["id"] for f in body["responders"]["police"]] == [POLICE_EKCH]
    assert [f["id"] for f in body["responders"]["fire_station"]] == [FIRE_EKCH]


def test_context_radius_param(fclient):
    ev = _seed_event(fclient)
    small = fclient.get(f"/v1/events/{ev.id}/context?radius_km=3").json()
    assert small["radius_km"] == 3.0
    assert [h["id"] for h in small["responders"]["hospital"]] == [HOSP_NEAR_NONEM]
    assert fclient.get(f"/v1/events/{ev.id}/context?radius_km=101").status_code == 422
    assert fclient.get(f"/v1/events/{ev.id}/context?foo=1").status_code == 422


def test_context_unknown_event_404(fclient):
    r = fclient.get("/v1/events/evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC/context")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "event_not_found"


def test_empty_store(build_app, tmp_path):
    app = build_app(facility_store=empty_store(tmp_path))
    with TestClient(app, headers=KEY) as c:
        assert c.get("/v1/facilities").json() == {"items": [], "next_cursor": None}
        cov = c.get("/v1/facilities/coverage").json()
        assert cov == {"retrieved_at": None, "regions": [], "counts": {}, "total": 0}
        ev = make_event()
        app.state.event_store.append([ev])
        r = c.get(f"/v1/events/{ev.id}/context")
        assert r.status_code == 200 and r.json()["responders"] == {"hospital": [], "police": [], "fire_station": []}


def test_reload_on_change(build_app, tmp_path):
    store = build_store(tmp_path)
    app = build_app(facility_store=store)
    with TestClient(app, headers=KEY) as c:
        assert len(c.get("/v1/facilities").json()["items"]) == 8
        write_facilities_parquet(tmp_path / "facilities.parquet", facilities()[:2])
        assert len(c.get("/v1/facilities").json()["items"]) == 2
