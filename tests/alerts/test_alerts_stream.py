"""SSE and Slack notification behavior."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from alertsapp.models import Alert
from alertsapp.notify import AlertBroker, format_alert_line, sse_frames
from alertsapp.notify import SlackNotifier
from alertsapp.storage import AlertStore


def _alert(tmp_path, summary="Holding <&>\ntext"):
    from alertsapp.models import RuleCreate
    from alertsapp.storage import RuleStore

    rules = RuleStore(tmp_path / "rules.json")
    rule = rules.create(RuleCreate(name="Rule", channels=["feed"]))
    return AlertStore(tmp_path / "alerts.json").add(rule, "evt_01KAZ5R3R80000000000000000", {"summary": summary, "score": 0.8, "confidence": 0.6})


def test_slack_line_escapes_and_flattens(tmp_path):
    alert = _alert(tmp_path)
    assert format_alert_line(alert) == "[Rule] Holding &lt;&amp;&gt; text (score 0.80, confidence 0.60)"


@pytest.mark.asyncio
async def test_sse_replay_and_unsubscribe(tmp_path):
    alert = _alert(tmp_path)
    store = AlertStore(tmp_path / "alerts.json")
    broker = AlertBroker()
    generator = sse_frames(broker, store, last_event_id="alr_01KAZ5R3R80000000000000000", keepalive_s=0.01)
    assert await generator.__anext__() == "retry: 3000\n\n"
    frame = await generator.__anext__()
    assert alert.id in frame
    await generator.aclose()
    assert not broker._queues


@pytest.mark.asyncio
async def test_slack_retries_once_without_network(tmp_path, monkeypatch):
    alert = _alert(tmp_path)
    requests = []

    async def response(request):
        requests.append(request)
        status = 500 if len(requests) == 1 else 200
        return httpx.Response(status, request=request)

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("alertsapp.notify.asyncio.sleep", no_wait)
    client = httpx.AsyncClient(transport=httpx.MockTransport(response))
    notifier = SlackNotifier("https://hooks.invalid/test", client=client)
    await notifier._send(alert)
    assert len(requests) == 2
    assert requests[0].read() == requests[1].read()
    assert b"Holding" in requests[0].read()
    await notifier.aclose()
