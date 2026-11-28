import json

import httpx
import pytest

from conftest import raw_asgi_get

H_OK = lambda req: httpx.Response(200, json={"ok": True})  # noqa: E731


@pytest.mark.parametrize(
    "raw",
    [
        b"/proxy/layer/metrics",
        b"/proxy/layer/../etc/passwd",
        b"/proxy/layer/%2e%2e/x",
        b"/proxy/layer/v1/./events",
        b"/proxy/layer//evil.test/x",
        b"/proxy/layer/http:/evil.test",
        b"/proxy/layer/mcp%0A",
        b"/proxy/layer/v1%5Cevents",
        b"/proxy/layer/",
        b"/proxy/alerts/hooks/layer",
    ],
)
async def test_proxy_allowlist_404(make_app, raw):
    calls = []
    app, _client, traffic = make_app(lambda r: calls.append(r) or httpx.Response(200))
    status, _h, body = await raw_asgi_get(app, raw)
    assert status == 404, raw
    assert json.loads(body)["code"] == "not_proxied"
    assert calls == []
    entry = traffic.list(limit=1)[0]
    assert entry["channel"] == "other" and entry["state"] == "error" and entry["status"] == 404


async def test_upstream_path_is_reencoded(make_app):
    seen = []
    _app, client, _t = make_app(lambda r: seen.append(r) or httpx.Response(200, json={}))
    await client.get("/proxy/layer/v1/a%3Fb%23c/events?x=1&x=2")
    assert seen[0].url.raw_path == b"/v1/a%3Fb%23c/events?x=1&x=2"
    await client.get("/proxy/layer/v1/events?type=a&type=b")
    assert seen[1].url.raw_path == b"/v1/events?type=a&type=b"


@pytest.mark.parametrize(
    "path,upstream_path",
    [
        ("/proxy/layer/v1/events?type=airport_disruption&limit=5", b"/v1/events?type=airport_disruption&limit=5"),
        ("/proxy/layer/mcp", b"/mcp"),
        ("/proxy/layer/a2a", b"/a2a"),
        ("/proxy/layer/.well-known/agent-card.json", b"/.well-known/agent-card.json"),
        ("/proxy/layer/openapi.json", b"/openapi.json"),
        ("/proxy/layer/docs", b"/docs"),
        ("/proxy/alerts/api/alerts", b"/api/alerts"),
    ],
)
async def test_proxy_allows_listed_paths(make_app, path, upstream_path):
    seen = []
    _app, client, _t = make_app(
        lambda r: seen.append(r) or httpx.Response(200, json={}),
        lambda r: seen.append(r) or httpx.Response(200, json={}),
    )
    r = await client.get(path)
    assert r.status_code == 200
    assert seen[0].url.raw_path == upstream_path


async def test_key_injection_when_browser_sends_none(make_app):
    seen = []
    _a, client, _t = make_app(lambda r: seen.append(r) or httpx.Response(200, json={}))
    await client.get("/proxy/layer/v1/health")
    assert seen[0].headers["x-api-key"] == "srv-key"


async def test_browser_key_overrides_server_key(make_app):
    seen = []
    _a, client, _t = make_app(lambda r: seen.append(r) or httpx.Response(200, json={}))
    await client.get("/proxy/layer/v1/health", headers={"X-API-Key": "browser-key"})
    assert seen[0].headers["x-api-key"] == "browser-key"
    assert "srv-key" not in str(seen[0].headers)


async def test_alerts_upstream_gets_no_key(make_app):
    seen = []
    _a, client, _t = make_app(
        H_OK, lambda r: seen.append(r) or httpx.Response(200, json={})
    )
    await client.get("/proxy/alerts/api/status", headers={"X-API-Key": "browser-key"})
    assert "x-api-key" not in seen[0].headers


