import asyncio
import json
import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from seclayer.filters import EventFilter
from seclayer.models import new_event_id, utcnow
from seclayer.testing import make_event
from seclayer.webhooks import RetryPolicy, SubscriptionStore, WebhookDispatcher, sign
from seclayer.webhooks import dispatcher as dispatcher_mod
from seclayer.webhooks.deliverylog import DeliveryRecord

SECRET = "s3cr3t-demo-secret-0123456789"
DLV_RE = re.compile(r"^dlv_[0-9A-HJKMNP-TV-Z]{26}$")
BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def rx():
    with respx.mock(assert_all_called=False) as m:
        yield m


@pytest.fixture
def store(tmp_path):
    return SubscriptionStore(tmp_path / "subs" / "subscriptions.json")


@pytest.fixture
def make_dispatcher(store, tmp_path, recording_sleep):
    made = []

    def _make(**kw):
        kw.setdefault("sleep", recording_sleep)
        d = WebhookDispatcher(store, kw.pop("log_dir", tmp_path / "deliveries"), **kw)
        made.append(d)
        return d

    yield _make
    for d in made:
        d.close(0.5)


def read_log(log_dir) -> list[DeliveryRecord]:
    out = []
    for f in sorted(log_dir.glob("deliveries-*.jsonl")):
        out += [DeliveryRecord.model_validate_json(line) for line in f.read_text().splitlines()]
    return out


def event_at(i=0, **kw):
    when = BASE + timedelta(seconds=i)
    return make_event(id=new_event_id(when), start=when, **kw)


def test_delivery_body_headers_and_signature(rx, store, make_dispatcher):
    sub = store.create("http://a.test/hook", EventFilter(), SECRET)
    route = rx.post("http://a.test/hook").respond(200)
    event = event_at()
    d = make_dispatcher()
    assert d.dispatch([event]) == 1
    assert d.drain(5.0)
    (call,) = route.calls
    req = call.request
    body = json.loads(req.content)
    assert list(body) == ["subscription_id", "delivery_id", "event"]
    assert body["subscription_id"] == sub.id and body["event"] == event.model_dump(mode="json")
    delivery_id = req.headers["X-Delivery-Id"]
    assert DLV_RE.match(delivery_id) and body["delivery_id"] == delivery_id
    rebuilt = json.dumps({"subscription_id": sub.id, "delivery_id": delivery_id,
                          "event": event.model_dump(mode="json")},
                         separators=(",", ":"), ensure_ascii=False).encode()
    assert req.content == rebuilt
    assert req.headers["X-Signature"] == sign(SECRET, req.content)
    assert req.headers["X-Attempt"] == "1" and req.headers["Content-Type"] == "application/json"
    # reference vector from the spec
    assert sign("0123456789abcdef", b'{"a":1}') == (
        "sha256=1c76fbb930d3aa8b1633728fae212c68ca68a6752bb319b98be6fe17e86cf5b8")


