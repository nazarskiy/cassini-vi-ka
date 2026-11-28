"""Subscription ownership and backfill service checks."""

import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from ulid import ULID

from alertsapp.engine import AlertEngine
from alertsapp.layer_client import LayerClient, LayerError
from alertsapp.layer_sync import SUBSCRIPTION_FILTER, LayerSync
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
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[{"id": "sub_1", "url": settings.callback_url, "filter": SUBSCRIPTION_FILTER}]))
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


def _sync(tmp_path, router_settings=None):
    settings = AlertsSettings(data_dir=tmp_path, layer_api_key="layer-key-0123456789", seed_demo_rules=False)
    client = LayerClient(settings.layer_url, "layer-key-0123456789")
    engine = AlertEngine(RuleStore(tmp_path / "rules.json"), AlertStore(tmp_path / "alerts.json"), StateStore(tmp_path / "state.json"))
    return settings, client, LayerSync(settings, client, engine, engine.state, tmp_path / "layer_subscription.json")


def _store_old(tmp_path, settings):
    old = SubscriptionFile("sub_old", settings.callback_url, "old-secret", datetime.now(UTC),
                           tmp_path / "layer_subscription.json", layer_base_url=settings.layer_url)
    old.save()
    return old


@pytest.mark.asyncio
async def test_subscription_filter_includes_vessels(tmp_path):
    assert "watchlist_vessel" in SUBSCRIPTION_FILTER["type"]
    settings, client, sync = _sync(tmp_path)
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[]))
        created = router.post("/v1/subscriptions").mock(return_value=httpx.Response(201, json={"id": "sub_1"}))
        await sync.ensure_subscription()
        assert "watchlist_vessel" in json.loads(created.calls.last.request.content)["filter"]["type"]
    await client.aclose()


@pytest.mark.asyncio
async def test_stale_filter_triggers_recreate(tmp_path):
    settings, client, sync = _sync(tmp_path)
    _store_old(tmp_path, settings)
    sync = LayerSync(settings, client, sync.engine, sync.state, tmp_path / "layer_subscription.json")
    old_secret = sync.secret
    calls = []
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[{
            "id": "sub_old", "url": settings.callback_url,
            "filter": {"type": ["airport_disruption", "watchlist_flight"], "min_score": 0}}]))
        router.post("/v1/subscriptions").mock(side_effect=lambda r: (calls.append("POST"), httpx.Response(201, json={"id": "sub_new"}))[1])
        router.delete("/v1/subscriptions/sub_old").mock(side_effect=lambda r: (calls.append("DELETE sub_old"), httpx.Response(204))[1])
        await sync.ensure_subscription()
    assert calls == ["POST", "DELETE sub_old"]
    assert sync.subscription_id == "sub_new" and sync.secret != old_secret and sync.connected
    assert SubscriptionFile.load(tmp_path / "layer_subscription.json").id == "sub_new"
    await client.aclose()


@pytest.mark.asyncio
async def test_recreate_failure_keeps_old_subscription(tmp_path):
    settings, client, sync = _sync(tmp_path)
    _store_old(tmp_path, settings)
    sync = LayerSync(settings, client, sync.engine, sync.state, tmp_path / "layer_subscription.json")
    before = (tmp_path / "layer_subscription.json").read_bytes()
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[{
            "id": "sub_old", "url": settings.callback_url, "filter": {"type": ["airport_disruption"]}}]))
        router.post("/v1/subscriptions").mock(return_value=httpx.Response(422, json={"detail": {"code": "bad_type", "message": "unknown type"}}))
        deleted = router.delete("/v1/subscriptions/sub_old").mock(return_value=httpx.Response(204))
        with pytest.raises(LayerError):
            await sync.ensure_subscription()
        assert deleted.call_count == 0
    assert (tmp_path / "layer_subscription.json").read_bytes() == before
    assert sync.last_error and "unknown type" in sync.last_error
    assert sync.secret == "old-secret"
    await client.aclose()


@pytest.mark.asyncio
async def test_current_filter_keeps_subscription(tmp_path):
    settings, client, sync = _sync(tmp_path)
    _store_old(tmp_path, settings)
    sync = LayerSync(settings, client, sync.engine, sync.state, tmp_path / "layer_subscription.json")
    full = {"type": list(reversed(SUBSCRIPTION_FILTER["type"])), "domain": None, "min_score": 0.0, "airfield": None}
    with respx.mock(base_url=settings.layer_url, assert_all_called=False) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[
            {"id": "sub_old", "url": settings.callback_url, "filter": full}]))
        post = router.post("/v1/subscriptions").mock(return_value=httpx.Response(201, json={"id": "x"}))
        delete = router.delete(url__regex=r".*/v1/subscriptions/.*").mock(return_value=httpx.Response(204))
        await sync.ensure_subscription()
        assert post.call_count == 0 and delete.call_count == 0
    assert sync.connected
    await client.aclose()


@pytest.mark.asyncio
async def test_missing_filter_key_is_treated_as_stale(tmp_path):
    settings, client, sync = _sync(tmp_path)
    _store_old(tmp_path, settings)
    sync = LayerSync(settings, client, sync.engine, sync.state, tmp_path / "layer_subscription.json")
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[
            {"id": "sub_old", "url": settings.callback_url}]))
        post = router.post("/v1/subscriptions").mock(return_value=httpx.Response(201, json={"id": "sub_new"}))
        router.delete("/v1/subscriptions/sub_old").mock(return_value=httpx.Response(204))
        await sync.ensure_subscription()
        assert post.call_count == 1
    assert sync.subscription_id == "sub_new"
    await client.aclose()


@pytest.mark.asyncio
async def test_recreate_does_not_delete_the_new_subscription(tmp_path):
    settings, client, sync = _sync(tmp_path)
    _store_old(tmp_path, settings)
    sync = LayerSync(settings, client, sync.engine, sync.state, tmp_path / "layer_subscription.json")
    deleted = []
    with respx.mock(base_url=settings.layer_url) as router:
        router.get("/v1/subscriptions").mock(return_value=httpx.Response(200, json=[
            {"id": "sub_old", "url": settings.callback_url, "filter": {"type": ["airport_disruption"]}},
            {"id": "sub_dup", "url": settings.callback_url, "filter": SUBSCRIPTION_FILTER}]))
        router.post("/v1/subscriptions").mock(return_value=httpx.Response(201, json={"id": "sub_new"}))
        router.delete(url__regex=r".*/v1/subscriptions/.*").mock(
            side_effect=lambda r: (deleted.append(r.url.path.rsplit("/", 1)[1]), httpx.Response(204))[1])
        await sync.ensure_subscription()
    assert sorted(deleted) == ["sub_dup", "sub_old"]
    await client.aclose()
