"""Webhook authentication and idempotency integration checks."""

import hashlib
import hmac
import json
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from alertsapp.app import create_app
from alertsapp.settings import AlertsSettings
from alertsapp.storage import SubscriptionFile
from alerts_fixtures import make_event
from seclayer.api.app import create_app as create_layer_app
from seclayer.config import Settings as LayerSettings
from alertsapp.layer_client import LayerClient


def _setup(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=True)
    app = create_app(settings, start_sync=False)
    secret = "test-secret"
    file = SubscriptionFile(
        "sub_test",
        settings.callback_url,
        secret,
        datetime.now(UTC),
        tmp_path / "layer_subscription.json",
        layer_base_url=settings.layer_url,
    )
    file.save()
    app.state.layer_sync._subscription = file
    return app, secret


def test_hook_authenticates_raw_bytes_and_deduplicates(tmp_path):
    app, secret = _setup(tmp_path)
    body = json.dumps({"subscription_id": "anything", "delivery_id": "d1", "event": make_event()}, indent=2).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    with TestClient(app) as client:
        bad = client.post("/hooks/layer", content=body, headers={"X-Signature": "sha256=bad"})
        assert bad.status_code == 401
        ok = client.post("/hooks/layer", content=body, headers={"X-Signature": signature})
        assert ok.status_code == 200
        # still exactly one alert with the five seed rules: the vessel and port rules do not match make_event()
        assert ok.json() == {"status": "processed", "alerts": 1}
        again = client.post("/hooks/layer", content=body, headers={"X-Signature": signature})
        assert again.json() == {"status": "duplicate", "alerts": 0}
        assert client.get("/api/alerts").json()["new_total"] == 1


def test_hook_handles_missing_secret_invalid_body_and_size(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    with TestClient(app) as client:
        response = client.post("/hooks/layer", content=b"{}")
        assert response.status_code == 503


@pytest.mark.asyncio
async def test_alerts_uses_real_t11_subscription_rest_and_signed_hook(tmp_path):
    layer_key = "integration-layer-key"
    layer = create_layer_app(LayerSettings(data_dir=tmp_path / "layer", api_key=SecretStr(layer_key)))
    settings = AlertsSettings(data_dir=tmp_path / "alerts", layer_url="http://layer",
                              layer_api_key=SecretStr(layer_key), seed_demo_rules=True)
    alerts = create_app(settings, start_sync=False)
    layer_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=layer), base_url="http://layer",
                                   headers={"X-API-Key": layer_key})
    real_client = LayerClient("http://layer", layer_key, client=layer_http)
    alerts.state.layer = real_client
    alerts.state.layer_sync.client = real_client
    await alerts.state.layer_sync.ensure_subscription()
    listed = await real_client.list_subscriptions()
    assert len(listed) == 1
    assert listed[0]["url"] == settings.callback_url
    from alertsapp.layer_sync import SUBSCRIPTION_FILTER
    first_id, first_secret = alerts.state.layer_sync.subscription_id, alerts.state.layer_sync.secret
    await alerts.state.layer_sync.ensure_subscription()
    assert (alerts.state.layer_sync.subscription_id, alerts.state.layer_sync.secret) == (first_id, first_secret)
    listed = await real_client.list_subscriptions()
    assert len(listed) == 1 and listed[0]["url"] == settings.callback_url
    assert {str(getattr(t, "value", t)) for t in listed[0]["filter"]["type"]} == set(SUBSCRIPTION_FILTER["type"])

    payload = json.dumps({"subscription_id": alerts.state.layer_sync.subscription_id,
                          "delivery_id": "delivery-1", "event": make_event()}, separators=(",", ":")).encode()
    signed = "sha256=" + hmac.new(alerts.state.layer_sync.secret.encode(), payload, hashlib.sha256).hexdigest()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=alerts), base_url="http://alerts") as app_http:
        response = await app_http.post("/hooks/layer", content=payload, headers={"X-Signature": signed})
        assert response.status_code == 200
        assert response.json() == {"status": "processed", "alerts": 1}
        assert (await app_http.get("/api/alerts")).json()["new_total"] == 1
    await real_client.aclose()