def test_matching_and_dispatch_never_raises(rx, store, make_dispatcher, caplog, monkeypatch):
    a = store.create("http://a.test/h", EventFilter(airfield="EKCH"), SECRET)
    store.create("http://b.test/h", EventFilter(airfield="EDDM"), SECRET)
    store.create("http://c.test/h", EventFilter(), SECRET)
    store.create("http://d.test/h", EventFilter(min_score=0.99), SECRET)
    routes = {n: rx.post(f"http://{n}.test/h").respond(200) for n in "abcd"}
    d = make_dispatcher()
    assert d.dispatch([event_at(airfield="EKCH")]) == 2
    assert d.drain(5.0)
    assert [n for n, r in routes.items() if r.called] == ["a", "c"]

    original = EventFilter.matches

    def flaky(self, event):
        if self.airfield == ["EKCH"]:
            raise RuntimeError("boom")
        return original(self, event)

    monkeypatch.setattr(EventFilter, "matches", flaky)
    with caplog.at_level(logging.ERROR):
        assert d.dispatch([event_at(1, airfield="EKCH")]) == 1
    assert d.drain(5.0)
    assert routes["a"].call_count == 1 and routes["c"].call_count == 2
    assert any(a.id in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


@pytest.mark.parametrize("always_fail", [False, True], ids=["recovers", "gives_up"])
def test_retry_schedule(rx, store, make_dispatcher, recording_sleep, tmp_path, always_fail):
    store.create("http://a.test/h", EventFilter(), SECRET)
    if always_fail:
        route = rx.post("http://a.test/h").respond(503)
    else:
        route = rx.post("http://a.test/h").mock(
            side_effect=[httpx.Response(500), httpx.ConnectTimeout("t"), httpx.Response(200)])
    d = make_dispatcher()
    d.dispatch([event_at()])
    assert d.drain(5.0)
    reqs = [c.request for c in route.calls]
    outcomes = [r.outcome.value for r in read_log(tmp_path / "deliveries")]
    if always_fail:
        assert len(reqs) == 4 and recording_sleep.delays == [1.0, 4.0, 16.0]
        assert outcomes == ["will_retry"] * 3 + ["gave_up"]
    else:
        assert len(reqs) == 3 and recording_sleep.delays == [1.0, 4.0]
        assert outcomes == ["will_retry", "will_retry", "delivered"]
    assert len({r.headers["X-Delivery-Id"] for r in reqs}) == 1
    assert len({r.headers["X-Signature"] for r in reqs}) == 1
    assert [r.headers["X-Attempt"] for r in reqs] == [str(i) for i in range(1, len(reqs) + 1)]
    assert len({r.content for r in reqs}) == 1


@pytest.mark.parametrize("status,requests", [(200, 1), (201, 1), (204, 1), (301, 4), (400, 4),
                                             (404, 4), (429, 4), (500, 4)])
def test_status_classification(rx, store, make_dispatcher, status, requests):
    store.create("http://a.test/h", EventFilter(), SECRET)
    headers = {"Location": "http://elsewhere.test/x"} if status == 301 else {}
    route = rx.post("http://a.test/h").respond(status, headers=headers)
    elsewhere = rx.route(host="elsewhere.test").respond(200)
    d = make_dispatcher()
    d.dispatch([event_at()])
    assert d.drain(5.0)
    assert route.call_count == requests
    assert not elsewhere.called


def test_dispatch_nonblocking_and_concurrent(rx, store, make_dispatcher):
    store.create("http://slow.test/h", EventFilter(airfield="EKCH"), SECRET)
    store.create("http://fast.test/h", EventFilter(airfield="EDDM"), SECRET)

    async def slow(request):
        await asyncio.sleep(0.3)
        return httpx.Response(200)

    rx.post("http://slow.test/h").mock(side_effect=slow)
    fast = rx.post("http://fast.test/h").respond(200)
    d = make_dispatcher()
    t0 = time.monotonic()
    assert d.dispatch([event_at(airfield="EKCH")]) == 1
    assert time.monotonic() - t0 < 0.15
    assert d.pending == 1
    assert d.drain(2.0)

    events = [event_at(i, airfield="EDDM") for i in range(40)]
    errors = []

    def worker(chunk):
        try:
            d.dispatch(chunk)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(events[i * 5:(i + 1) * 5],)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert d.drain(10.0) and not errors
    assert fast.call_count == 40
    assert len({c.request.headers["X-Delivery-Id"] for c in fast.calls}) == 40
    delivered = sorted(json.loads(c.request.content)["event"]["id"] for c in fast.calls)
    assert delivered == sorted(e.id for e in events)
    assert sum(t.name == "webhook-dispatcher" for t in threading.enumerate()) == 1


@pytest.mark.parametrize("case", ["deadline", "cancel"])
def test_attempt_boundaries(rx, store, make_dispatcher, tmp_path, monkeypatch, case):
    sub = store.create("http://a.test/h", EventFilter(), SECRET)
    if case == "deadline":
        monkeypatch.setattr(dispatcher_mod, "ATTEMPT_DEADLINE_S", 0.05)

        async def stuck(request):
            await asyncio.sleep(1)
            return httpx.Response(200)

        rx.post("http://a.test/h").mock(side_effect=stuck)
        d = make_dispatcher(policy=RetryPolicy(delays_s=(0.0,)))
        d.dispatch([event_at()])
        assert d.drain(5.0)
        records = read_log(tmp_path / "deliveries")
        assert records[0].error == "deadline" and records[0].outcome.value == "will_retry"
        assert records[-1].outcome.value == "gave_up" and len(records) == 2  # cancelled calls are not recorded by respx
    else:
        route = rx.post("http://a.test/h").respond(500)

        async def delete_then_return(delay):
            store.delete(sub.id)

        d = make_dispatcher(sleep=delete_then_return)
        d.dispatch([event_at()])
        assert d.drain(5.0)
        assert route.call_count == 1
        assert read_log(tmp_path / "deliveries")[-1].outcome.value == "cancelled"


def test_delivery_log_contents_and_unwritable_dir(rx, store, make_dispatcher, tmp_path, caplog):
    store.create("http://secret-host.test/token123", EventFilter(), SECRET)
    route = rx.post("http://secret-host.test/token123").mock(
        side_effect=[httpx.Response(503), httpx.Response(200)])
    fixed = datetime(2026, 11, 28, 14, 5, 12, 310000, tzinfo=UTC)
    d = make_dispatcher(now=lambda: fixed)
    event = event_at()
    d.dispatch([event])
    assert d.drain(5.0)
    log_file = tmp_path / "deliveries" / "deliveries-2026-11-28.jsonl"
    text = log_file.read_text()
    records = [DeliveryRecord.model_validate_json(line) for line in text.splitlines()]
    assert [r.outcome.value for r in records] == ["will_retry", "delivered"]
    assert records[0].http_status == 503 and records[0].error == "http_503" and records[0].retry_in_s == 1.0
    assert records[1].http_status == 200 and records[1].event_id == event.id
    for forbidden in (SECRET, "secret-host.test", "token123", event.summary):
        assert forbidden not in text

    blocked = tmp_path / "blocked"
    blocked.write_text("a regular file where the log directory should be")
    route.reset()
    route.mock(return_value=httpx.Response(200))
    d2 = make_dispatcher(log_dir=blocked)
    with caplog.at_level(logging.WARNING):
        d2.dispatch([event_at(1)])
        assert d2.drain(5.0)
    assert route.call_count == 1
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_close_and_end_to_end_via_app(rx, build_app, settings, make_dispatcher, store, caplog):
    app = build_app()
    event = event_at()
    route = rx.post("http://alerts.test/hook").respond(200)
    with TestClient(app, headers={"X-API-Key": "test-key-0123456789"}) as c:
        assert c.post("/v1/subscriptions", json={"url": "http://alerts.test/hook", "secret": SECRET}).status_code == 201
        d = app.state.dispatcher
        assert d.dispatch([event]) == 1 and d.drain(5.0)
        thread = d._thread
        assert thread is not None and thread.is_alive()
    (call,) = route.calls
    assert call.request.headers["X-Signature"] == sign(SECRET, call.request.content)
    assert not thread.is_alive()  # lifespan exit closed the dispatcher
    d.close()  # idempotent
    assert d.dispatch([event_at(1)]) == 0
    assert d._thread is thread  # no new thread after close
    dropped = [r for r in read_log(settings.data_dir / "deliveries") if r.outcome.value == "dropped"]
    assert len(dropped) == 1 and dropped[0].attempt == 0

    # close() on a never-started dispatcher, then dispatch: nothing starts
    idle = make_dispatcher()
    idle.close()
    assert idle.dispatch([event]) == 0 and idle._thread is None

    # a blocked delivery plus a short drain: close returns promptly and warns
    store.create("http://blocked.test/h", EventFilter(), SECRET)

    async def hang(request):
        await asyncio.sleep(30)
        return httpx.Response(200)

    rx.post("http://blocked.test/h").mock(side_effect=hang)
    stuck = make_dispatcher()
    stuck.dispatch([event_at(2)])
    with caplog.at_level(logging.WARNING):
        t0 = time.monotonic()
        stuck.close(drain_timeout_s=0.1)
    assert time.monotonic() - t0 < 3.0
    assert any("cancelled" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert stuck.pending == 0
