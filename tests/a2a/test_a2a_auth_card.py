import asyncio

import httpx

from seclayer.a2a_agent.mount import mount_a2a
from seclayer.api.mcp_server import mount_mcp
from seclayer.config import Settings

API_KEY = "test-key-0123456789"

RPC = {"jsonrpc": "2.0", "id": "1", "method": "SendMessage",
       "params": {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "events"}]}}}


def _req(app, method, path, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as c:
            return await c.request(method, path, **kw)
    return asyncio.run(go())


def test_card_is_public_and_declares_api_key(build_a2a_app, tmp_path):
    app = build_a2a_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY, a2a_public_url="https://layer.example.com/"))
    r = _req(app, "GET", "/.well-known/agent-card.json")
    assert r.status_code == 200
    card = r.json()
    scheme = card["securitySchemes"]["apiKey"]["apiKeySecurityScheme"]
    assert scheme["name"] == "X-API-Key" and scheme["location"] == "header"
    assert card["securityRequirements"]
    ids = {s["id"] for s in card["skills"]}
    assert {"query_events", "explain_event"} <= ids and "watch" not in ids
    assert card["supportedInterfaces"][0]["url"] == "https://layer.example.com/a2a"
    assert not card["capabilities"].get("streaming") and not card["capabilities"].get("pushNotifications")


def test_post_a2a_auth(build_a2a_app, tmp_path, app):
    assert _req(app, "POST", "/a2a", json=RPC).status_code == 401
    r = _req(app, "POST", "/a2a", json=RPC, headers={"X-API-Key": "wrong"})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_api_key"
    nokey = build_a2a_app(Settings(_env_file=None, data_dir=tmp_path / "n", api_key=None))
    r = _req(nokey, "POST", "/a2a", json=RPC, headers={"X-API-Key": "anything"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "auth_not_configured"


def test_card_default_url(build_a2a_app, tmp_path):
    app = build_a2a_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY, host="0.0.0.0", port=8210))
    card = _req(app, "GET", "/.well-known/agent-card.json").json()
    assert card["supportedInterfaces"][0]["url"] == "http://127.0.0.1:8210/a2a"


def test_other_endpoints_unchanged(build_a2a_app, tmp_path):
    from seclayer.api.app import create_app
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY), extensions=[mount_mcp, mount_a2a])
    try:
        assert _req(app, "GET", "/v1/health").status_code == 200
        assert _req(app, "GET", "/docs").status_code == 200
        assert _req(app, "POST", "/mcp", json={}).status_code == 401
        assert _req(app, "GET", "/v1/events").status_code == 401
    finally:
        app.state.dispatcher.close(0.1)


def test_legacy_method_name_rejected(app):
    body = dict(RPC, method="message/send")
    r = _req(app, "POST", "/a2a", json=body, headers={"X-API-Key": API_KEY, "A2A-Version": "1.0"})
    assert r.json()["error"]["code"] == -32601