async def test_header_allowlist_and_hop_by_hop(make_app):
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(
            200, json={},
            headers={
                "Mcp-Session-Id": "s9", "X-Sha256": "abc", "Content-Disposition": "inline",
                "Location": "http://layer.test/v1/x", "Set-Cookie": "a=b", "X-Secret-Thing": "1",
            },
        )

    _a, client, _t = make_app(handler)
    r = await client.get(
        "/proxy/layer/v1/events",
        headers={
            "Cookie": "c=1", "Origin": "http://127.0.0.1:8300", "Authorization": "Bearer x",
            "Connection": "keep-alive", "Accept-Encoding": "gzip", "Mcp-Session-Id": "s1",
            "A2A-Version": "1.0", "Last-Event-ID": "7",
        },
    )
    h = seen[0].headers
    for dropped in ("cookie", "origin", "authorization", "referer"):
        assert dropped not in h
    assert h["accept-encoding"] == "identity"
    assert h["mcp-session-id"] == "s1" and h["a2a-version"] == "1.0" and h["last-event-id"] == "7"
    assert h["host"] == "layer.test"
    assert r.headers["mcp-session-id"] == "s9" and r.headers["x-sha256"] == "abc"
    assert r.headers["content-disposition"] == "inline"
    assert r.headers["location"] == "/proxy/layer/v1/x"
    assert "set-cookie" not in r.headers and "x-secret-thing" not in r.headers


async def test_redaction_in_traffic(make_app):
    seen = []
    _a, client, traffic = make_app(lambda r: seen.append(r) or httpx.Response(200, json={"ok": 1}))
    await client.get(
        "/proxy/layer/v1/health", headers={"X-API-Key": "browser-key", "Authorization": "Bearer x"}
    )
    e = traffic.list(limit=1)[0]
    assert e["request_headers"]["x-api-key"] == "***" and e["key_injected"] is False
    assert "authorization" not in e["request_headers"]  # not forwarded

    await client.get("/proxy/layer/v1/health")
    e = traffic.list(limit=1)[0]
    assert e["request_headers"]["x-api-key"] == "***" and e["key_injected"] is True
    assert seen[1].headers["x-api-key"] == "srv-key"

    sub = b'{"url":"http://x","filter":{},"secret":"s3cretsecretsecret1"}'
    await client.post("/proxy/layer/v1/subscriptions", content=sub,
                      headers={"Content-Type": "application/json"})
    assert seen[2].content == sub
    full = traffic.list(limit=1, include_body=True)[0]
    assert '"secret":"***"' in full["request_body"] and "s3cretsecret" not in full["request_body"]

    rpc = json.dumps({"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {
        "configuration": {"taskPushNotificationConfig": {"url": "http://c", "token": "tok-9"}}}}).encode()
    await client.post("/proxy/layer/a2a", content=rpc, headers={"Content-Type": "application/json"})
    assert seen[3].content == rpc
    full = traffic.list(limit=1, include_body=True)[0]
    assert '"token":"***"' in full["request_body"] and "tok-9" not in full["request_body"]

    blob = json.dumps([traffic.list(limit=50, include_body=True), traffic.get("tr_00000001")])
    assert "browser-key" not in blob and "srv-key" not in blob
    r = await client.get("/console/api/traffic?include=body")
    assert "browser-key" not in r.text and "srv-key" not in r.text
    r = await client.get("/console/api/traffic/tr_00000001")
    assert "browser-key" not in r.text and "srv-key" not in r.text


async def test_upstream_unreachable_502(make_app):
    def boom(r):
        raise httpx.ConnectError("nope")

    _a, client, traffic = make_app(boom)
    r = await client.get("/proxy/layer/v1/health")
    assert r.status_code == 502 and r.json()["code"] == "upstream_unavailable"
    e = traffic.list(limit=1)[0]
    assert e["state"] == "error" and e["status"] == 502


