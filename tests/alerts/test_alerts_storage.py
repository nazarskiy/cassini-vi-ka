"""Persistence, paging, and atomic-write failure coverage for domain stores."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from ulid import ULID

from alertsapp.models import RuleCreate
from alertsapp.storage import (
    AlertStore,
    RuleLimitError,
    RuleStore,
    StateStore,
    StoreError,
    SubscriptionFile,
    normalize_layer_base_url,
)


def make_id(prefix: str, seconds: int = 0) -> str:
    timestamp = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    return f"{prefix}{ULID.from_datetime(timestamp)}"


def test_stores_roundtrip_paging_and_bounded_alerts(tmp_path, monkeypatch):
    rules_path = tmp_path / "rules.json"
    alerts_path = tmp_path / "alerts.json"
    state_path = tmp_path / "state.json"
    rules = RuleStore(rules_path)
    assert not rules.initialized
    first_rule = rules.create(
        RuleCreate(name="First", target={"kind": "airfield", "value": "ekch"}),
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    second_rule = rules.create(
        RuleCreate(name="Second"),
        now=datetime(2026, 1, 2, tzinfo=UTC),
    )
    assert first_rule.target.value == "EKCH"
    assert [rule.id for rule in RuleStore(rules_path).list()] == [
        first_rule.id,
        second_rule.id,
    ]

    alerts = AlertStore(alerts_path)
    created = []
    for index in range(5):
        created.append(
            alerts.add(
                first_rule,
                make_id("evt_", index),
                {"index": index, "evidence": [{"id": "ev1"}]},
                now=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=index),
            )
        )
    assert all(created)
    assert alerts.add(first_rule, created[0].event_id, {}) is None

    page_one, cursor_one = alerts.list(limit=2)
    page_two, cursor_two = alerts.list(limit=2, cursor=cursor_one)
    page_three, cursor_three = alerts.list(limit=2, cursor=cursor_two)
    assert [len(page_one), len(page_two), len(page_three)] == [2, 2, 1]
    assert cursor_one == page_one[-1].id
    assert cursor_two == page_two[-1].id
    assert cursor_three is None
    assert [item.id for item in page_one] == sorted(
        [item.id for item in page_one], reverse=True
    )

    first_ack = alerts.ack(
        created[0].id, now=datetime(2026, 1, 3, tzinfo=UTC)
    )
    repeated_ack = alerts.ack(
        created[0].id, now=datetime(2026, 1, 4, tzinfo=UTC)
    )
    assert first_ack.acked_at == repeated_ack.acked_at
    assert alerts.count_new() == 4

    state = StateStore(state_path)
    processed_ids = []
    for index in range(5001):
        event_id = make_id("evt_", index)
        processed_ids.append(event_id)
        state.mark_seen(event_id)
    watermark = make_id("evt_", 6000)
    state.set_watermark(watermark)
    reloaded_state = StateStore(state_path)
    assert reloaded_state.seen(processed_ids[-1])
    assert reloaded_state.backfill_watermark == watermark

    reloaded_alerts = AlertStore(alerts_path)
    assert reloaded_alerts.get(created[0].id).acked_at == first_ack.acked_at
    assert reloaded_alerts.count_new() == 4

    monkeypatch.setattr("alertsapp.storage.MAX_ALERTS", 3)
    capped_path = tmp_path / "capped.json"
    capped = AlertStore(capped_path)
    for index in range(5):
        capped.add(
            first_rule,
            make_id("evt_", index + 20),
            {"index": index},
            now=datetime(2026, 2, 1, tzinfo=UTC) + timedelta(seconds=index),
        )
    assert len(AlertStore(capped_path).list(limit=10)[0]) == 3


def test_corrupt_files_and_rule_limit_fail_fast(tmp_path, monkeypatch):
    for content in ("{", '{"version": 99, "rules": []}'):
        path = tmp_path / "invalid.json"
        path.write_text(content, encoding="utf-8")
        with pytest.raises(StoreError):
            RuleStore(path)
        path.unlink()

    monkeypatch.setattr("alertsapp.storage.MAX_RULES", 1)
    store = RuleStore(tmp_path / "limited.json")
    store.create(RuleCreate(name="Only"))
    with pytest.raises(RuleLimitError):
        store.create(RuleCreate(name="Too many"))


def test_atomic_failure_preserves_disk_memory_and_closes_tmp(tmp_path, monkeypatch):
    store = RuleStore(tmp_path / "rules.json")
    existing = store.create(RuleCreate(name="Existing"))
    original_file = store.path.read_bytes()
    original_rules = store.list()

    def failed_replace(source, target):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", failed_replace)
    with pytest.raises(StoreError):
        store.create(RuleCreate(name="Not committed"))
    assert store.path.read_bytes() == original_file
    assert store.list() == original_rules == [existing]
    assert not store.path.with_name(store.path.name + ".tmp").exists()

    file_path = tmp_path / "layer_subscription.json"
    subscription = SubscriptionFile(
        subscription_id="sub_01M8H6XQ2T7V9B3D5F1G4H8J0K",
        url="http://127.0.0.1:8100/hooks/layer",
        layer_base_url="HTTP://Example.COM:8000///",
        secret="secret",
        created_at=datetime.now(UTC),
        path=file_path,
    )
    monkeypatch.undo()
    subscription.save()
    assert file_path.stat().st_mode & 0o777 == 0o600
    assert normalize_layer_base_url(subscription.layer_base_url) == "http://example.com:8000"
    saved = json.loads(file_path.read_text(encoding="utf-8"))
    assert saved["version"] == 2
    assert saved["layer_base_url"] == "http://example.com:8000"
    assert SubscriptionFile.load(file_path).secret == "secret"

    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "id": "sub_01M8H6XQ2T7V9B3D5F1G4H8J0K",
                "url": "http://127.0.0.1:8100/hooks/layer",
                "secret": "secret",
                "created_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    legacy = SubscriptionFile.load(legacy_path)
    assert legacy.layer_base_url is None
