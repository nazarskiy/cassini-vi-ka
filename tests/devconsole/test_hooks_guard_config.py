import hashlib
import hmac
import json
import logging
from pathlib import Path

import httpx
import pytest

from devconsole import app as app_module
from devconsole.app import create_app
from devconsole.settings import Settings, log_startup, warn_if_exposed
from pydantic import ValidationError

OK = lambda r: httpx.Response(200, json={})  # noqa: E731


async def test_a2a_push_receiver_records_raw_body_and_token(make_app):
    _a, client, traffic = make_app(OK)
    body = b'{"artifactUpdate":{"taskId":"t1"}}'
    r = await client.post("/console/hooks/a2a-push/abc123", content=body,
                          headers={"X-A2A-Notification-Token": "tok-1", "Authorization": "Bearer z"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    e = traffic.list(limit=1, include_body=True)[0]
    assert e["direction"] == "inbound" and e["channel"] == "a2a_push" and e["tag"] == "abc123"
    assert e["request_headers"]["x-a2a-notification-token"] == "tok-1"
    assert e["request_headers"]["authorization"] == "***"
    assert e["request_body"] == body.decode()
    assert e["path"] == "/console/hooks/a2a-push/abc123" and e["status"] == 200 and e["state"] == "done"


async def test_layer_webhook_receiver_body_is_byte_exact_for_hmac(make_app):
    _a, client, traffic = make_app(OK)
    raw = '{"subscription_id":"s","delivery_id":"d","event":{"summary":"naïve  ✓"}}'.encode()
    sig = hmac.new(b"secret-0123456789ab", raw, hashlib.sha256).hexdigest()
    r = await client.post("/console/hooks/layer/t1", content=raw, headers={"X-Signature": f"sha256={sig}"})
    assert r.status_code == 200
    e = traffic.list(limit=1, include_body=True)[0]
    again = hmac.new(b"secret-0123456789ab", e["request_body"].encode("utf-8"), hashlib.sha256).hexdigest()
    assert e["channel"] == "webhook" and e["request_headers"]["x-signature"] == f"sha256={again}"
    r = await client.post("/console/hooks/layer/t1", content=raw, headers={"X-Signature": "sha256=bad"})
    assert r.status_code == 200  # never verified server-side


async def test_hook_body_cap_413(make_app):
    _a, client, traffic = make_app(OK)
    r = await client.post("/console/hooks/layer/t1", content=b"a" * (2 * 1024 * 1024 + 1))
    assert r.status_code == 413
    e = traffic.list(limit=1, include_body=True)[0]
    assert e["status"] == 413 and e["request_body"] is None
    r = await client.post("/console/hooks/layer/t1", content=b"a" * (2 * 1024 * 1024))
    assert r.status_code == 200
    e = traffic.list(limit=1, include_body=True)[0]
    assert e["request_body_truncated"] is True and e["request_body_size"] == 2097152
    assert len(e["request_body"]) == 256 * 1024


async def test_hook_bad_tag_404(make_app):
    _a, client, _t = make_app(OK)
    assert (await client.post("/console/hooks/a2a-push/bad tag!", content=b"{}")).status_code == 404
    assert (await client.post("/console/hooks/layer/" + "a" * 65, content=b"{}")).status_code == 404


async def test_hook_non_utf8_body_b64(make_app):
    _a, client, traffic = make_app(OK)
    await client.post("/console/hooks/layer/t1", content=b"\xff\xfe{}")
    e = traffic.list(limit=1, include_body=True)[0]
    assert e["request_body"] is None and e["request_body_b64"] == "//57fQ=="


async def test_host_guard(make_app):
    _a, client, _t = make_app(OK)
    r = await client.get("/proxy/layer/v1/health", headers={"Host": "evil.example"})
    assert r.status_code == 421 and r.json()["code"] == "bad_host"
    r = await client.get("/proxy/layer/v1/health", headers={"Host": "[::1]:8300"})
    assert r.status_code == 200
    r = await client.get("/proxy/layer/v1/health", headers={"Host": "127.0.0.1.evil.example"})
    assert r.status_code == 421
    r = await client.get("/console/api/config", headers={"Host": "evil.example"})
    assert r.status_code == 421
    r = await client.post("/console/hooks/layer/t1", content=b"{}", headers={"Host": "evil.example"})
    assert r.status_code == 200
    r = await client.post("/proxy/layer/v1/x", content=b"{}", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"
    r = await client.post("/proxy/layer/v1/x", content=b"{}", headers={"Origin": "http://127.0.0.1:8300"})
    assert r.status_code == 200


async def test_config_never_leaks_secret(make_app):
    _a, client, traffic = make_app(
        OK, layer_api_key="srv-key-xyz", public_url="http://127.0.0.1:8300"
    )
    r = await client.get("/console/api/config")
    j = r.json()
    assert j["layer_key_configured"] is True and j["data_dir_configured"] is False
    assert j["push_url_base"] == "http://127.0.0.1:8300/console/hooks/a2a-push/"
    assert j["webhook_url_base"] == "http://127.0.0.1:8300/console/hooks/layer/"
    texts = [r.text]
    await client.get("/proxy/layer/v1/health")
    await client.get("/proxy/layer/metrics")
    texts.append((await client.get("/console/api/traffic?include=body")).text)
    texts.append((await client.get("/console/api/traffic/tr_00000001")).text)
    texts.append((await client.get("/console/api/traffic/tr_00000099")).text)
    assert not any("srv-key-xyz" in t for t in texts)


def test_settings_defaults_and_validation(caplog):
    s = Settings()
    assert (s.layer_url, s.alerts_url, s.public_url) == (
        "http://127.0.0.1:8000", "http://127.0.0.1:8100", "http://127.0.0.1:8300")
    assert (s.host, s.port, s.traffic_buffer, s.layer_api_key, s.layer_data_dir) == (
        "127.0.0.1", 8300, 500, None, None)
    assert Settings(layer_url="http://x:1/").layer_url == "http://x:1"
    for bad in ("ftp://x", "x", "http://"):
        with pytest.raises(ValidationError):
            Settings(layer_url=bad)
    with pytest.raises(ValidationError):
        Settings(traffic_buffer=5)
    lg = logging.getLogger("devconsole.test")
    with caplog.at_level(logging.INFO, logger="devconsole.test"):
        log_startup(Settings(), lg)
        assert not any(r.levelno == logging.WARNING for r in caplog.records)
        assert warn_if_exposed(Settings(host="0.0.0.0"), lg) is True
    assert any("no authentication" in r.message for r in caplog.records)


async def test_static_mounted_last(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>hi</html>")
    monkeypatch.setattr(app_module, "STATIC_DIR", tmp_path)
    app = create_app(Settings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8300") as c:
        r = await c.get("/")
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert (await c.get("/console/api/health")).json() == {"ok": True}
    monkeypatch.setattr(app_module, "STATIC_DIR", tmp_path / "missing")
    create_app(Settings())


async def test_static_entrypoint_files_exist():
    import re

    static = Path(app_module.__file__).parent / "static"
    index = static / "index.html"
    if not index.is_file():
        pytest.skip("static/index.html not present yet")
    mods = re.search(r"const mods = \[(.*?)\]", index.read_text(), re.S).group(1)
    names = [m.strip().strip('"') for m in mods.split(",") if m.strip()]
    wanted = [f"js/{n}.js" for n in names] + ["js/core.js", "js/sse.js", "js/jsonrpc.js", "styles.css"]
    app = create_app(Settings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8300") as c:
        for rel in wanted:
            r = await c.get("/" + rel)
            assert r.status_code == 200, rel
            ct = r.headers["content-type"]
            assert ("javascript" in ct) or ("css" in ct), (rel, ct)
