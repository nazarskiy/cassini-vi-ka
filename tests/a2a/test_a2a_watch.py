"""A2A watch skill over streaming (real uvicorn server, real SDK clients)."""

import asyncio
import threading
import uuid

import httpx
import pytest
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import new_data_part, new_text_part
from a2a.types.a2a_pb2 import CancelTaskRequest, GetTaskRequest, Message, Role, SendMessageRequest, SubscribeToTaskRequest, TaskState
from google.protobuf.json_format import MessageToDict

from seclayer.a2a_agent.watches import WatchRegistry
from seclayer.config import Settings
from seclayer.models import EventType
from seclayer.testing import make_event

API_KEY = "test-key-0123456789"
S = TaskState


def _req(*parts) -> SendMessageRequest:
    return SendMessageRequest(message=Message(message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=list(parts)))


def _aircraft(icao24="00ffee", **kw):
    return make_event(type=EventType.watchlist_flight, icao24=icao24, airfield=None, **kw)


def fire(app, *events):
    """Commit like the live runner, then dispatch from a separate thread."""
    committed = app.state.event_store.append_new(list(events))
    t = threading.Thread(target=app.state.dispatcher.dispatch, args=(committed,))
    t.start()
    t.join()


class Session:
    """HTTP client, card and SDK client against a live server."""

    def __init__(self, base_url):
        self.base_url = base_url

    async def __aenter__(self):
        self.http = httpx.AsyncClient(headers={"X-API-Key": API_KEY}, timeout=30)
        card = await A2ACardResolver(self.http, self.base_url).get_agent_card()
        card.supported_interfaces[0].url = f"{self.base_url}/a2a"  # the card advertises the settings port, not the ephemeral one
        self.client = ClientFactory(ClientConfig(httpx_client=self.http, streaming=True)).create(card)
        return self

    async def __aexit__(self, *exc):
        await self.client.close()
        await self.http.aclose()

    def watch(self, request):
        return Watcher(self.client.send_message(request))


