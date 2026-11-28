"""Subscription ownership and backfill service checks."""

import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from ulid import ULID

from alertsapp.engine import AlertEngine
from alertsapp.layer_client import LayerClient, LayerError
from alertsapp.layer_sync import LayerSync
from alertsapp.settings import AlertsSettings
from alertsapp.storage import AlertStore, RuleStore, StateStore
from alertsapp.storage import StoreError
from alertsapp.storage import SubscriptionFile
from alerts_fixtures import make_event


@pytest.mark.asyncio
async def test_bootstrap_persists_and_reuses_owned_subscription(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key="layer-key-0123456789", seed_demo_rules=False)
    with respx.mock(base_url=settings.layer_url) as router:
        listed = router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[]))
        created = router.post("/v1/subscriptions").mock(side_effect=lambda request: httpx.Response(201, json={"id": "sub_1", "created_at": "2026-11-28T00:00:00Z"}))
        client = LayerClient(settings.layer_url, "layer-key-0123456789")
        engine = AlertEngine(RuleStore(tmp_path / "rules.json"), AlertStore(tmp_path / "alerts.json"), StateStore(tmp_path / "state.json"))
        sync = LayerSync(settings, client, engine, engine.state, tmp_path / "layer_subscription.json")
        await sync.ensure_subscription()
        assert sync.secret and len(sync.secret) == 43
        assert (tmp_path / "layer_subscription.json").stat().st_mode & 0o777 == 0o600
        assert "X-API-Key" in created.calls.last.request.headers
        secret = sync.secret
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[{"id": "sub_1", "url": settings.callback_url}]))
        await sync.ensure_subscription()
        assert sync.secret == secret
        assert created.call_count == 1
        await client.aclose()


@pytest.mark.asyncio
async def test_reconfigured_layer_never_deletes_unverified_subscription(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, layer_url="http://new-layer", seed_demo_rules=False)
    path = tmp_path / "layer_subscription.json"
    old = SubscriptionFile("sub_reused", "http://old-app/hooks/layer", "old-secret",
                          datetime.now(UTC), path, layer_base_url="http://old-layer")
    old.save()

    class Client:
        deleted = []
        async def list_subscriptions(self):
            return [{"id": "sub_reused", "url": "http://someone-else/hooks/layer"}]
        async def delete_subscription(self, subscription_id):
            self.deleted.append(subscription_id)
        async def create_subscription(self, url, flt, secret):
            return {"id": "sub_new", "created_at": "2026-11-28T00:00:00Z"}

    client = Client()
    engine = AlertEngine(RuleStore(tmp_path / "rules.json"), AlertStore(tmp_path / "alerts.json"), StateStore(tmp_path / "state.json"))
    sync = LayerSync(settings, client, engine, engine.state, path)
    assert sync.secret is None
    await sync.ensure_subscription()
    assert client.deleted == []
    assert sync.subscription_id == "sub_new"


@pytest.mark.asyncio
async def test_backfill_first_run_ignores_history_and_sets_watermark(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=False, first_run_backfill_hours=0)
    event_id = "evt_01KAZ5R3R80000000000000000"
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/events").mock(return_value=httpx.Response(200, json={"items": [{"id": event_id}], "next_cursor": None}))
        client = LayerClient(settings.layer_url, None)
        rules = RuleStore(tmp_path / "rules.json")
        alerts = AlertStore(tmp_path / "alerts.json")
        state = StateStore(tmp_path / "state.json")
        sync = LayerSync(settings, client, AlertEngine(rules, alerts, state), state, tmp_path / "layer_subscription.json")
        result = await sync.backfill()
        assert result.fetched == result.processed == result.new_alerts == 0
        assert state.backfill_watermark == event_id
        assert state.seen(event_id)
        await client.aclose()


@pytest.mark.asyncio
async def test_backfill_recovers_unseen_lower_suffix_in_watermark_bucket(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=False)
    watermark = "evt_01KAZ5R3R8ZZZZZZZZZZZZZZZZ"
    late = "evt_01KAZ5R3R80000000000000000"
    state = StateStore(tmp_path / "state.json")
    state.mark_seen(watermark)
    state.set_watermark(watermark)

    class Client:
        cycle = 0

        async def list_events(self, **kwargs):
            self.cycle += 1
            events = [make_event(id=watermark)]
            if self.cycle > 1:
                events.insert(0, make_event(id=late))
            return type("Page", (), {"items": events, "next_cursor": None})()

    rules = RuleStore(tmp_path / "rules.json")
    rules.create(__import__("alertsapp.models", fromlist=["RuleCreate"]).RuleCreate(name="all"))
    alerts = AlertStore(tmp_path / "alerts.json")
    client = Client()
    sync = LayerSync(settings, client, AlertEngine(rules, alerts, state), state, tmp_path / "sub.json")
    first = await sync.backfill()
    assert first.fetched == 0
    assert not state.seen(late)
    result = await sync.backfill()
    assert result.fetched == 1
    assert result.new_alerts == 1
    assert state.seen(late)


@pytest.mark.asyncio
async def test_backfill_leaves_watermark_unchanged_on_state_write_failure(tmp_path, monkeypatch):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=False)
    original = "evt_01KAZ5R3R80000000000000000"
    new_id = "evt_01KAZ5R4R80000000000000000"
    state = StateStore(tmp_path / "state.json")
    state.set_watermark(original)

    class Client:
        async def list_events(self, **kwargs):
            return type("Page", (), {"items": [make_event(id=new_id)], "next_cursor": None})()

    sync = LayerSync(settings, Client(), AlertEngine(RuleStore(tmp_path / "r.json"), AlertStore(tmp_path / "a.json"), state), state, tmp_path / "sub.json")
    monkeypatch.setattr(state, "set_watermark", lambda value: (_ for _ in ()).throw(StoreError("disk full")))
    with pytest.raises(StoreError):
        await sync.backfill()
    assert state.backfill_watermark == original


@pytest.mark.asyncio
async def test_backfill_cap_marks_truncated_inside_last_page_without_next_cursor(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=False)
    state = StateStore(tmp_path / "state.json")
    state.set_watermark("evt_01KAZ5R3000000000000000000")
    calls = []

    class Client:
        async def list_events(self, **kwargs):
            calls.append(kwargs["cursor"])
            return type("Page", (), {"items": [make_event(id="evt_01KAZ5R5000000000000000000"), make_event(id="evt_01KAZ5R4000000000000000000")], "next_cursor": None})()

    sync = LayerSync(settings, Client(), AlertEngine(RuleStore(tmp_path / "r.json"), AlertStore(tmp_path / "a.json"), state), state, tmp_path / "sub.json")
    result = await sync.backfill(max_events=1)
    assert result.truncated
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_backfill_repeated_cursor_fails_without_advancing_watermark(tmp_path):
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=False)
    original = "evt_01KAZ5R3000000000000000000"
    state = StateStore(tmp_path / "state.json")
    state.set_watermark(original)

    class Client:
        async def list_events(self, **kwargs):
            return type("Page", (), {"items": [make_event(id="evt_01KAZ5R5000000000000000000")], "next_cursor": "cursor-1"})()

    sync = LayerSync(settings, Client(), AlertEngine(RuleStore(tmp_path / "r.json"), AlertStore(tmp_path / "a.json"), state), state, tmp_path / "sub.json")
    with pytest.raises(LayerError, match="repeated a pagination cursor"):
        await sync.backfill()
    assert state.backfill_watermark == original
