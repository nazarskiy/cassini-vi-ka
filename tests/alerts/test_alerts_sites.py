"""Sites proxy routes and the overview merge, with respx standing in for the layer."""

import hashlib
import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.layer_client import LayerClient, LayerRejected
from alertsapp.models import RuleCreate
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_vessel_event

KEY = "private-layer-api-key"
AIRFIELD = {"icao": "EKCH", "name": "Copenhagen", "point": [12.656, 55.618], "h3": "871f05a8dffffff",
            "radius_nm": 40, "added_at": "2026-11-28T08:00:00Z", "source": "seed"}
PORT = {"locode": "FIHEL", "name": "Helsinki", "point": [24.95, 60.16], "h3": "871126b2affffff",
        "radius_nm": 12, "added_at": "2026-11-28T08:00:00Z", "source": "seed"}
STATUS = {
    "generated_at": "2026-11-28T14:02:11Z",
    "feeds": [{"name": "adsb.fi", "domain": "air", "last_ok_at": "2026-11-28T14:02:05Z", "last_error": None}],
    "airfields": [
        {"icao": "EKCH", "name": "Copenhagen", "last_poll_at": "2026-11-28T14:02:03Z", "aircraft_now": 31,
         "movements_last_hour": 22, "expected_movements": 24.5, "ratio": 0.9, "baseline_status": "ok", "events_24h": 0},
        {"icao": "ZZZZ", "name": "Ghost"}],
    "ports": [{"locode": "FIHEL", "name": "Helsinki", "vessels_now": 14, "underway": 5, "at_anchor": 2, "moored": 7,
               "watchlisted_now": [{"mmsi": "273123456", "name": "EXAMPLE TANKER", "risk": "sanction"}], "events_24h": 1}],
}


