"""Alert creation, deduplication, and durable retry behavior."""

from datetime import UTC, datetime

import pytest
from ulid import ULID

from alertsapp.engine import AlertEngine
from alertsapp.models import RuleCreate, Target
from alertsapp.storage import AlertStore, RuleStore, StateStore, StoreError


def test_handle_event_creates_one_alert_per_matching_rule(tmp_path, event):
    rule_store = RuleStore(tmp_path / "rules.json")
    airport_rule = rule_store.create(
        RuleCreate(
            name="EKCH airport disruption",
            target=Target(kind="airfield", value="EKCH"),
            event_types=["airport_disruption"],
        )
    )
    all_disruptions = rule_store.create(
        RuleCreate(name="All disruptions", event_types=["airport_disruption"])
    )
    disabled_rule = rule_store.create(
        RuleCreate(name="Disabled", enabled=False, event_types=["airport_disruption"])
    )
    alert_store = AlertStore(tmp_path / "alerts.json")
    state_store = StateStore(tmp_path / "state.json")
    engine = AlertEngine(rule_store, alert_store, state_store)

    raw_event = {**event, "future_field": {"preserved": True}}
    result = engine.handle_event(raw_event, source="webhook")
    assert result.status == "processed"
    assert result.event_id == raw_event["id"]
    assert len(result.alerts) == 2
    assert {alert.rule_id for alert in result.alerts} == {
        airport_rule.id,
        all_disruptions.id,
    }
    assert all(alert.event == raw_event for alert in result.alerts)
    assert all(alert.rule_name in {airport_rule.name, all_disruptions.name} for alert in result.alerts)
    for alert in result.alerts:
        assert alert.id.startswith("alr_")
        assert len(alert.id) == 30
        ULID.from_str(alert.id[4:])
    assert alert_store.count_new() == 2
    assert rule_store.get(disabled_rule.id) is not None


def test_dedupe_unmatched_after_restart_and_no_retro_alert(tmp_path, event):
    rules_path = tmp_path / "rules.json"
    alerts_path = tmp_path / "alerts.json"
    state_path = tmp_path / "state.json"
    rules = RuleStore(rules_path)
    alerts = AlertStore(alerts_path)
    state = StateStore(state_path)
    engine = AlertEngine(rules, alerts, state)

    unmatched = {**event, "type": "future_event_type"}
    first_result = engine.handle_event(unmatched, source="webhook")
    assert first_result.status == "processed"
    assert first_result.alerts == ()
    assert state.seen(unmatched["id"])

    rules.create(RuleCreate(name="Created after event"))
    restarted = AlertEngine(
        RuleStore(rules_path),
        AlertStore(alerts_path),
        StateStore(state_path),
    )
    duplicate = restarted.handle_event(unmatched, source="backfill")
    assert duplicate.status == "duplicate"
    assert duplicate.alerts == ()
    assert restarted.alerts.count_new() == 0


def test_invalid_event_is_ignored_and_not_marked_seen(tmp_path, event):
    state = StateStore(tmp_path / "state.json")
    engine = AlertEngine(
        RuleStore(tmp_path / "rules.json"),
        AlertStore(tmp_path / "alerts.json"),
        state,
    )
    invalid = {**event, "score": 5}
    result = engine.handle_event(invalid, source="webhook")
    assert result.status == "invalid"
    assert result.event_id == invalid["id"]
    assert not state.seen(invalid["id"])


def test_alert_write_failure_can_retry_without_duplicate(tmp_path, event, monkeypatch):
    rule_store = RuleStore(tmp_path / "rules.json")
    rule_store.create(RuleCreate(name="Any event"))
    alert_store = AlertStore(tmp_path / "alerts.json")
    state_store = StateStore(tmp_path / "state.json")
    engine = AlertEngine(rule_store, alert_store, state_store)
    original_replace = __import__("os").replace
    fail_once = True

    def replace_once(source, destination):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise OSError("simulated disk error")
        return original_replace(source, destination)

    monkeypatch.setattr("alertsapp.storage.os.replace", replace_once)
    with pytest.raises(StoreError):
        engine.handle_event(event, source="webhook")
    assert not state_store.seen(event["id"])
    assert alert_store.count_new() == 0

    retry = engine.handle_event(event, source="backfill")
    assert retry.status == "processed"
    assert len(retry.alerts) == 1
    assert state_store.seen(event["id"])
    assert alert_store.count_new() == 1


def test_state_write_failure_retries_idempotently(tmp_path, event, monkeypatch):
    rule_store = RuleStore(tmp_path / "rules.json")
    rule_store.create(RuleCreate(name="Any event"))
    alert_store = AlertStore(tmp_path / "alerts.json")
    state_store = StateStore(tmp_path / "state.json")
    engine = AlertEngine(rule_store, alert_store, state_store)
    original_mark_seen = state_store.mark_seen
    fail_once = True

    def mark_seen_once(event_id):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise StoreError("simulated state write error")
        original_mark_seen(event_id)

    monkeypatch.setattr(state_store, "mark_seen", mark_seen_once)
    with pytest.raises(StoreError):
        engine.handle_event(event, source="webhook")
    assert not state_store.seen(event["id"])
    assert alert_store.count_new() == 1

    retry = engine.handle_event(event, source="backfill")
    assert retry.status == "processed"
    assert retry.alerts == ()
    assert state_store.seen(event["id"])
    assert alert_store.count_new() == 1