class Watcher:
    def __init__(self, stream):
        self.responses = []
        self.done = asyncio.Event()
        self._task = asyncio.get_running_loop().create_task(self._pump(stream))

    async def _pump(self, stream):
        try:
            async for sr in stream:
                self.responses.append(sr)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # surfaces in assertions via .error
            self.error = exc
        finally:
            self.done.set()

    error = None

    async def until(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            hit = pred(self)
            if hit:
                return hit
            await asyncio.sleep(0.02)
        raise AssertionError(f"timeout; responses={[r.WhichOneof('payload') for r in self.responses]} error={self.error!r}")

    @property
    def task_id(self):
        for r in self.responses:
            kind = r.WhichOneof("payload")
            if kind == "task":
                return r.task.id
            if kind == "status_update":
                return r.status_update.task_id
        return None

    def states(self):
        out = []
        for r in self.responses:
            kind = r.WhichOneof("payload")
            if kind == "status_update":
                out.append(r.status_update.status.state)
            elif kind == "task":
                out.append(r.task.status.state)
        return out

    def artifacts(self):
        return [r.artifact_update.artifact for r in self.responses if r.WhichOneof("payload") == "artifact_update"]

    def status_text(self):
        for r in reversed(self.responses):
            if r.WhichOneof("payload") == "status_update":
                return "".join(p.text for p in r.status_update.status.message.parts)
        return ""

    async def close(self):
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


def _working(w):
    return S.TASK_STATE_WORKING in w.states()


def _ended(w):
    return w.done.is_set()


def _n_artifacts(n):
    return lambda w: len(w.artifacts()) >= n


async def _wait_active(app, n, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while app.state.a2a_watches.active() != n:
        assert loop.time() < end, f"active={app.state.a2a_watches.active()} expected {n}"
        await asyncio.sleep(0.02)


def test_watch_stream_receives_event_dispatched_after_start(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            ev = _aircraft()
            fire(app, ev)
            await w.until(_n_artifacts(1))
            art = w.artifacts()[0]
            assert art.artifact_id == ev.id and art.name == "event"
            assert MessageToDict(art.parts[1])["data"]["event"]["id"] == ev.id
            assert MessageToDict(art)["metadata"]["event_id"] == ev.id
            assert app.state.a2a_watches.active() == 1
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.until(_ended)
            assert w.states()[-1] == S.TASK_STATE_CANCELED
            await _wait_active(app, 0)
            await w.close()
    asyncio.run(go())


def test_watch_filters_non_matching_events(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            fire(app, _aircraft("123456"))
            match = _aircraft()
            fire(app, match)
            await w.until(_n_artifacts(1))
            await asyncio.sleep(0.2)
            assert [a.artifact_id for a in w.artifacts()] == [match.id]
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.close()
    asyncio.run(go())


def test_watch_by_data_part_and_by_airfield(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_data_part({"skill": "watch", "filter": {"airfield": ["EKCH"]}})))
            await w.until(_working)
            ev = make_event()  # airport_disruption at EKCH
            fire(app, ev)
            await w.until(_n_artifacts(1))
            assert w.artifacts()[0].artifact_id == ev.id
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.close()
    asyncio.run(go())


def test_two_watches_both_receive(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w1 = s.watch(_req(new_text_part("watch icao24 00ffee")))
            w2 = s.watch(_req(new_text_part("watch")))
            await w1.until(_working)
            await w2.until(_working)
            ev = _aircraft()
            fire(app, ev)
            await w1.until(_n_artifacts(1))
            await w2.until(_n_artifacts(1))
            assert w1.artifacts()[0].artifact_id == w2.artifacts()[0].artifact_id == ev.id
            for w in (w1, w2):
                await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
                await w.close()
    asyncio.run(go())


def test_event_before_watch_not_delivered(app, live_server):
    base = live_server(app)
    old = _aircraft()
    fire(app, old)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            await asyncio.sleep(0.3)
            assert w.artifacts() == []
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.close()
    asyncio.run(go())


def test_cancel_unregisters_and_marks_canceled(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            task = await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            assert task.status.state == S.TASK_STATE_CANCELED
            await _wait_active(app, 0)
            fire(app, _aircraft())
            await asyncio.sleep(0.3)
            assert w.artifacts() == []
            got = await s.client.get_task(GetTaskRequest(id=w.task_id))
            assert got.status.state == S.TASK_STATE_CANCELED
            await w.close()
    asyncio.run(go())


def test_watch_cap(build_a2a_app, tmp_path, live_server):
    app = build_a2a_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY, a2a_max_watches=1))
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w1 = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w1.until(_working)
            w2 = s.watch(_req(new_text_part("watch icao24 4b1814")))
            await w2.until(_ended)
            assert w2.states()[-1] == S.TASK_STATE_REJECTED
            assert "too_many_watches" in w2.status_text()
            assert app.state.a2a_watches.active() == 1
            await s.client.cancel_task(CancelTaskRequest(id=w1.task_id))
            await _wait_active(app, 0)
            w3 = s.watch(_req(new_text_part("watch icao24 4b1814")))
            await w3.until(_working)
            await s.client.cancel_task(CancelTaskRequest(id=w3.task_id))
            for w in (w1, w2, w3):
                await w.close()
    asyncio.run(go())


def test_watch_ttl_completes(build_a2a_app, tmp_path, live_server):
    app = build_a2a_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY, a2a_watch_ttl_s=0.5))
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_ended, timeout=3.0)
            assert w.states()[-1] == S.TASK_STATE_COMPLETED
            assert "expired" in w.status_text()
            await _wait_active(app, 0)
            await w.close()
    asyncio.run(go())


def test_stream_disconnect_keeps_watch_and_resubscribe_works(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            task_id = w.task_id
            await w.close()  # drop the SSE connection
            got = await s.client.get_task(GetTaskRequest(id=task_id))
            assert got.status.state == S.TASK_STATE_WORKING
            assert app.state.a2a_watches.active() == 1
            w2 = Watcher(s.client.subscribe(SubscribeToTaskRequest(id=task_id)))
            await w2.until(lambda w: len(w.responses) >= 1)
            ev = _aircraft()
            fire(app, ev)
            await w2.until(_n_artifacts(1))
            assert w2.artifacts()[-1].artifact_id == ev.id
            await s.client.cancel_task(CancelTaskRequest(id=task_id))
            await w2.close()
    asyncio.run(go())


def test_publish_without_bound_loop_is_noop():
    reg = WatchRegistry(3)
    ev = _aircraft()
    reg.publish([ev])  # no loop bound
    loop = asyncio.new_event_loop()
    reg.bind_loop(loop)
    loop.close()
    reg.publish([ev])  # closed loop
    loop2 = asyncio.new_event_loop()
    reg.bind_loop(loop2)
    loop2.close()
    reg.bind_loop(None)
    reg.publish([ev])


def test_same_event_published_twice_delivered_once(app, live_server):
    base = live_server(app)

    async def go():
        async with Session(base) as s:
            w = s.watch(_req(new_text_part("watch icao24 00ffee")))
            await w.until(_working)
            ev = _aircraft()
            fire(app, ev)
            t = threading.Thread(target=app.state.dispatcher.dispatch, args=([ev],))  # again, bypassing the store
            t.start()
            t.join()
            await w.until(_n_artifacts(1))
            await asyncio.sleep(0.3)
            assert len(w.artifacts()) == 1
            await s.client.cancel_task(CancelTaskRequest(id=w.task_id))
            await w.close()
    asyncio.run(go())
