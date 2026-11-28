import logging
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from seclayer.airfields import MONITORED
from seclayer.config import Settings
from seclayer.ingest.status import IngestStatus, write_status
from seclayer.models import new_event_id, utcnow
from seclayer.testing import make_event

BASELINE_Q = "airfield=EKCH&metric=holds_per_hour"
PROTECTED = [
    "/v1/events",
    f"/v1/events/{new_event_id(datetime(2026, 11, 28, tzinfo=UTC))}",
    f"/v1/events/{new_event_id(datetime(2026, 11, 28, tzinfo=UTC))}/evidence/ev1",
    f"/v1/baselines?{BASELINE_Q}",
    "/v1/airfields",
    "/v1/airfields/catalog",
    "/v1/ports",
]


@pytest.mark.parametrize("path", PROTECTED)
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": "café".encode("latin-1")}], ids=["none", "wrong", "nonascii"])
def test_auth_matrix(anon, client, path, headers):
    r = anon.get(path, headers=headers)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_api_key"
    assert client.get(path).status_code != 401


def test_auth_open_routes_and_order(anon):
    for path in ("/v1/health", "/docs", "/openapi.json"):
        assert anon.get(path).status_code == 200
    # auth runs before validation
    assert anon.get("/v1/events?bbox=garbage").status_code == 401


@pytest.mark.parametrize("key", [None, SecretStr("   ")], ids=["unset", "blank"])
def test_fail_closed_without_key(tmp_path, build_app, caplog, key):
    with caplog.at_level(logging.WARNING):
        app = build_app(Settings(_env_file=None, data_dir=tmp_path, api_key=key))
    assert any(r.levelno == logging.WARNING and "SECLAYER_API_KEY" in r.getMessage() for r in caplog.records)
    with TestClient(app) as c:
        r = c.get("/v1/events", headers={"X-API-Key": "anything"})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "auth_not_configured"
        assert c.get("/v1/health").status_code == 200


def test_airfields_and_health(client, app, seed, settings, monkeypatch):
    items = client.get("/v1/airfields").json()
    assert [i["icao"] for i in items] == list(MONITORED) and len(items) == 7
    assert {k: items[0][k] for k in ("icao", "name", "point", "h3")} == {
        "icao": "EKCH", "name": "Copenhagen Kastrup Airport", "point": [12.656, 55.6179], "h3": "871f05818ffffff"}
    assert items[0]["radius_nm"] == 40.0 and items[0]["source"] == "seed" and items[0]["added_at"].endswith("Z")

    def health(last):
        monkeypatch.setattr("seclayer.api.routes.read_last_ingest_at", lambda d: last)
        return client.get("/v1/health").json()

    body = health(None)
    assert body == {"status": "degraded", "last_ingest_at": None, "events_total": 0}
    seed(app, [make_event(id=new_event_id(datetime(2026, 11, 28, 12, i, tzinfo=UTC))) for i in range(3)])
    now = utcnow()
    body = health(now - timedelta(seconds=10))
    assert set(body) == {"status", "last_ingest_at", "events_total"}
    assert body["status"] == "ok" and body["events_total"] == 3 and body["last_ingest_at"].endswith("Z")
    assert health(now - timedelta(minutes=10))["status"] == "degraded"
    assert health(now + timedelta(seconds=5))["status"] == "ok"

    monkeypatch.undo()  # real status file, no monkeypatch
    now = utcnow()
    write_status(settings.data_dir, IngestStatus(updated_at=now, last_ingest_at=now, last_provider="adsb.fi",
                                                 polls_ok=1, polls_failed=0, providers=[]))
    assert client.get("/v1/health").json()["status"] == "ok"


T12 = "2026-11-28T12:00:00Z"
T14 = "2026-11-28T14:00:00Z"


def test_baselines_ok(client, stub_baselines):
    r = client.get(f"/v1/baselines?airfield=ekch&metric=holds_per_hour&since={T12}&until={T14}")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"metric", "window_days", "series"}
    assert body["metric"] == "holds_per_hour" and body["window_days"] == 90
    series = body["series"]
    assert [p["t"] for p in series] == ["2026-11-28T12:00:00Z", "2026-11-28T13:00:00Z", "2026-11-28T14:00:00Z"]
    assert series[2] == {"t": "2026-11-28T14:00:00Z", "observed": 3.0, "expected": 0.0, "ratio": None}
    airfield, metric, since, until = stub_baselines.read.calls[-1]
    assert (airfield, metric) == ("EKCH", "holds_per_hour")
    assert since == datetime(2026, 11, 28, 12, tzinfo=UTC) and until == datetime(2026, 11, 28, 14, tzinfo=UTC)
    assert since.utcoffset() == timedelta(0) and until.tzinfo is not None


def test_baselines_defaults(client, stub_baselines):
    assert client.get(f"/v1/baselines?{BASELINE_Q}").status_code == 200
    _, _, since, until = stub_baselines.read.calls[-1]
    assert until - since == timedelta(hours=48)
    assert abs((utcnow() - until).total_seconds()) < 30


@pytest.mark.parametrize(
    "query,status,code",
    [
        (f"{BASELINE_Q}&since={T14}&until={T12}", 422, "invalid_range"),
        (f"{BASELINE_Q}&since=2026-10-01T00:00:00Z&until=2026-11-28T00:00:00Z", 422, "invalid_range"),
        (f"{BASELINE_Q}&since=2026-11-28T12:00:00", 422, "invalid_range"),
        ("airfield=XXXX&metric=holds_per_hour", 404, "airfield_not_found"),
        ("airfield=EKCH&metric=Bad-Metric", 422, "invalid_metric"),
        ("metric=holds_per_hour", 422, None),
        (f"{BASELINE_Q}&foo=1", 422, "unknown_parameter"),
    ],
)
def test_baselines_errors(client, query, status, code):
    r = client.get(f"/v1/baselines?{query}")
    assert r.status_code == status
    detail = r.json()["detail"]
    assert isinstance(detail, list) if code is None else detail["code"] == code


def test_baselines_unavailable_501(build_app, monkeypatch):
    monkeypatch.setitem(sys.modules, "seclayer.detectors.baselines", None)
    app = build_app(baselines=None)
    app.state.baselines = None
    with TestClient(app, headers={"X-API-Key": "test-key-0123456789"}) as c:
        r = c.get(f"/v1/baselines?{BASELINE_Q}")
    assert r.status_code == 501 and r.json()["detail"]["code"] == "baselines_unavailable"


def test_extension_hook_and_lifespan_hooks(build_app):
    calls, log = [], []

    @asynccontextmanager
    async def hook(app):
        log.append("start")
        yield
        log.append("stop")

    def ext(app):
        calls.append(app)
        sub = FastAPI()
        sub.get("/ping")(lambda: {"pong": True})
        app.mount("/mcp", sub)
        app.state.lifespan_hooks.append(hook)

    app = build_app(extensions=[ext])
    assert calls == [app]
    with TestClient(app) as c:
        assert log == ["start"]
        assert c.get("/mcp/ping").json() == {"pong": True}
    assert log == ["start", "stop"]
