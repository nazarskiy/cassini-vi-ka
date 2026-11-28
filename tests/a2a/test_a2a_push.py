"""A2A push notifications: delivery, token, retries, bounds. Push receiver is an httpx.MockTransport (no network)."""

import asyncio
import functools
import logging
import threading
import uuid

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import new_text_part
from a2a.server.context import ServerCallContext
from a2a.server.tasks import InMemoryPushNotificationConfigStore
from a2a.types.a2a_pb2 import (CancelTaskRequest, GetTaskRequest, Message, Role, SendMessageConfiguration, SendMessageRequest,
                               TaskPushNotificationConfig, TaskState, TaskStatusUpdateEvent, TaskStatus)

import seclayer.a2a_agent.push as push_module
from seclayer.a2a_agent.mount import mount_a2a
from seclayer.a2a_agent.push import RetryingPushSender
from seclayer.api.app import create_app
from seclayer.models import EventType
from seclayer.testing import make_event

from test_a2a_watch import API_KEY, Session, _n_artifacts, _working, fire

S = TaskState
URL = "http://receiver.test/push"


class Receiver:
    """Thread-safe record of pushes; `behaviour(body, n_for_event)` returns a status code or raises."""

    def __init__(self, behaviour=None):
        self.requests = []
        self._lock = threading.Lock()
        self.behaviour = behaviour or (lambda body, n: 204)

    def handler(self, request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        with self._lock:
            self.requests.append((dict(request.headers), body))
            n = sum(1 for _, b in self.requests if _art_id(b) is not None and _art_id(b) == _art_id(body))
        return httpx.Response(self.behaviour(body, n))

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def artifact_bodies(self, event_id=None):
        return [b for _, b in list(self.requests) if _art_id(b) is not None and (event_id is None or _art_id(b) == event_id)]

    def statuses(self):
        return [b["statusUpdate"]["status"]["state"] for _, b in list(self.requests) if "statusUpdate" in b]


def _art_id(body):
    return body.get("artifactUpdate", {}).get("artifact", {}).get("artifactId")


def _push_req(text, token="tok-1"):
    return SendMessageRequest(
        message=Message(message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=[new_text_part(text)]),
        configuration=SendMessageConfiguration(
            return_immediately=True, task_push_notification_config=TaskPushNotificationConfig(url=URL, token=token)))


def _app(settings, receiver, delays=(0, 0, 0)):
    return create_app(settings, extensions=[functools.partial(mount_a2a, push_http_client=receiver.client(), push_delays_s=delays)])


async def _wait(pred, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "timeout"
        await asyncio.sleep(0.02)


def _aircraft(icao24="00ffee"):
    return make_event(type=EventType.watchlist_flight, icao24=icao24, airfield=None)


def run_push(settings, receiver, scenario, delays=(0, 0, 0)):
    app = _app(settings, receiver, delays)

    async def go():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                         headers={"X-API-Key": API_KEY}) as http:
                card = await A2ACardResolver(http, "http://127.0.0.1:8000").get_agent_card()
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
                await scenario(app, client)
    try:
        asyncio.run(go())
    finally:
        app.state.dispatcher.close(0.1)
    return app


async def _open(client, text="watch icao24 00ffee", token="tok-1"):
    replies = [sr async for sr in client.send_message(_push_req(text, token))]
    assert len(replies) == 1 and replies[0].WhichOneof("payload") == "task"
    return replies[0].task.id


def test_push_delivers_new_event_to_receiver(settings):
    rec = Receiver()
    ev = _aircraft()

    async def scenario(app, client):
        task_id = await _open(client)
        await _wait(lambda: "TASK_STATE_WORKING" in rec.statuses())
        t = threading.Thread(target=app.state.dispatcher.dispatch, args=([ev],))
        t.start()
        t.join()
        await _wait(lambda: rec.artifact_bodies(ev.id))
        headers, body = next((h, b) for h, b in rec.requests if _art_id(b) == ev.id)
        assert headers["x-a2a-notification-token"] == "tok-1"
        art = body["artifactUpdate"]["artifact"]
        assert art["parts"][1]["data"]["event"]["id"] == ev.id and body["artifactUpdate"]["taskId"] == task_id
        others = [b for _, b in rec.requests if _art_id(b) is None]
        assert others and all("artifactUpdate" not in b for b in others)
        assert any("task" in b for b in others) and "TASK_STATE_WORKING" in rec.statuses()
        await client.cancel_task(CancelTaskRequest(id=task_id))
    run_push(settings, rec, scenario)


def test_push_retries_then_succeeds(settings):
    rec = Receiver(lambda body, n: 500 if _art_id(body) and n <= 2 else 204)
    ev = _aircraft()

    async def scenario(app, client):
        task_id = await _open(client)
        await _wait(lambda: "TASK_STATE_WORKING" in rec.statuses())
        fire_dispatch(app, ev)
        await _wait(lambda: len(rec.artifact_bodies(ev.id)) == 3)
        await asyncio.sleep(0.2)
        assert len(rec.artifact_bodies(ev.id)) == 3
        assert (await client.get_task(GetTaskRequest(id=task_id))).status.state == S.TASK_STATE_WORKING
        await client.cancel_task(CancelTaskRequest(id=task_id))
    run_push(settings, rec, scenario)


def fire_dispatch(app, *events):
    t = threading.Thread(target=app.state.dispatcher.dispatch, args=(list(events),))
    t.start()
    t.join()


def test_push_gives_up_after_four_attempts(settings, caplog):
    bad, good = _aircraft(), _aircraft()
    rec = Receiver(lambda body, n: 500 if _art_id(body) == bad.id else 204)
    caplog.set_level(logging.WARNING, logger="seclayer.a2a_agent.push")

    async def scenario(app, client):
        task_id = await _open(client)
        await _wait(lambda: "TASK_STATE_WORKING" in rec.statuses())
        fire_dispatch(app, bad)
        await _wait(lambda: len(rec.artifact_bodies(bad.id)) == 4)
        await _wait(lambda: "gave up" in caplog.text)
        fire_dispatch(app, good)
        await _wait(lambda: len(rec.artifact_bodies(good.id)) == 1)
        await asyncio.sleep(0.2)
        assert len(rec.artifact_bodies(bad.id)) == 4
        assert (await client.get_task(GetTaskRequest(id=task_id))).status.state == S.TASK_STATE_WORKING
        await client.cancel_task(CancelTaskRequest(id=task_id))
    run_push(settings, rec, scenario)


def test_push_after_cancel_sends_canceled_status(settings):
    rec = Receiver()

    async def scenario(app, client):
        task_id = await _open(client)
        await _wait(lambda: "TASK_STATE_WORKING" in rec.statuses())
        await client.cancel_task(CancelTaskRequest(id=task_id))
        await _wait(lambda: "TASK_STATE_CANCELED" in rec.statuses())
    run_push(settings, rec, scenario)


def test_push_does_not_block_stream_and_same_artifact_on_both_channels(build_a2a_app, settings, live_server):
    def behaviour(body, n):
        raise httpx.ConnectTimeout("receiver down")

    rec = Receiver(behaviour)
    app = build_a2a_app(settings, push_http_client=rec.client(), push_delays_s=(0.5, 0.5, 0.5))
    base = live_server(app)
    e1, e2 = _aircraft(), _aircraft()

    async def go():
        async with Session(base) as s:
            req = _push_req("watch icao24 00ffee")
            req.configuration.return_immediately = False
            w = s.watch(req)
            await w.until(_working)
            loop = asyncio.get_running_loop()
            fire(app, e1, e2)
            await w.until(_n_artifacts(2), timeout=1.0)  # pushes are retrying in the background, the stream is not held up
            assert [a.artifact_id for a in w.artifacts()] == [e1.id, e2.id]
            await _wait(lambda: len(rec.artifact_bodies(e1.id)) >= 1)  # same artifact id on the push channel
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.close()
    asyncio.run(go())


def test_push_pending_cap(monkeypatch, caplog):
    monkeypatch.setattr(push_module, "MAX_PENDING_PUSHES", 3)
    caplog.set_level(logging.WARNING, logger="seclayer.a2a_agent.push")
    hits = []

    async def never_answers(request):
        hits.append(1)
        await asyncio.sleep(3600)

    async def go():
        store = InMemoryPushNotificationConfigStore()
        await store.set_info("t1", TaskPushNotificationConfig(url=URL, token="x"), ServerCallContext())
        client = httpx.AsyncClient(transport=httpx.MockTransport(never_answers))
        sender = RetryingPushSender(client, store, delays_s=(60, 60, 60))
        event = TaskStatusUpdateEvent(task_id="t1", status=TaskStatus(state=S.TASK_STATE_WORKING))
        for _ in range(4):
            await sender.send_notification("t1", event)
        assert sender.dropped == 1 and len(sender._tasks) == 3
        assert "backlog full" in caplog.text
        await asyncio.sleep(0.1)
        await asyncio.wait_for(sender.aclose(), 2.0)
        assert not sender._tasks
        await client.aclose()
    asyncio.run(go())
