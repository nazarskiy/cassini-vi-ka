"""Port and vessel rule targets: normalization, validation, matching."""

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from ulid import ULID

from alertsapp.app import create_app
from alertsapp.matching import normalize_vessel_id, rule_matches
from alertsapp.models import LayerEvent, Rule, RuleCreate, Target
from alertsapp.seed import SEED_RULES
from alertsapp.settings import AlertsSettings
from alertsapp.storage import SubscriptionFile
from alerts_fixtures import make_event, make_vessel_event


def build_rule(body: RuleCreate) -> Rule:
    return Rule(**body.model_dump(), id=f"rul_{ULID()}",
                created_at="2026-11-28T14:00:00Z", updated_at="2026-11-28T14:00:00Z")


def rule_for(kind, value, **kw):
    return build_rule(RuleCreate(name="r", target=Target(kind=kind, value=value), **kw))


def test_normalize_vessel_id_forms():
    for raw in ("244630000", "MMSI 244630000", "mmsi:244630000"):
        assert normalize_vessel_id(raw) == "mmsi:244630000"
    for raw in ("9074729", "IMO 9074729", "imo-9074729"):
        assert normalize_vessel_id(raw) == "imo:9074729"
    for raw in ("12345678", "mmsi:1234567", "IMO 244630000", "", "abc"):
        assert normalize_vessel_id(raw) is None


def test_target_port_normalizes_and_validates():
    assert Target(kind="port", value="fihel").value == "FIHEL"
    for bad in ("FIH", "FI-EL1"):
        with pytest.raises(ValidationError):
            Target(kind="port", value=bad)


def test_target_vessel_normalizes_and_rejects_bad_ids():
    assert Target(kind="vessel", value="IMO 9074729").value == "imo:9074729"
    for bad in ("12345678", "IMO 244630000", "abc"):
        with pytest.raises(ValidationError):
            Target(kind="vessel", value=bad)


def test_rule_matches_port_target():
    vessel = LayerEvent.model_validate(make_vessel_event())
    assert rule_matches(rule_for("port", "FIHEL"), vessel)
    assert not rule_matches(rule_for("port", "FITKU"), vessel)
    assert not rule_matches(rule_for("port", "FIHEL"), LayerEvent.model_validate(make_event()))


def test_rule_matches_vessel_target_mmsi_and_imo():
    vessel = LayerEvent.model_validate(make_vessel_event())
    assert rule_matches(rule_for("vessel", "273123456"), vessel)
    assert rule_matches(rule_for("vessel", "IMO 9074729"), vessel)
    only_imo = LayerEvent.model_validate(make_vessel_event(
        subject={"kind": "vessel", "imo": "9074729", "port": "FIHEL"}))
    assert not rule_matches(rule_for("vessel", "273123456"), only_imo)
    assert rule_matches(rule_for("vessel", "9074729"), only_imo)


def test_airfield_rule_does_not_match_vessel_event():
    assert not rule_matches(rule_for("airfield", "EKCH"), LayerEvent.model_validate(make_vessel_event()))


def test_rule_matches_type_filter_watchlist_vessel():
    rule = build_rule(RuleCreate(name="t", event_types=["watchlist_vessel"]))
    assert rule_matches(rule, LayerEvent.model_validate(make_vessel_event()))
    assert not rule_matches(rule, LayerEvent.model_validate(make_event()))


def test_seed_rules_match_vessel_event():
    vessel = LayerEvent.model_validate(make_vessel_event())
    matched = {key for key, body in SEED_RULES if rule_matches(build_rule(body), vessel)}
    assert matched == {"any-watchlist-vessel", "helsinki-port"}


def test_engine_creates_alert_for_vessel_event(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=True), start_sync=False)
    result = app.state.engine.handle_event(make_vessel_event(), source="webhook")
    assert result.status == "processed"
    assert {a.rule_name for a in result.alerts} == {"Watchlist vessel at any monitored port", "Helsinki port activity"}


def test_webhook_accepts_vessel_event(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=True)
    app = create_app(settings, start_sync=False)
    from datetime import UTC, datetime
    file = SubscriptionFile("sub_t", settings.callback_url, "s3cret", datetime.now(UTC),
                            tmp_path / "layer_subscription.json", layer_base_url=settings.layer_url)
    file.save()
    app.state.layer_sync._subscription = file
    body = json.dumps({"subscription_id": "sub_t", "delivery_id": "d1", "event": make_vessel_event()}).encode()
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    with TestClient(app) as client:
        response = client.post("/hooks/layer", content=body, headers={"X-Signature": sig})
        assert response.status_code == 200
        assert response.json() == {"status": "processed", "alerts": 2}
