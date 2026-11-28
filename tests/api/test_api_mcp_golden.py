"""Golden MCP output: pins explain_event text and the query_events row, byte for byte.

The literals were captured from mcp_server.py before the shared-views refactor (T16a)."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from seclayer.api.mcp_server import mount_mcp
from seclayer.models import Evidence, EvidenceKind
from seclayer.testing import make_event

EVENT_ID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"

GOLDEN_EXPLAIN = (
    "airport_disruption: 14 aircraft holding at EKCH, 11.7x the 90-day norm\n"
    "Score: 0.87; confidence: 0.6.\n"
    "Baseline holds_per_hour: observed 14.0, expected 1.2, ratio 11.67, window 90 days.\n"
    f"Evidence ev1: kind=track, source=adsb.lol, captured_at=2026-11-28 14:05:00+00:00, sha256={SHA}, uri=evidence/{EVENT_ID}/ev1.geojson.\n"
    f"Evidence ev2: kind=coverage, source=adsb.fi, captured_at=2026-11-28 14:06:00+00:00, sha256={SHA}, uri=evidence/{EVENT_ID}/ev2.json.\n"
    "Event evidence supports the stated detection and does not establish attribution or intent."
)
GOLDEN_ROW_JSON = (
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


def _factory(app):
    def create(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                 headers=headers, timeout=timeout, auth=auth, follow_redirects=False)
    return create


def test_mcp_golden_explain_and_query_row(app, settings, seed):
    mount_mcp(app)
    seed(app, [golden_event()])

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    explain = await session.call_tool("explain_event", {"id": EVENT_ID})
                    assert explain.content[0].text == GOLDEN_EXPLAIN
                    query = await session.call_tool("query_events", {})
                    assert query.content[0].text == GOLDEN_ROW_JSON
                    assert len(query.content) == 1
    asyncio.run(run())
