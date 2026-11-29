"""Hazards proxy route and context pass-through (T37b), with respx standing in for the layer."""

from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.models import RuleCreate
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_event

KEY = "private-layer-api-key"
STATIC = Path(__file__).resolve().parents[2] / "src" / "alertsapp" / "static"
FEATURE = {
    "type": "Feature", "id": "effis-ba-1",
    "geometry": {"type": "Polygon", "coordinates": [[[-8.1, 40.2], [-8.0, 40.2], [-8.0, 40.3], [-8.1, 40.2]]]},
    "properties": {"id": "effis-ba-1", "kind": "burnt_area", "status": "recent", "name": "Pampilhosa",
                   "source": {"name": "EFFIS"}},
}
FC = {"type": "FeatureCollection", "truncated": False, "features": [FEATURE]}


def make_app(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    return settings, create_app(settings, start_sync=False)


def call(tmp_path, path, upstream=None, **mock):
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        if "side_effect" in mock:
            route = router.get("/v1/hazards/geojson").mock(side_effect=mock["side_effect"])
        else:
            route = router.get("/v1/hazards/geojson").mock(return_value=upstream or httpx.Response(200, json=FC))
        with TestClient(app) as client:
            response = client.get(path)
    return response, route


def code(response):
    return response.json()["detail"]["code"]


def many(n, **extra):
    feats = [{**FEATURE, "id": f"h{i}", "properties": {**FEATURE["properties"], "id": f"h{i}"}} for i in range(n)]
    return {"type": "FeatureCollection", "features": feats, **extra}


def test_hazards_proxy_forwards_filters_and_key(tmp_path):
    response, route = call(tmp_path, "/api/hazards/geojson?kind=wildfire&kind=flood&status=active&status=recent&limit=100")
    assert response.status_code == 200 and response.json() == FC
    assert response.headers["Cache-Control"] == "no-store"
    req = route.calls[0].request
    assert req.headers["X-API-Key"] == KEY
    assert req.url.params.get_list("kind") == ["wildfire", "flood"]
    assert req.url.params.get_list("status") == ["active", "recent"]
    assert req.url.params["limit"] == "100"


def test_default_limit_500(tmp_path):
    _, route = call(tmp_path, "/api/hazards/geojson")
    params = route.calls[0].request.url.params
    assert params["limit"] == "500" and "kind" not in params and "status" not in params


@pytest.mark.parametrize("kind", ["lava", "Wildfire", "wildfire,flood"])
def test_invalid_kind_422(tmp_path, kind):
    response, route = call(tmp_path, f"/api/hazards/geojson?kind={kind}")
    assert response.status_code == 422 and code(response) == "invalid_kind" and route.call_count == 0


@pytest.mark.parametrize("status", ["old", "Active", "active,recent"])
def test_invalid_status_422(tmp_path, status):
    response, route = call(tmp_path, f"/api/hazards/geojson?status={status}")
    assert response.status_code == 422 and code(response) == "invalid_status" and route.call_count == 0


@pytest.mark.parametrize("limit", ["0", "501"])
def test_limit_out_of_range_422(tmp_path, limit):
    response, route = call(tmp_path, f"/api/hazards/geojson?limit={limit}")
    assert response.status_code == 422 and route.call_count == 0


def test_kinds_deduplicated(tmp_path):
    _, route = call(tmp_path, "/api/hazards/geojson?kind=flood&kind=flood&status=active&status=active")
    params = route.calls[0].request.url.params
    assert params.get_list("kind") == ["flood"] and params.get_list("status") == ["active"]


def test_unknown_params_not_forwarded(tmp_path):
    _, route = call(tmp_path, "/api/hazards/geojson?bbox=1,2,3,4&near=1,2&foo=1")
    assert set(route.calls[0].request.url.params.keys()) == {"limit"}


def test_layer_404_hazards_unsupported(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(404, json={"detail": "Not Found"}))
    assert response.status_code == 502 and code(response) == "hazards_unsupported"


@pytest.mark.parametrize("status", [422, 401])
def test_layer_rejected(tmp_path, status):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(status, json={"detail": "x"}))
    assert response.status_code == 502 and code(response) == "layer_rejected"


def test_layer_500_unavailable(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(500, text="boom"))
    assert response.status_code == 502 and code(response) == "layer_unavailable"


def test_layer_down_unavailable(tmp_path):
    def boom(request):
        raise httpx.ConnectError("down")
    response, _ = call(tmp_path, "/api/hazards/geojson", side_effect=boom)
    assert response.status_code == 502 and code(response) == "layer_unavailable"


@pytest.mark.parametrize("body", [{"items": []}, [], {"type": "Feature", "features": []}, {"type": "FeatureCollection"},
                                  {"type": "FeatureCollection", "features": {}}])
def test_bad_body_502(tmp_path, body):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(200, json=body))
    assert response.status_code == 502 and code(response) == "layer_bad_response"


def test_empty_feature_collection_200(tmp_path):
    body = {"type": "FeatureCollection", "truncated": False, "features": []}
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(200, json=body))
    assert response.status_code == 200 and response.json() == body


def test_features_capped_at_500_sets_truncated(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(200, json=many(600, truncated=False)))
    body = response.json()
    assert len(body["features"]) == 500 and body["truncated"] is True


def test_truncated_passthrough(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(200, json=many(3, truncated=True)))
    body = response.json()
    assert len(body["features"]) == 3 and body["truncated"] is True


def test_missing_truncated_becomes_false(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson", httpx.Response(200, json=many(2)))
    assert response.json()["truncated"] is False


def test_api_key_not_in_response(tmp_path):
    response, _ = call(tmp_path, "/api/hazards/geojson")
    assert KEY not in response.text and KEY not in str(dict(response.headers))


def test_context_passes_hazards_through(tmp_path):
    settings, app = make_app(tmp_path)
    app.state.rules.create(RuleCreate(name="EKCH"))
    event = make_event()
    app.state.engine.handle_event(event, source="webhook")
    alert_id = app.state.alerts.list()[0][0].id
    context = {"event_id": event["id"], "point": [12.65, 55.62], "radius_km": 25,
               "responders": {"hospital": [], "police": [], "fire_station": []},
               "hazards": [{"id": "gdacs-wf-1", "kind": "wildfire", "status": "active", "name": "Wildfire PRT",
                            "severity": "high", "area_ha": None, "distance_km": 3.4, "source": {"name": "GDACS"},
                            "geometry": None}]}
    with respx.mock(base_url=settings.layer_url) as router:
        router.get(f"/v1/events/{event['id']}/context").mock(return_value=httpx.Response(200, json=context))
        with TestClient(app) as client:
            response = client.get(f"/api/alerts/{alert_id}/context")
    assert response.status_code == 200 and response.json() == context


def test_ui_assets_reference_hazards():
    board = (STATIC / "board.js").read_text()
    helpers = (STATIC / "board-helpers.js").read_text()
    app_js = (STATIC / "app.js").read_text()
    assert "boardHazards" in board and "hazPane" in board
    assert "/api/hazards/geojson" in helpers
    assert "Nearby hazards" in app_js
