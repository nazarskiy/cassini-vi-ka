"""Context and facilities proxy routes (T30), with respx standing in for the layer."""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.layer_client import LayerClient
from alertsapp.models import RuleCreate
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_event

KEY = "private-layer-api-key"
BBOX = "14.1,50.02,14.5,50.18"
CONTEXT = {
    "event_id": "evt_X", "point": [14.26, 50.1008], "radius_km": 25,
    "responders": {"hospital": [{"id": "osm-way-1", "kind": "hospital", "name": "Nemocnice Na Bulovce",
                                 "point": [14.47, 50.12], "emergency": True, "distance_km": 14.2}],
                   "police": [], "fire_station": []},
}
ITEM = {"id": "osm-way-1", "kind": "hospital", "name": "H", "point": [14.3, 50.1]}


def make_app(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    app = create_app(settings, start_sync=False)
    app.state.rules.create(RuleCreate(name="EKCH"))
    event = make_event()
    app.state.engine.handle_event(event, source="webhook")
    return settings, app, app.state.alerts.list()[0][0].id, event["id"]


def run(tmp_path, setup, path):
    settings, app, alert_id, event_id = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        route = setup(router, event_id)
        with TestClient(app) as client:
            response = client.get(path.format(alert=alert_id))
    return response, route


def code(response):
    return response.json()["detail"]["code"]


def test_context_proxy_uses_stored_event_id(tmp_path):
    def setup(router, event_id):
        return router.get(f"/v1/events/{event_id}/context").mock(return_value=httpx.Response(200, json=CONTEXT))
    response, route = run(tmp_path, setup, "/api/alerts/{alert}/context")
    assert response.status_code == 200 and response.json() == CONTEXT
    assert route.call_count == 1 and route.calls[0].request.headers["X-API-Key"] == KEY


@pytest.mark.parametrize("bad", ["alr_01JD0000000000000000000000", "nope", "alr_x"])
def test_context_unknown_alert_404(tmp_path, bad):
    settings, app, _, _ = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        route = router.route().mock(return_value=httpx.Response(200, json=CONTEXT))
        with TestClient(app) as client:
            response = client.get(f"/api/alerts/{bad}/context")
    assert response.status_code == 404 and code(response) == "alert_not_found"
    assert route.call_count == 0


@pytest.mark.parametrize("bad", ["alr_x/../../v1/health", "..%2F..%2Fx", "%2e%2e/x"])
def test_context_path_not_client_controlled(tmp_path, bad):
    settings, app, _, _ = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        route = router.route().mock(return_value=httpx.Response(200, json=CONTEXT))
        with TestClient(app) as client:
            client.get(f"/api/alerts/{bad}/context")
    assert route.call_count == 0


@pytest.mark.asyncio
async def test_event_id_is_quoted_in_layer_path():
    with respx.mock(base_url="http://layer.test") as router:
        route = router.get(url__regex=r".*/context$").mock(return_value=httpx.Response(200, json={}))
        client = LayerClient("http://layer.test", KEY)
        await client.event_context("evt_a/b?c#d")
        await client.aclose()
    assert route.calls[0].request.url.raw_path.decode() == "/v1/events/evt_a%2Fb%3Fc%23d/context"


def test_context_layer_404_is_context_not_found(tmp_path):
    def setup(router, event_id):
        return router.get(f"/v1/events/{event_id}/context").mock(return_value=httpx.Response(404, json={"detail": {"code": "x"}}))
    response, _ = run(tmp_path, setup, "/api/alerts/{alert}/context")
    assert response.status_code == 404 and code(response) == "context_not_found"
    assert KEY not in response.text


@pytest.mark.parametrize("result,status,expected", [
    (httpx.Response(422, json={"detail": "bad"}), 502, "layer_rejected"),
    (httpx.Response(500), 502, "layer_unavailable"),
    (httpx.ConnectError("boom"), 502, "layer_unavailable"),
])
def test_context_layer_422_and_5xx_and_transport_error(tmp_path, result, status, expected):
    def setup(router, event_id):
        route = router.get(f"/v1/events/{event_id}/context")
        return route.mock(side_effect=result) if isinstance(result, Exception) else route.mock(return_value=result)
    response, _ = run(tmp_path, setup, "/api/alerts/{alert}/context")
    assert response.status_code == status and code(response) == expected
    assert KEY not in response.text


def test_context_empty_responders_passthrough(tmp_path):
    body = {"responders": {"hospital": [], "police": [], "fire_station": []}}
    def setup(router, event_id):
        return router.get(f"/v1/events/{event_id}/context").mock(return_value=httpx.Response(200, json=body))
    response, _ = run(tmp_path, setup, "/api/alerts/{alert}/context")
    assert response.status_code == 200 and response.json() == body


def test_context_bad_layer_body_502(tmp_path):
    def setup(router, event_id):
        return router.get(f"/v1/events/{event_id}/context").mock(return_value=httpx.Response(200, json=[1]))
    response, _ = run(tmp_path, setup, "/api/alerts/{alert}/context")
    assert response.status_code == 502 and code(response) == "layer_bad_response"


def fac(tmp_path, query, result=None):
    settings, app, _, _ = make_app(tmp_path)
    result = result if result is not None else httpx.Response(200, json={"items": [ITEM], "next_cursor": None})
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        route = router.get("/v1/facilities")
        route.mock(side_effect=result) if isinstance(result, Exception) else route.mock(return_value=result)
        with TestClient(app) as client:
            response = client.get(f"/api/facilities?{query}")
    return response, route


def test_facilities_proxy_forwards_validated_params(tmp_path):
    body = {"items": [ITEM], "next_cursor": "abc"}
    response, route = fac(tmp_path, f"bbox={BBOX}&kind=hospital&kind=police&limit=300", httpx.Response(200, json=body))
    assert response.status_code == 200 and response.json() == body
    params = route.calls[0].request.url.params
    assert params["bbox"].split(",") and [float(x) for x in params["bbox"].split(",")] == [14.1, 50.02, 14.5, 50.18]
    assert params.get_list("kind") == ["hospital", "police"] and params["limit"] == "300"
    assert route.calls[0].request.headers["X-API-Key"] == KEY


def test_facilities_defaults(tmp_path):
    _, route = fac(tmp_path, f"bbox={BBOX}")
    params = route.calls[0].request.url.params
    assert params["limit"] == "500" and "kind" not in params


def test_facilities_drops_unknown_params(tmp_path):
    _, route = fac(tmp_path, f"bbox={BBOX}&q=x&near=1,2&cursor=abc")
    params = route.calls[0].request.url.params
    assert set(params.keys()) == {"bbox", "limit"}


@pytest.mark.parametrize("query", [
    "", "bbox=1,2,3", "bbox=a,b,c,d", "bbox=0,0,200,10", "bbox=-200,0,0,10", "bbox=0,0,10,95",
    "bbox=10,0,10,5", "bbox=10,5,12,5", "bbox=10,0,19,2", "bbox=10,0,12,6", "bbox=nan,0,2,2",
])
def test_facilities_bbox_validation(tmp_path, query):
    response, route = fac(tmp_path, query)
    assert response.status_code == 422 and code(response) == "invalid_bbox"
    assert route.call_count == 0


def test_facilities_kind_validation(tmp_path):
    for q in ("kind=school", "kind=hospital,police"):
        response, route = fac(tmp_path, f"bbox={BBOX}&{q}")
        assert response.status_code == 422 and code(response) == "invalid_kind" and route.call_count == 0
    _, route = fac(tmp_path, f"bbox={BBOX}&kind=police&kind=police")
    assert route.calls[0].request.url.params.get_list("kind") == ["police"]


def test_facilities_wide_bbox_at_zoom9_ok(tmp_path):
    response, _ = fac(tmp_path, "bbox=12,49,17.2,51.5")
    assert response.status_code == 200
    response, _ = fac(tmp_path, "bbox=10,49,19,51")
    assert response.status_code == 422 and code(response) == "invalid_bbox"


def test_facilities_bad_items_type_502(tmp_path):
    response, _ = fac(tmp_path, f"bbox={BBOX}", httpx.Response(200, json={"items": "x"}))
    assert response.status_code == 502 and code(response) == "layer_bad_response"


@pytest.mark.parametrize("limit", ["0", "501"])
def test_facilities_limit_range(tmp_path, limit):
    response, route = fac(tmp_path, f"bbox={BBOX}&limit={limit}")
    assert response.status_code == 422 and route.call_count == 0


ERRORS = [
    (httpx.Response(404), "facilities_unsupported"), (httpx.Response(400, json={"detail": "x"}), "layer_rejected"),
    (httpx.Response(422, json={"detail": "x"}), "layer_rejected"),
    (httpx.Response(503), "layer_unavailable"), (httpx.ConnectError("boom"), "layer_unavailable"),
]


@pytest.mark.parametrize("result,expected", ERRORS)
def test_facilities_layer_errors_mapped(tmp_path, result, expected):
    response, _ = fac(tmp_path, f"bbox={BBOX}", result)
    assert response.status_code == 502 and code(response) == expected


def test_facilities_empty_is_200(tmp_path):
    body = {"items": [], "next_cursor": None}
    response, _ = fac(tmp_path, f"bbox={BBOX}", httpx.Response(200, json=body))
    assert response.status_code == 200 and response.json() == body


def test_facilities_bare_list_wrapped(tmp_path):
    response, _ = fac(tmp_path, f"bbox={BBOX}", httpx.Response(200, json=[ITEM]))
    assert response.json() == {"items": [ITEM], "next_cursor": None}


@pytest.mark.parametrize("result,expected", ERRORS)
def test_facility_routes_never_leak_api_key(tmp_path, result, expected):
    response, _ = fac(tmp_path, f"bbox={BBOX}", result)
    assert KEY not in response.text
    response, _ = fac(tmp_path, "bbox=bad")
    assert KEY not in response.text


def test_static_ui_has_responders_and_layer_hooks(tmp_path):
    _, app, _, _ = make_app(tmp_path)
    with TestClient(app) as client:
        assert "Nearby responders" in client.get("/app.js").text
        assert "boardFacilities" in client.get("/board.js").text
