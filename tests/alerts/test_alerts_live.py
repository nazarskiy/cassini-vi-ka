"""Live positions proxy routes (T32), with respx standing in for the layer."""

from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.layer_client import LayerClient
from alertsapp.settings import AlertsSettings

KEY = "private-layer-api-key"
BBOX = "-9.6,38.2,-8.6,39.2"
AIR = {"generated_at": "2026-11-28T15:20:04Z", "items": [{"icao24": "4951a3", "point": [-9.13, 38.78]}]}
SHIPS = {"generated_at": "2026-11-28T15:20:04Z", "items": [{"mmsi": "273312345", "point": [28.1, 59.9]}]}
STATIC = Path(__file__).resolve().parents[2] / "src" / "alertsapp" / "static"


def make_app(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    return settings, create_app(settings, start_sync=False)


def call(tmp_path, path, upstream=None, kind="aircraft", **mock):
    """GET path through the proxy; upstream is the layer response (default 200 with a body)."""
    settings, app = make_app(tmp_path)
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        if "side_effect" in mock:
            route = router.get(f"/v1/live/{kind}").mock(side_effect=mock["side_effect"])
        else:
            route = router.get(f"/v1/live/{kind}").mock(
                return_value=upstream or httpx.Response(200, json=AIR if kind == "aircraft" else SHIPS)
            )
        facilities = router.get("/v1/facilities").mock(return_value=httpx.Response(200, json={"items": []}))
        with TestClient(app) as client:
            response = client.get(path)
    return response, route, facilities


def code(response):
    return response.json()["detail"]["code"]


def test_aircraft_proxy_forwards_bbox_and_key(tmp_path):
    response, route, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}&max_age_s=60")
    assert response.status_code == 200 and response.json() == AIR
    req = route.calls[0].request
    assert req.headers["X-API-Key"] == KEY
    assert req.url.params["bbox"] == "-9.6,38.2,-8.6,39.2" and req.url.params["max_age_s"] == "60"


def test_aircraft_proxy_default_max_age(tmp_path):
    _, route, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}")
    assert route.calls[0].request.url.params["max_age_s"] == "120"
    _, route, _ = call(tmp_path, f"/api/live/vessels?bbox={BBOX}", kind="vessels")
    assert route.calls[0].request.url.params["max_age_s"] == "600"


def test_aircraft_airfield_only(tmp_path):
    response, route, _ = call(tmp_path, "/api/live/aircraft?airfield=ekch")
    assert response.status_code == 200
    params = route.calls[0].request.url.params
    assert params["airfield"] == "EKCH" and "bbox" not in params


def test_vessels_port_only(tmp_path):
    response, route, _ = call(tmp_path, "/api/live/vessels?port=fihel", kind="vessels")
    assert response.status_code == 200 and route.calls[0].request.url.params["port"] == "FIHEL"


@pytest.mark.parametrize("path", ["/api/live/aircraft", "/api/live/vessels"])
def test_missing_filter_422(tmp_path, path):
    response, route, _ = call(tmp_path, path, kind=path.rsplit("/", 1)[1])
    assert response.status_code == 422 and code(response) == "missing_filter" and route.call_count == 0


def test_missing_filter_before_bbox(tmp_path):
    response, _, _ = call(tmp_path, "/api/live/aircraft?max_age_s=60")
    assert code(response) == "missing_filter"


@pytest.mark.parametrize("bbox", ["garbage", "1,2,1,3", "-13,38,-4,39", "-9,30,-8,36", "1,2,3"])
def test_invalid_bbox_422(tmp_path, bbox):
    response, route, _ = call(tmp_path, f"/api/live/aircraft?bbox={bbox}")
    assert response.status_code == 422 and code(response) == "invalid_bbox" and route.call_count == 0


@pytest.mark.parametrize("bad", ["../x", "AB", "ABCDE", "EK%20H"])
def test_invalid_airfield_422(tmp_path, bad):
    response, route, _ = call(tmp_path, f"/api/live/aircraft?airfield={bad}")
    assert response.status_code == 422 and code(response) == "invalid_airfield" and route.call_count == 0


