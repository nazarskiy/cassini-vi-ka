"""Protocol-level tests for the authenticated MCP endpoint."""

import asyncio
import json
import hashlib

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from seclayer.api.app import create_app
from seclayer.api.mcp_server import mount_mcp
from seclayer.config import Settings
from seclayer.models import new_event_id
from seclayer.testing import make_event


def _factory(app):
    def create(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                 headers=headers, timeout=timeout, auth=auth, follow_redirects=False)
    return create


def test_mcp_protocol_and_tools(app, settings, seed):
    mount_mcp(app)
    ev = make_event(id=new_event_id(), summary="test event")
    seed(app, [ev])

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    assert {t.name for t in tools.tools} == {"query_events", "get_event", "explain_event", "compare_to_baseline", "get_evidence"}
                    result = await session.call_tool("get_event", {"id": ev.id})
                    assert json.loads(result.content[0].text)["id"] == ev.id
                    query = await session.call_tool("query_events", {"type": "airport_disruption", "limit": 10})
                    rows = [json.loads(block.text) for block in query.content]
                    assert [row["id"] for row in rows] == [ev.id]
                    assert set(rows[0]) == {"id", "type", "time", "subject", "score", "confidence", "summary"}
                    assert (await session.call_tool("query_events", {"limit": 101})).isError
    asyncio.run(run())


def test_mcp_auth_and_exact_route(app, settings):
    mount_mcp(app)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000", follow_redirects=False) as c:
            response = await c.post("/mcp", json={})
            assert response.status_code == 401
            response = await c.post("/mcp/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()}, json={})
            assert response.status_code == 404
            response = await c.post("/sse", headers={"X-API-Key": settings.api_key.get_secret_value()}, json={})
            assert response.status_code == 404
            response = await c.post("/mcp", headers={"X-API-Key": "wrong"}, json={})
            assert response.status_code == 401
    asyncio.run(run())


def test_mcp_fails_closed_without_configured_key(tmp_path):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, api_key=None))
    mount_mcp(app)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as c:
            response = await c.post("/mcp", headers={"X-API-Key": "anything"}, json={})
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "auth_not_configured"
    asyncio.run(run())


def test_mcp_returns_verified_evidence(app, settings, seed):
    from seclayer.models import EvidenceKind

    data = b'{"verified":true}'
    evidence = app.state.evidence_store.put_bytes(data, kind=EvidenceKind.watchlist_hit, ext="json",
                                                  source="unit-test", captured_at=make_event().time.start,
                                                  evidence_id="ev-test")
    event = make_event(id=new_event_id(), evidence=[evidence])
    seed(app, [event])
    mount_mcp(app)

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("get_evidence", {"event_id": event.id, "evidence_id": evidence.id})
                    metadata = json.loads(result.content[0].text)
                    assert metadata["sha256"] == hashlib.sha256(data).hexdigest()
                    assert result.content[1].text == data.decode()
                    path = app.state.evidence_store.resolve(evidence.uri)
                    path.write_bytes(b'{"verified":false}')
                    corrupt = await session.call_tool("get_evidence", {"event_id": event.id, "evidence_id": evidence.id})
                    assert corrupt.isError and "evidence_integrity_error" in corrupt.content[0].text
    asyncio.run(run())
