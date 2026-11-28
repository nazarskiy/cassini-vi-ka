"""HTTP routes for rules, alerts and evidence."""

import hashlib

from fastapi.testclient import TestClient
import httpx
import respx

from alertsapp.app import create_app
from alertsapp.models import RuleCreate
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_event


def test_rules_alerts_ack_and_validation(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    with TestClient(app) as client:
        created = client.post("/api/rules", json={"name": "EKCH", "target": {"kind": "airfield", "value": " ekch "}})
        assert created.status_code == 201
        rule = created.json()
        assert rule["target"]["value"] == "EKCH"
        assert client.get("/api/rules/invalid").json()["detail"]["code"] == "rule_not_found"
        result = app.state.engine.handle_event(make_event(), source="webhook")
        alert_id = result.alerts[0].id
        first = client.post(f"/api/alerts/{alert_id}/ack").json()
        second = client.post(f"/api/alerts/{alert_id}/ack").json()
        assert first == second and first["status"] == "ack"
        assert client.get("/api/alerts?cursor=nope").status_code == 400


def test_status_does_not_expose_credentials(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key="secret-layer-key", seed_demo_rules=False)
    app = create_app(settings, start_sync=False)
    with TestClient(app) as client:
        text = client.get("/api/status").text
        assert "secret-layer-key" not in text
        assert "slack_configured" in text


def test_evidence_proxy_hash_and_upstream_error_mapping(tmp_path):
    key = "private-layer-api-key"
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key=key, seed_demo_rules=False)
    app = create_app(settings, start_sync=False)
    event = make_event(evidence=[{
        "id": "ev1",
        "kind": "track",
        "sha256": hashlib.sha256(b"geojson evidence").hexdigest(),
    }])
    app.state.rules.create(RuleCreate(name="EKCH"))
    app.state.engine.handle_event(event, source="webhook")
    alert_id = app.state.alerts.list()[0][0].id
    path = f"/v1/events/{event['id']}/evidence/ev1"
    with respx.mock(base_url=settings.layer_url) as router:
        route = router.get(path).mock(return_value=httpx.Response(
            200, content=b"geojson evidence", headers={"content-type": "application/geo+json", "X-Sha256": "ignored"}
        ))
        with TestClient(app) as client:
            good = client.get(f"/api/alerts/{alert_id}/evidence/ev1")
            assert good.status_code == 200
            assert good.content == b"geojson evidence"
            assert good.headers["X-Sha256"] == hashlib.sha256(b"geojson evidence").hexdigest()
            assert good.headers["X-Content-Type-Options"] == "nosniff"
            assert route.calls.last.request.headers["X-API-Key"] == key
            assert key not in str(good.headers)

            route.mock(return_value=httpx.Response(200, content=b"tampered"))
            mismatch = client.get(f"/api/alerts/{alert_id}/evidence/ev1")
            assert mismatch.status_code == 502
            assert mismatch.json()["detail"]["code"] == "evidence_integrity_error"
            assert b"tampered" not in mismatch.content

            route.mock(return_value=httpx.Response(404, json={"detail": {"code": "evidence_file_missing", "message": "missing"}}))
            missing = client.get(f"/api/alerts/{alert_id}/evidence/ev1")
            assert missing.status_code == 404
            assert missing.json()["detail"]["code"] == "evidence_file_missing"

            route.mock(return_value=httpx.Response(503))
            unavailable = client.get(f"/api/alerts/{alert_id}/evidence/ev1")
            assert unavailable.status_code == 502
            assert unavailable.json()["detail"]["code"] == "layer_unavailable"

            route.mock(return_value=httpx.Response(401, json={"detail": {"code": "invalid_api_key", "message": "bad"}}))
            rejected = client.get(f"/api/alerts/{alert_id}/evidence/ev1")
            assert rejected.status_code == 502
            assert rejected.json()["detail"]["code"] == "layer_rejected"

            before = route.call_count
            not_in_event = client.get(f"/api/alerts/{alert_id}/evidence/ev9")
            assert not_in_event.status_code == 404
            assert route.call_count == before
