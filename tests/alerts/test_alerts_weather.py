"""Weather pass-through in the sites overview and event context (T41), with respx standing in for the layer."""

from pathlib import Path

import httpx
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.models import RuleCreate
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_event

KEY = "private-layer-api-key"
STATIC = Path(__file__).resolve().parents[2] / "src" / "alertsapp" / "static"
AIRFIELD = {"icao": "EKCH", "name": "Copenhagen", "point": [12.656, 55.618], "h3": "871f05a8dffffff",
            "radius_nm": 40, "added_at": "2026-11-28T08:00:00Z", "source": "seed"}
WEATHER = {"assessment": "marginal", "flight_category": "MVFR", "wind_kt": 19, "visibility_m": 10000,
           "observed_at": "2026-11-29T10:50:00Z"}


def make_app(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=KEY, seed_demo_rules=False)
    return settings, create_app(settings, start_sync=False)


def test_overview_keeps_weather_in_status(tmp_path):
    settings, app = make_app(tmp_path)
    status = {"generated_at": "2026-11-29T11:00:00Z", "feeds": [], "ports": [],
              "airfields": [{"icao": "EKCH", "name": "Copenhagen", "aircraft_now": 3, "weather": WEATHER}]}
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/airfields").mock(return_value=httpx.Response(200, json=[AIRFIELD]))
        router.get("/v1/ports").mock(return_value=httpx.Response(200, json=[]))
        router.get("/v1/status").mock(return_value=httpx.Response(200, json=status))
        with TestClient(app) as client:
            body = client.get("/api/sites/overview").json()
    assert body["airfields"][0]["status"]["weather"] == WEATHER


def _context(tmp_path, extra):
    settings, app = make_app(tmp_path)
    app.state.rules.create(RuleCreate(name="EKCH"))
    event = make_event()
    app.state.engine.handle_event(event, source="webhook")
    alert_id = app.state.alerts.list()[0][0].id
    context = {"event_id": event["id"], "point": [12.65, 55.62], "radius_km": 25,
               "responders": {"hospital": [], "police": [], "fire_station": []}, **extra}
    with respx.mock(base_url=settings.layer_url) as router:
        router.get(f"/v1/events/{event['id']}/context").mock(return_value=httpx.Response(200, json=context))
        with TestClient(app) as client:
            response = client.get(f"/api/alerts/{alert_id}/context")
    return response, context


def test_context_passes_weather_through(tmp_path):
    record = {**WEATHER, "site": "EKCH", "kind": "reanalysis", "assessment_reasons": [], "source": {"name": "Open-Meteo ERA5"}}
    response, context = _context(tmp_path, {"weather": record})
    assert response.status_code == 200 and response.json() == context
    response, context = _context(tmp_path, {"weather": None})
    assert response.status_code == 200 and response.json()["weather"] is None


def test_context_without_weather_key_still_200(tmp_path):
    response, context = _context(tmp_path, {})
    assert response.status_code == 200 and "weather" not in response.json()


def test_ui_assets_reference_weather():
    assert "weatherChipModel" in (STATIC / "board.js").read_text()
    assert "weatherEventModel" in (STATIC / "app.js").read_text()
    assert "Weather at event time" in (STATIC / "app.js").read_text()
