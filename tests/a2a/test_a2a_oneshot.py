"""One-shot A2A skills through the real SDK client over ASGITransport (non-streaming)."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import new_data_part, new_text_part
from a2a.types.a2a_pb2 import Message, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict

from seclayer.api.shared_views import compact_event_row
from seclayer.models import Evidence, EvidenceKind, EventType
from seclayer.testing import make_event

API_KEY = "test-key-0123456789"

EVENT_ID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
# Literals duplicated from tests/api/test_api_mcp_golden.py (captured from MCP before the refactor).
GOLDEN_EXPLAIN = (
    "airport_disruption: 14 aircraft holding at EKCH, 11.7x the 90-day norm\n"
    "Score: 0.87; confidence: 0.6.\n"
    "Baseline holds_per_hour: observed 14.0, expected 1.2, ratio 11.67, window 90 days.\n"
    f"Evidence ev1: kind=track, source=adsb.lol, captured_at=2026-11-28 14:05:00+00:00, sha256={SHA}, uri=evidence/{EVENT_ID}/ev1.geojson.\n"
    f"Evidence ev2: kind=coverage, source=adsb.fi, captured_at=2026-11-28 14:06:00+00:00, sha256={SHA}, uri=evidence/{EVENT_ID}/ev2.json.\n"
    "Event evidence supports the stated detection and does not establish attribution or intent."
)
GOLDEN_ROW = json.loads(
    f'{{"id":"{EVENT_ID}","type":"airport_disruption","time":{{"start":"2026-11-28T14:00:00Z"}},'
    '"subject":{"kind":"airfield","icao24":null,"registration":null,"callsign":null,"type_code":null,'
    '"operator":null,"airfield":"EKCH"},"score":0.87,"confidence":0.6,'
    '"summary":"14 aircraft holding at EKCH, 11.7x the 90-day norm"}'
)


def golden_event():
    base = make_event(id=EVENT_ID, start=datetime(2026, 11, 28, 14, 0, tzinfo=UTC), end=datetime(2026, 11, 28, 15, 0, tzinfo=UTC))
    ev2 = Evidence(id="ev2", kind=EvidenceKind.coverage, uri=f"evidence/{EVENT_ID}/ev2.json", sha256=SHA,
                   source="adsb.fi", captured_at=datetime(2026, 11, 28, 14, 6, tzinfo=UTC))
    return base.model_copy(update={"evidence": [*base.evidence, ev2]})


def _msg(*parts) -> SendMessageRequest:
    return SendMessageRequest(message=Message(message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=list(parts)))


def run_a2a(app, *requests):
    """Send each request in order through the SDK client; return the list of StreamResponse lists."""
    async def go():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                         headers={"X-API-Key": API_KEY}) as http:
                card = await A2ACardResolver(http, "http://127.0.0.1:8000").get_agent_card()
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
                out = []
                for req in requests:
                    out.append([sr async for sr in client.send_message(req)])
                return out
    return asyncio.run(go())


def final_task(responses):
    assert len(responses) == 1 and responses[0].WhichOneof("payload") == "task"
    return responses[0].task


def artifact_dicts(task):
    art = task.artifacts[0]
    return art.name, [MessageToDict(p) for p in art.parts]


def status_text(task):
    return "".join(p.text for p in task.status.message.parts)


def _seed(app, *events):
    app.state.event_store.append(list(events))


def test_query_by_data(app):
    a = make_event(type=EventType.airport_disruption)
    b = make_event(type=EventType.watchlist_flight, icao24="00ffee", airfield=None, start=datetime(2026, 11, 28, 15, 0, tzinfo=UTC))
    _seed(app, a, b)
    [resp] = run_a2a(app, _msg(new_data_part({"skill": "query_events", "filter": {"type": ["watchlist_flight"]}})))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert len(task.artifacts) == 1
    name, parts = artifact_dicts(task)
    assert name == "events"
    data = parts[1]["data"]
    assert data["count"] == 1 and len(data["events"]) == 1
    assert data["events"][0] == compact_event_row(b)
    assert data["truncated"] is False


def test_query_by_text_newest_first_and_limit(app):
    evs = [make_event(start=datetime(2026, 11, 28, 10, 0, tzinfo=UTC) + timedelta(hours=i)) for i in range(3)]
    _seed(app, *evs)
    [resp] = run_a2a(app, _msg(new_text_part("events limit 2")))
    task = final_task(resp)
    _, parts = artifact_dicts(task)
    data = parts[1]["data"]
    assert [r["id"] for r in data["events"]] == [e.id for e in sorted(evs, key=lambda e: e.id, reverse=True)[:2]]
    assert data["truncated"] is True and data["count"] == 2
    assert parts[0]["text"].startswith("2 event(s), newest first:\n- evt_")


def test_query_no_results(app):
    [resp] = run_a2a(app, _msg(new_text_part("events")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    _, parts = artifact_dicts(task)
    assert parts[0]["text"] == "no events match the filter"
    assert parts[1]["data"]["events"] == []


def test_explain_event_text_and_data_form(app):
    ev = golden_event()
    _seed(app, ev)
    r1, r2 = run_a2a(app, _msg(new_text_part(f"explain {EVENT_ID}")),
                     _msg(new_data_part({"skill": "explain_event", "id": EVENT_ID})))
    for resp in (r1, r2):
        task = final_task(resp)
        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        name, parts = artifact_dicts(task)
        assert name == "explanation"
        assert parts[0]["text"] == GOLDEN_EXPLAIN
        assert parts[1]["data"]["event"]["id"] == EVENT_ID


def test_explain_unknown_id(app):
    [resp] = run_a2a(app, _msg(new_text_part("explain evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YD")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert status_text(task).startswith("event_not_found")


def test_input_required_lists_examples(app):
    [resp] = run_a2a(app, _msg(new_text_part("show me suspicious planes")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "events at EKCH last 24h" in status_text(task)


def test_query_row_equals_golden_row(app):
    _seed(app, golden_event())
    [resp] = run_a2a(app, _msg(new_text_part("events")))
    _, parts = artifact_dicts(final_task(resp))
    assert parts[1]["data"]["events"][0] == GOLDEN_ROW


def test_blank_text_part(app):
    r_empty, r_space = run_a2a(app, _msg(new_text_part("")), _msg(new_text_part(" ")))
    assert len(r_empty) == 1 and r_empty[0].WhichOneof("payload") == "message"
    assert "events at EKCH last 24h" in "".join(p.text for p in r_empty[0].message.parts)
    assert final_task(r_space).status.state == TaskState.TASK_STATE_INPUT_REQUIRED


def test_query_by_data_port_filter(app):
    from seclayer.testing import make_vessel_event
    air, vessel = make_event(), make_vessel_event()
    _seed(app, air, vessel)
    [resp] = run_a2a(app, _msg(new_data_part({"skill": "query_events", "filter": {"port": ["fihmn"]}})))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    _, parts = artifact_dicts(task)
    data = parts[1]["data"]
    assert data["count"] == 1 and data["events"][0] == compact_event_row(vessel)
    assert data["filter"]["port"] == ["FIHMN"]


def test_query_by_data_bad_mmsi(app):
    [resp] = run_a2a(app, _msg(new_data_part({"skill": "query_events", "filter": {"mmsi": ["12"]}})))
    task = final_task(resp)
    assert task.status.state != TaskState.TASK_STATE_COMPLETED
    assert "mmsi" in status_text(task)


def test_watch_filter_accepts_domain():
    from seclayer.a2a_agent.parser import parse_message
    req = parse_message("", {"skill": "watch", "filter": {"domain": ["maritime"]}}, datetime(2026, 11, 28, tzinfo=UTC))
    assert req.skill == "watch" and req.filter.domain == ["maritime"]