async def test_jsonrpc_parsed_for_a2a_and_mcp(make_app):
    _a, client, traffic = make_app(
        lambda r: httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {"task": {}}})
    )
    await client.post("/proxy/layer/a2a", content=b'{"jsonrpc":"2.0","id":"1","method":"SendMessage","params":{}}')
    await client.post("/proxy/layer/mcp", content=b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
    await client.post("/proxy/layer/a2a", content=b"not json at all")
    e3, e2, e1 = traffic.list(limit=3)
    assert (e1["channel"], e1["jsonrpc"]) == ("a2a", {"method": "SendMessage", "id": "1"})
    assert (e2["channel"], e2["jsonrpc"]) == ("mcp", {"method": "tools/list", "id": 2})
    assert e3["jsonrpc"] is None
    assert e1["jsonrpc_response"] == {"error": None, "result_keys": ["task"]}


async def test_body_truncation_and_binary(make_app):
    big = b'"' + b"a" * (200 * 1024 - 2) + b'"'

    def handler(r):
        if r.url.path == "/v1/big":
            return httpx.Response(200, content=big, headers={"content-type": "application/json"})
        if r.url.path == "/v1/img":
            return httpx.Response(200, content=b"\x89PNG" * 10, headers={"content-type": "image/png"})
        return httpx.Response(200)

    _a, client, traffic = make_app(handler)
    r = await client.get("/proxy/layer/v1/big")
    assert r.content == big
    e = traffic.get("tr_00000001")
    assert len(e["response_body"].encode()) == 64 * 1024
    assert e["response_body_truncated"] is True and e["response_body_size"] == 204800
    r = await client.get("/proxy/layer/v1/img")
    assert len(r.content) == 40
    e = traffic.get("tr_00000002")
    assert e["binary"] is True and e["response_body"] is None and e["response_body_size"] == 40
    r = await client.post("/proxy/layer/v1/x", content=b"x" * (8 * 1024 * 1024 + 1))
    assert r.status_code == 413 and r.json()["code"] == "body_too_large"


async def test_request_header_forwards_even_when_alerts(make_app):
    _a, client, traffic = make_app(H_OK)
    await client.get("/proxy/alerts/api/status")
    e = traffic.list(limit=1)[0]
    assert e["upstream"] == "alerts" and e["channel"] == "rest" and e["key_injected"] is False


@pytest.mark.parametrize(
    "p", ["v1/airfields", "v1/airfields/catalog", "v1/airfields/EKCH", "v1/ports", "v1/ports/catalog", "v1/ports/FIHEL"]
)
def test_proxy_allows_site_paths(p):
    from devconsole.proxy import path_allowed

    assert path_allowed("layer", p)


@pytest.mark.parametrize(
    "method,path,body",
    [("POST", "/proxy/layer/v1/airfields", b'{"icao":"EFHK"}'), ("DELETE", "/proxy/layer/v1/airfields/EFHK", b"")],
)
async def test_proxy_forwards_site_writes(make_app, method, path, body):
    seen = []
    _app, client, _t = make_app(lambda r: seen.append(r) or httpx.Response(201 if body else 204))
    r = await client.request(method, path, content=body, headers={"Content-Type": "application/json"})
    assert r.status_code in (201, 204)
    assert seen[0].method == method and seen[0].content == body
    assert seen[0].url.raw_path == path.removeprefix("/proxy/layer").encode()
    assert seen[0].headers["x-api-key"] == "srv-key"


async def test_site_routes_allowed_and_forwarded(make_app):
    seen = []

    def handler(req):
        seen.append(req)
        if req.method == "DELETE":
            return httpx.Response(204)
        if req.method == "POST":
            return httpx.Response(201, json={"locode": "FIKTK"})
        return httpx.Response(200, json=[])

    _app, client, traffic = make_app(handler)
    assert (await client.get("/proxy/layer/v1/status")).status_code == 200
    assert (await client.get("/proxy/layer/v1/ports/catalog?q=hel&limit=10")).status_code == 200
    r = await client.post("/proxy/layer/v1/ports", json={"locode": "FIKTK", "name": "Kotka", "point": [26.95, 60.46]})
    assert r.status_code == 201 and r.json() == {"locode": "FIKTK"}
    r = await client.delete("/proxy/layer/v1/airfields/EKCH")
    assert r.status_code == 204 and r.content == b""
    assert [(s.method, s.url.raw_path) for s in seen] == [
        ("GET", b"/v1/status"), ("GET", b"/v1/ports/catalog?q=hel&limit=10"), ("POST", b"/v1/ports"), ("DELETE", b"/v1/airfields/EKCH"),
    ]
    assert json.loads(seen[2].content)["locode"] == "FIKTK"
    assert all(s.headers["x-api-key"] == "srv-key" for s in seen)
    entries = traffic.list(limit=10)
    assert len(entries) == 4 and all(e["upstream"] == "layer" for e in entries)


@pytest.mark.parametrize("raw", [b"/proxy/layer/v1/ports/..%2f..%2fmetrics", b"/proxy/layer/v1/ports/%2e%2e"])
async def test_site_ids_with_traversal_rejected(make_app, raw):
    calls = []
    app, _client, _t = make_app(lambda r: calls.append(r) or httpx.Response(200))
    status, _h, body = await raw_asgi_get(app, raw)
    assert status == 404 and json.loads(body)["code"] == "not_proxied"
    assert calls == []
