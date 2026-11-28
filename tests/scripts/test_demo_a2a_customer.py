import importlib.util
import json
import socket
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "demo_a2a_customer", Path(__file__).resolve().parents[2] / "scripts" / "demo_a2a_customer.py")
demo = importlib.util.module_from_spec(_spec)
sys.modules["demo_a2a_customer"] = demo
_spec.loader.exec_module(demo)

EVENT = {"id": "evt_A", "type": "watchlist_flight", "subject": {"icao24": "00ffee"}, "score": 0.7,
         "confidence": 0.9, "summary": "SYNTHETIC: XX-SYN01"}


def _artifact_body(event=EVENT):
    return {"artifactUpdate": {"taskId": "t", "artifact": {"artifactId": event["id"], "name": "event", "parts": [
        {"text": "watchlist_flight: SYNTHETIC"}, {"data": {"event": event}}]}}}


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    real = socket.create_connection

    def guard(address, *a, **kw):
        assert address[0] in ("127.0.0.1", "localhost"), f"non-loopback connect to {address}"
        return real(address, *a, **kw)
    monkeypatch.setattr(socket, "create_connection", guard)


def test_extract_event():
    assert demo.extract_event(_artifact_body()) == EVENT
    assert demo.extract_event({"task": {"id": "t"}}) is None
    assert demo.extract_event({"statusUpdate": {"status": {"state": "TASK_STATE_WORKING"}}}) is None
    assert demo.extract_event({"artifactUpdate": {"artifact": {"parts": [{"text": "x"}, {"data": {"n": 1}}]}}}) is None
    assert demo.extract_event({}) is None
    assert demo.event_id(EVENT) == "evt_A"


def test_deduper_and_bound():
    d = demo.Deduper()
    assert d.seen("evt_A") is False
    assert d.seen("evt_A") is True
    assert d.seen("evt_B") is False
    for i in range(5000):
        d.seen(f"e{i}")
    assert d.seen("evt_A") is False  # oldest forgotten


def test_token_ok():
    assert demo.token_ok({"X-A2A-Notification-Token": "s3"}, "s3") is True
    assert demo.token_ok({"X-A2A-Notification-Token": "bad"}, "s3") is False
    assert demo.token_ok({}, "s3") is False
    assert demo.token_ok({"x-a2a-notification-token": "s3"}, "s3") is True
    assert demo.token_ok({"X-A2A-Notification-Token": "é"}, "s3") is False


def test_format_event():
    text = demo.format_event(EVENT, "push", now=datetime(2026, 11, 28, 12, 31, 7))
    first, second = text.split("\n")
    assert first == ("[12:31:07] EVENT evt_A watchlist_flight icao24=00ffee score=0.70 conf=0.90 via=push")
    assert second == "    SYNTHETIC: XX-SYN01"
    bare = demo.format_event({"id": "evt_B", "type": "airport_disruption"}, "stream")
    assert "icao24" not in bare and "score=-" in bare and "via=stream" in bare


def test_parse_args_defaults_and_env(monkeypatch):
    monkeypatch.delenv("SECLAYER_URL", raising=False)
    monkeypatch.setenv("SECLAYER_API_KEY", "k-env")
    a = demo.parse_args([])
    assert (a.mode, a.icao24, a.receiver_port, a.duration_s, a.max_events) == ("push", "00ffee", 8320, 300.0, 0)
    assert a.api_key == "k-env" and a.layer == "http://127.0.0.1:8000" and a.no_queries is False
    assert demo.parse_args(["--api-key", "k", "--icao24", "4B1814", "--layer", "http://h:1/"]).icao24 == "4b1814"


@pytest.mark.parametrize("argv", [["--mode", "bogus"], ["--icao24", "xyz"], ["--icao24", "12345"]])
def test_parse_args_rejects(monkeypatch, argv):
    monkeypatch.setenv("SECLAYER_API_KEY", "k")
    with pytest.raises(SystemExit) as e:
        demo.parse_args(argv)
    assert e.value.code == 2


def test_parse_args_missing_key(monkeypatch):
    monkeypatch.delenv("SECLAYER_API_KEY", raising=False)
    with pytest.raises(SystemExit) as e:
        demo.parse_args([])
    assert e.value.code == 2


@pytest.fixture
def receiver():
    got = []
    srv = demo.make_receiver("tok", got.append, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", got
    srv.shutdown()
    srv.server_close()


def _post(base, path, body, token="tok"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers[demo.TOKEN_HEADER] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_receiver(receiver):
    base, got = receiver
    assert _post(base, demo.PUSH_PATH, _artifact_body()) == 204
    assert got == [EVENT]
    assert _post(base, demo.PUSH_PATH, _artifact_body(), token="wrong") == 401
    assert _post(base, demo.PUSH_PATH, _artifact_body(), token=None) == 401
    assert _post(base, demo.PUSH_PATH, b"not json") == 400
    assert _post(base, demo.PUSH_PATH, {"task": {"id": "t"}}) == 204
    assert _post(base, demo.PUSH_PATH, _artifact_body()) == 204  # duplicate: dedupe is the callback's job
    assert _post(base, "/other", _artifact_body()) == 404
    assert got == [EVENT, EVENT]


def test_render_card_and_task_helpers():
    from a2a.helpers.proto_helpers import new_data_part, new_text_part
    from a2a.types.a2a_pb2 import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill, APIKeySecurityScheme,
                                   SecurityScheme, Task, TaskState)
    card = AgentCard(
        name="Security Event Layer", version="0.1.0",
        supported_interfaces=[AgentInterface(url="http://x/a2a", protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=True, push_notifications=True),
        security_schemes={"apiKey": SecurityScheme(api_key_security_scheme=APIKeySecurityScheme(
            location="header", name="X-API-Key"))},
        skills=[AgentSkill(id="watch", name="w", description="d", examples=["watch icao24 4b1814"]),
                AgentSkill(id="explain_event", name="e", description="d")])
    lines = demo.render_card(card)
    assert lines[0] == ("Security Event Layer 0.1.0 @ http://x/a2a  streaming=True push=True  "
                        "auth=apiKey(header X-API-Key)")
    assert lines[1:] == ["  skill watch - watch icao24 4b1814", "  skill explain_event - "]
    task = Task(id="t")
    task.status.state = TaskState.TASK_STATE_COMPLETED
    art = task.artifacts.add(name="events")
    art.parts.extend([new_text_part("1 event(s), newest first:\n- evt"), new_data_part({"count": 1, "events": []})])
    assert demo.describe_query_reply(task) == "count=1 | 1 event(s), newest first:"
    task2 = Task(id="t2")
    task2.status.state = TaskState.TASK_STATE_INPUT_REQUIRED
    task2.status.message.parts.append(new_text_part("watch is not enabled on this server"))
    assert demo.watch_not_enabled(task2) and not demo.watch_not_enabled(task)
    assert demo.describe_query_reply(task2).startswith("TASK_STATE_INPUT_REQUIRED: watch is not enabled")