@pytest.mark.parametrize("bad", ["../x", "F1HEL", "FIHE", "FIHELS"])
def test_invalid_port_422(tmp_path, bad):
    response, route, _ = call(tmp_path, f"/api/live/vessels?port={bad}", kind="vessels")
    assert response.status_code == 422 and code(response) == "invalid_port" and route.call_count == 0


@pytest.mark.parametrize("value", ["0", "3601"])
def test_max_age_out_of_range_422(tmp_path, value):
    response, route, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}&max_age_s={value}")
    assert response.status_code == 422 and route.call_count == 0


def test_layer_404_codeless_live_unsupported(tmp_path):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}", httpx.Response(404, json={"detail": "Not Found"}))
    assert response.status_code == 502 and code(response) == "live_unsupported"


@pytest.mark.parametrize("kind,query,err", [
    ("aircraft", "airfield=LPPT", "airfield_not_found"), ("vessels", "port=PTLIS", "port_not_found"),
])
def test_layer_404_site_not_found_passthrough(tmp_path, kind, query, err):
    upstream = httpx.Response(404, json={"detail": {"code": err, "message": "unknown site"}})
    response, _, _ = call(tmp_path, f"/api/live/{kind}?{query}", upstream, kind=kind)
    assert response.status_code == 404 and code(response) == err


def test_layer_500_unavailable(tmp_path):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}", httpx.Response(500, text="boom"))
    assert response.status_code == 502 and code(response) == "layer_unavailable"


def test_layer_down_unavailable(tmp_path):
    def boom(request):
        raise httpx.ConnectError("down")
    response, _, _ = call(tmp_path, f"/api/live/vessels?bbox={BBOX}", kind="vessels", side_effect=boom)
    assert response.status_code == 502 and code(response) == "layer_unavailable"


@pytest.mark.parametrize("status", [422, 401])
def test_layer_422_and_401_rejected(tmp_path, status):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}", httpx.Response(status, json={"detail": "x"}))
    assert response.status_code == 502 and code(response) == "layer_rejected"


def test_bad_body_502(tmp_path):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}", httpx.Response(200, json={"items": 5}))
    assert response.status_code == 502 and code(response) == "layer_bad_response"


def test_facilities_bbox_behaviour_unchanged(tmp_path):
    settings, app = make_app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/facilities")
    assert response.status_code == 422 and code(response) == "invalid_bbox"


def test_unknown_params_not_forwarded(tmp_path):
    _, route, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}&foo=1&limit=5")
    assert set(route.calls[0].request.url.params.keys()) == {"bbox", "max_age_s"}


def test_ui_assets_reference_live():
    js = (STATIC / "board.js").read_text()
    for needle in ("boardFlights", "boardShips", "boardPortugal", "/api/live/"):
        assert needle in js or needle in (STATIC / "board-helpers.js").read_text()


def test_items_capped_at_2000(tmp_path):
    body = {"generated_at": None, "items": [{"icao24": f"{i:06x}"} for i in range(2500)]}
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}", httpx.Response(200, json=body))
    assert response.status_code == 200 and len(response.json()["items"]) == 2000


def test_response_no_store_header(tmp_path):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}")
    assert response.headers["cache-control"] == "no-store"


def test_api_key_not_in_response(tmp_path):
    response, _, _ = call(tmp_path, f"/api/live/aircraft?bbox={BBOX}")
    assert KEY not in response.text and KEY not in str(dict(response.headers))


@pytest.mark.asyncio
async def test_client_wraps_bare_list():
    with respx.mock(base_url="http://layer.test") as router:
        router.get("/v1/live/aircraft").mock(return_value=httpx.Response(200, json=[{"icao24": "4951a3"}]))
        router.get("/v1/live/vessels").mock(return_value=httpx.Response(200, json=[{"mmsi": "1"}]))
        client = LayerClient("http://layer.test", KEY)
        a = await client.live_aircraft(bbox=None, airfield="LPPT", max_age_s=120)
        v = await client.live_vessels(bbox=(1.0, 2.0, 3.0, 4.0), port=None, max_age_s=600)
        await client.aclose() if hasattr(client, "aclose") else None
    assert a == {"items": [{"icao24": "4951a3"}], "generated_at": None}
    assert v["items"] == [{"mmsi": "1"}]