def make_app(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    return settings, create_app(settings, start_sync=False)


def test_overview_merges_sites_and_status(tmp_path):
    settings, app = make_app(tmp_path)
    other = {**AIRFIELD, "icao": "EKBI", "name": "Billund"}
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/airfields").mock(return_value=httpx.Response(200, json=[AIRFIELD, other]))
        router.get("/v1/ports").mock(return_value=httpx.Response(200, json=[PORT]))
        router.get("/v1/status").mock(return_value=httpx.Response(200, json=STATUS))
        with TestClient(app) as client:
            body = client.get("/api/sites/overview").json()
    assert body["generated_at"] == "2026-11-28T14:02:11Z" and body["status_error"] is None
    assert [a["icao"] for a in body["airfields"]] == ["EKBI", "EKCH"]
    assert body["airfields"][0]["status"] is None
    assert body["airfields"][1]["status"]["aircraft_now"] == 31
    assert body["ports"][0]["status"]["watchlisted_now"][0]["name"] == "EXAMPLE TANKER"
    assert body["feeds"][0]["name"] == "adsb.fi"
    assert "ZZZZ" not in json.dumps(body)


@pytest.mark.parametrize("status_response", [httpx.Response(503), httpx.Response(404, json={"detail": "Not Found"})])
def test_overview_status_failure_still_returns_sites(tmp_path, status_response):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/airfields").mock(return_value=httpx.Response(200, json=[AIRFIELD]))
        router.get("/v1/ports").mock(return_value=httpx.Response(200, json=[PORT]))
        router.get("/v1/status").mock(return_value=status_response)
        with TestClient(app) as client:
            response = client.get("/api/sites/overview")
    body = response.json()
    assert response.status_code == 200 and body["status_error"]
    assert body["feeds"] == []
    assert [s["status"] for s in body["airfields"] + body["ports"]] == [None, None]
    assert body["airfields"][0]["icao"] == "EKCH"


def test_overview_sites_down_is_502(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/airfields").mock(return_value=httpx.Response(503))
        router.get("/v1/ports").mock(return_value=httpx.Response(200, json=[PORT]))
        router.get("/v1/status").mock(return_value=httpx.Response(200, json=STATUS))
        with TestClient(app) as client:
            response = client.get("/api/sites/overview")
    assert response.status_code == 502 and response.json()["detail"]["code"] == "layer_unavailable"


def test_catalog_passthrough_and_params(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.get("/v1/ports/catalog").mock(return_value=httpx.Response(200, json=[
            {"locode": "FIHEL", "name": "Helsinki", "country": "FI", "point": [24.95, 60.16]}]))
        with TestClient(app) as client:
            ok = client.get("/api/sites/catalog/ports?q=hel&limit=8")
            assert ok.status_code == 200 and ok.json()[0]["locode"] == "FIHEL"
            params = dict(route.calls.last.request.url.params)
            assert params["q"] == "hel" and params["limit"] == "8"
            assert route.calls.last.request.headers["X-API-Key"] == KEY
            calls = route.call_count
            assert client.get("/api/sites/catalog/ports?q=hel&limit=0").status_code == 422
            assert client.get("/api/sites/catalog/ports?limit=51").status_code == 422
            bad = client.get("/api/sites/catalog/ships?q=hel")
            assert bad.status_code == 404 and bad.json()["detail"]["code"] == "unknown_site_kind"
            assert route.call_count == calls


def test_add_airfield_catalog_forwards_only_icao(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.post("/v1/airfields").mock(return_value=httpx.Response(201, json={**AIRFIELD, "icao": "EFHK"}))
        with TestClient(app) as client:
            response = client.post("/api/sites/airfields", json={"icao": "efhk"})
    assert response.status_code == 201 and response.json()["icao"] == "EFHK"
    assert json.loads(route.calls.last.request.content) == {"icao": "EFHK"}
    assert route.calls.last.request.headers["X-API-Key"] == KEY


def test_add_custom_port_forwards_point_and_radius(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.post("/v1/ports").mock(return_value=httpx.Response(201, json={**PORT, "locode": "FIKTK"}))
        with TestClient(app) as client:
            response = client.post("/api/sites/ports", json={
                "locode": "fiktk", "name": "Kotka", "point": [26.95, 60.46], "radius_nm": 10})
    assert response.status_code == 201
    assert json.loads(route.calls.last.request.content) == {
        "locode": "FIKTK", "name": "Kotka", "point": [26.95, 60.46], "radius_nm": 10.0}


@pytest.mark.parametrize("kind,body", [
    ("airfields", {"icao": "EK1H"}),
    ("airfields", {"icao": "EKCH", "name": "x"}),
    ("airfields", {"icao": "EKCH", "name": "x", "point": [181, 10]}),
    ("airfields", {"icao": "EKCH", "extra": 1}),
    ("airfields", {"icao": "EKCH", "name": "x", "point": [1, 2], "radius_nm": 0}),
    ("ports", {"locode": "FI"}),
    ("ports", {"locode": "FIHEL", "point": [1, 2]}),
])
def test_add_validation(tmp_path, kind, body):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        route = router.post(url__regex=r".*/v1/(airfields|ports)").mock(return_value=httpx.Response(201, json={}))
        with TestClient(app) as client:
            assert client.post(f"/api/sites/{kind}", json=body).status_code == 422
        assert route.call_count == 0


@pytest.mark.asyncio
async def test_layer_native_422_list_detail(tmp_path):
    settings, app = make_app(tmp_path)
    native = {"detail": [{"loc": ["body", "icao"], "msg": "String should match pattern", "type": "string_pattern_mismatch"}]}
    with respx.mock(base_url=settings.layer_url) as router:
        router.post("/v1/airfields").mock(return_value=httpx.Response(422, json=native))
        client = LayerClient(settings.layer_url, KEY)
        with pytest.raises(LayerRejected) as caught:
            await client.add_site("airfields", {"icao": "EKCH"})
        assert caught.value.message == "String should match pattern" and caught.value.code is None
        await client.aclose()
        with TestClient(app) as http:
            response = http.post("/api/sites/airfields", json={"icao": "EKCH"})
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "layer_rejected", "message": "String should match pattern"}


@pytest.mark.parametrize("status,code,message", [
    (409, "airfield_exists", "EKCH is already monitored"),
    (422, "site_cap_reached", "cap reached (25 airfields)"),
    (404, "airfield_not_in_catalog", "not in catalog"),
])
def test_add_conflict_cap_and_not_in_catalog_codes(tmp_path, status, code, message):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        router.post("/v1/airfields").mock(return_value=httpx.Response(status, json={"detail": {"code": code, "message": message}}))
        with TestClient(app) as client:
            response = client.post("/api/sites/airfields", json={"icao": "EKCH"})
    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "message": message}


def test_other_layer_4xx_becomes_502_and_down_is_502(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.post("/v1/ports").mock(return_value=httpx.Response(401, json={"detail": "bad key"}))
        with TestClient(app) as client:
            assert client.post("/api/sites/ports", json={"locode": "FIHEL"}).json()["detail"]["code"] == "layer_rejected"
            route.mock(return_value=httpx.Response(503))
            response = client.post("/api/sites/ports", json={"locode": "FIHEL"})
    assert response.status_code == 502 and response.json()["detail"]["code"] == "layer_unavailable"


def test_delete_site_204_and_not_found_and_bad_ident(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        ok = router.delete("/v1/ports/FIHEL").mock(return_value=httpx.Response(204))
        missing = router.delete("/v1/airfields/EKCH").mock(return_value=httpx.Response(
            404, json={"detail": {"code": "airfield_not_found", "message": "no such airfield"}}))
        with TestClient(app) as client:
            assert client.delete("/api/sites/ports/fihel").status_code == 204
            assert ok.call_count == 1
            gone = client.delete("/api/sites/airfields/EKCH")
            assert gone.status_code == 404 and gone.json()["detail"]["code"] == "airfield_not_found"
            for bad in ("..%2fx", "%2e%2e", "EK1H", "x"):
                response = client.delete(f"/api/sites/airfields/{bad}")
                assert response.status_code in (404, 405)
            assert client.delete("/api/sites/ships/EKCH").status_code == 404
            assert client.delete("/api/sites/airfields/FIHEL").status_code == 404
        assert ok.call_count == 1 and missing.call_count == 1


def test_api_key_never_in_responses(tmp_path):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/airfields").mock(return_value=httpx.Response(200, json=[AIRFIELD]))
        router.get("/v1/ports").mock(return_value=httpx.Response(200, json=[PORT]))
        router.get("/v1/status").mock(return_value=httpx.Response(200, json=STATUS))
        router.post("/v1/airfields").mock(return_value=httpx.Response(409, json={"detail": {"code": "airfield_exists", "message": "x"}}))
        with TestClient(app) as client:
            for response in (client.get("/api/sites/overview"), client.post("/api/sites/airfields", json={"icao": "EKCH"})):
                assert KEY not in response.text and KEY not in str(response.headers)


def test_evidence_proxy_serves_watchlist_hit_json(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    app = create_app(settings, start_sync=False)
    hit = json.dumps({"mmsi": "273123456", "match_kind": "mmsi+imo", "matches": []}).encode()
    event = make_vessel_event(evidence=[{"id": "ev2", "kind": "watchlist_hit", "sha256": hashlib.sha256(hit).hexdigest()}])
    app.state.rules.create(RuleCreate(name="all"))
    app.state.engine.handle_event(event, source="webhook")
    alert_id = app.state.alerts.list()[0][0].id
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.get(f"/v1/events/{event['id']}/evidence/ev2").mock(
            return_value=httpx.Response(200, content=hit, headers={"content-type": "application/json"}))
        with TestClient(app) as client:
            good = client.get(f"/api/alerts/{alert_id}/evidence/ev2")
            assert good.status_code == 200 and good.content == hit
            assert good.headers["X-Sha256"] == hashlib.sha256(hit).hexdigest()
            assert good.headers["content-type"].startswith("application/json")
            route.mock(return_value=httpx.Response(200, content=b"{}", headers={"content-type": "application/json"}))
            bad = client.get(f"/api/alerts/{alert_id}/evidence/ev2")
            assert bad.status_code == 502 and bad.json()["detail"]["code"] == "evidence_integrity_error"
