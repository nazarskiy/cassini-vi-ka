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
                    assert {t.name for t in tools.tools} == {"query_events", "get_event", "explain_event", "compare_to_baseline", "get_evidence", "get_status", "find_facilities", "get_event_context", "find_hazards", "get_weather"}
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


_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


def _host_status(tmp_path, host, allowed):
    from pydantic import SecretStr

    app = create_app(Settings(_env_file=None, data_dir=tmp_path, api_key=SecretStr("k" * 16), mcp_allowed_hosts=allowed))
    mount_mcp(app)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as c:
                r = await c.post("/mcp", json=_INIT, headers={"X-API-Key": "k" * 16, "Host": host,
                                 "Accept": "application/json, text/event-stream"})
                return r.status_code
    return asyncio.run(run())


def test_mcp_lan_host_allowed_by_default(tmp_path):
    assert _host_status(tmp_path, "192.168.1.5", None) == 200


def test_mcp_allowed_hosts_setting_enforced(tmp_path):
    assert _host_status(tmp_path, "192.168.1.5", ["127.0.0.1:*"]) == 421
    assert _host_status(tmp_path, "127.0.0.1:8000", ["127.0.0.1:*"]) == 200


def test_mcp_allowed_hosts_env_parsing(monkeypatch):
    monkeypatch.setenv("SECLAYER_MCP_ALLOWED_HOSTS", "127.0.0.1:*, demo.example.com")
    assert Settings(_env_file=None).mcp_allowed_hosts == ["127.0.0.1:*", "demo.example.com"]


def test_mcp_query_events_empty_returns_text_block(app, settings):
    mount_mcp(app)

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("query_events", {"type": "airport_disruption"})
                    assert not result.isError
                    assert [b.text for b in result.content] == ["no events match the filter"]
                    assert result.structuredContent == {"result": []}
    asyncio.run(run())


def test_get_status_tool(app, settings):
    mount_mcp(app)

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool("get_status", {})
    result = asyncio.run(run())
    assert not result.isError
    body = json.loads(result.content[0].text)
    assert set(body) == {"generated_at", "feeds", "airfields", "ports"}
    assert result.structuredContent == body
    from seclayer.api.status import get_status_cached
    again = get_status_cached(app.state).model_dump(mode="json")
    assert again == body  # same cache as REST
