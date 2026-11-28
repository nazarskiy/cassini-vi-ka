"""GET /v1/status, the status cache and the MCP get_status tool (T24b)."""

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import polars as pl
import pytest

from seclayer.api import status as status_mod
from seclayer.api.baseline_source import BaselineSource
from seclayer.api.status import StatusCache, StatusOut, build_status
from seclayer.ingest.ais import status as ais_status
from seclayer.ingest.ais.normalize import POSITION_SCHEMA, STATIC_SCHEMA
from seclayer.ingest.ais.writer import write_positions_atomic, write_static_atomic
from seclayer.ingest.status import IngestStatus, ProviderStatus, write_status as write_adsb_status
from seclayer.ingest.writer import write_states_atomic
from seclayer.models import new_event_id, utcnow
from seclayer.store import EventStore
from seclayer.testing import make_event, make_vessel_event
from seclayer.watchlist.vessels import synthetic_vessel_watchlist, write_vessel_watchlist

API_KEY = "test-key-0123456789"


def _get(client, url="/v1/status"):
    r = client.get(url)
    assert r.status_code == 200, r.text
    return r.json()


def _af(body, icao):
    return next(a for a in body["airfields"] if a["icao"] == icao)


def _pt(body, locode):
    return next(p for p in body["ports"] if p["locode"] == locode)


def _site(app, kind, key):
    reg = app.state.site_registry
    return next(s for s in (reg.list_airfields() if kind == "air" else reg.list_ports())
                if (s.icao if kind == "air" else s.locode) == key)


def _write_states(data_dir, rows):
    from seclayer.ingest.schema import STATE_SCHEMA
    from seclayer.ingest.writer import _hour_dir
    full = [{**r, "on_ground": False, "source": "adsb.fi"} for r in rows]
    df = pl.DataFrame(full, schema_overrides={"lat": pl.Float64, "lon": pl.Float64})
    good = df.filter(pl.col("lat").is_not_null())
    write_states_atomic(good, data_dir)
    bad = df.filter(pl.col("lat").is_null())  # the writer refuses null positions; place the file by hand
    for t in bad["t"].dt.truncate("1h").unique():
        d = _hour_dir(data_dir, t)
        d.mkdir(parents=True, exist_ok=True)
        part = bad.filter(pl.col("t").dt.truncate("1h") == t)
        part = part.select([pl.col(c).cast(dt) if c in part.columns else pl.lit(None, dtype=dt).alias(c)
                            for c, dt in STATE_SCHEMA.items()])
        part.write_parquet(d / "part-null.parquet")


def _state(icao24, t, lat, lon):
    return {"icao24": icao24, "t": t, "lat": lat, "lon": lon}


def _write_vessels(data_dir, rows, now):
    full = [{"mmsi": r["mmsi"], "t": r["t"], "lat": r["lat"], "lon": r["lon"], "sog": 0.0, "cog": 0.0,
             "heading": 0.0, "nav_status": r.get("nav_status"), "source": "digitraffic", "retrieved_at": now} for r in rows]
    write_positions_atomic(pl.DataFrame(full, schema=POSITION_SCHEMA), data_dir)


def test_status_requires_api_key(app, anon, client, build_app, settings):
    assert anon.get("/v1/status").status_code == 401
    unconfigured = build_app(settings.model_copy(update={"api_key": None}))
    from fastapi.testclient import TestClient
    assert TestClient(unconfigured, headers={"X-API-Key": "x"}).get("/v1/status").status_code == 503
    r = client.get("/v1/status?x=1")
    assert r.status_code == 422 and "unknown_parameter" in r.text


def test_status_shape_without_runner(app, client):
    body = _get(client)
    assert set(body) == {"generated_at", "feeds", "airfields", "ports"}
    StatusOut.model_validate(body)
    assert len(body["airfields"]) == 7
    assert {"FIHEL", "FIHMN", "EETLL"} <= {p["locode"] for p in body["ports"]}
    assert all(a["last_poll_at"] is None for a in body["airfields"])
    assert [f["name"] for f in body["feeds"]] == ["adsb", "digitraffic"]
    assert all(f["last_ok_at"] is None and f["last_error"] == "no status yet" for f in body["feeds"])
    assert all(set(f) == {"name", "domain", "last_ok_at", "last_error"} for f in body["feeds"])


def test_status_with_runner_poll_status(app, client):
    dt = datetime(2026, 11, 28, 14, 5, 3, tzinfo=UTC)
    app.state.live_runner = SimpleNamespace(config=SimpleNamespace(ais=True),
                                            airfield_poll_status=lambda: {"EKCH": {"last_poll_at": dt}})
    app.state.status_cache = None
    body = _get(client)
    assert _af(body, "EKCH")["last_poll_at"] == "2026-11-28T14:05:03Z"
    assert _af(body, "EBBR")["last_poll_at"] is None


def test_feeds_from_status_files(app, client, settings):
    now = utcnow().replace(microsecond=0)
    write_adsb_status(settings.data_dir, IngestStatus(
        updated_at=now, last_ingest_at=now, last_provider="adsb.fi", polls_ok=1, polls_failed=0,
        providers=[ProviderStatus(name="adsb.fi", state="cooldown"), ProviderStatus(name="adsb.lol", state="cooldown")]))
    ep = ais_status.EndpointStatus(last_ok_at=now, last_error="HTTP 503", last_error_at=now, ok=1, failed=1)
    ais_status.write_status(settings.data_dir, ais_status.AisStatus(updated_at=now, locations=ep, vessels=ais_status.EndpointStatus()))
    feeds = {f["name"]: f for f in _get(client)["feeds"]}
    assert feeds["adsb"]["last_ok_at"] == now.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert feeds["adsb"]["last_error"] == "all providers in cooldown"
    assert feeds["digitraffic"]["last_error"] == "HTTP 503"
    assert feeds["digitraffic"]["last_ok_at"] == now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _source(rows):
    def read(icao, metric, since, until):
        assert metric == "movements_per_hour"
        return pl.DataFrame(rows, schema={"t": pl.Datetime("us", "UTC"), "observed": pl.Float64,
                                          "expected": pl.Float64, "ratio": pl.Float64})
    return BaselineSource(read=read, window_days=90)


def test_airfield_baseline_ok_and_no_baseline(app, client):
    now = utcnow()
    h = now.replace(minute=0, second=0, microsecond=0)
    ok = {"t": [h - timedelta(hours=1), h], "observed": [20.0, 22.0], "expected": [25.0, 25.43], "ratio": [0.8, 0.8654]}
    app.state.baselines = _source(ok)
    a = _af(_get(client), "EKCH")
    assert (a["movements_last_hour"], a["expected_movements"], a["ratio"], a["baseline_status"]) == (22.0, 25.4, 0.87, "ok")

    app.state.baselines = _source({"t": [], "observed": [], "expected": [], "ratio": []})
    app.state.status_cache = None
    a = _af(_get(client), "EKCH")
    assert (a["movements_last_hour"], a["expected_movements"], a["ratio"], a["baseline_status"]) == (None, None, None, "no_baseline")

    zero = {"t": [h], "observed": [3.0], "expected": [0.0], "ratio": [None]}
    app.state.baselines = _source(zero)
    app.state.status_cache = None
    a = _af(_get(client), "EKCH")
    assert a["ratio"] is None and a["baseline_status"] == "ok"

    def boom(*args):
        raise RuntimeError("reader down")
    app.state.baselines = BaselineSource(read=boom, window_days=90)
    app.state.status_cache = None
    assert _af(_get(client), "EKCH")["baseline_status"] == "no_baseline"

    app.state.baselines = _source(ok)
    app.state.site_registry.add_airfield("XXXX", name="Custom", point=(10.0, 50.0))
    body = _get(client)
    assert _af(body, "XXXX")["baseline_status"] == "ok"


def test_aircraft_now_counts_distinct_icao24_in_radius_last_2_min(app, client, settings):
    now = utcnow()
    ekch = _site(app, "air", "EKCH")
    rows = [
        _state("aaaaaa", now - timedelta(seconds=10), ekch.lat, ekch.lon),
        _state("aaaaaa", now - timedelta(seconds=20), ekch.lat, ekch.lon),  # same airframe twice
        _state("bbbbbb", now - timedelta(seconds=30), ekch.lat + 0.1, ekch.lon),
        _state("cccccc", now - timedelta(minutes=3), ekch.lat, ekch.lon),  # too old
        _state("dddddd", now - timedelta(seconds=10), 0.0, 0.0),  # outside every radius
        _state("eeeeee", now - timedelta(seconds=10), None, None),  # no position
    ]
    _write_states(settings.data_dir, rows)
    body = _get(client)
    assert _af(body, "EKCH")["aircraft_now"] == 2
    assert _af(body, "EBBR")["aircraft_now"] == 0


def test_port_counts_and_watchlisted(app, client, settings):
    now = utcnow()
    p = _site(app, "port", "FIHEL")
    wl = synthetic_vessel_watchlist(now)
    wmmsi = wl["mmsi"][0]
    rows = [
        {"mmsi": "230000001", "t": now - timedelta(minutes=1), "lat": p.lat, "lon": p.lon, "nav_status": 0},
        {"mmsi": "230000002", "t": now - timedelta(minutes=1), "lat": p.lat, "lon": p.lon, "nav_status": 1},
        {"mmsi": "230000003", "t": now - timedelta(minutes=1), "lat": p.lat, "lon": p.lon, "nav_status": 5},
        {"mmsi": wmmsi, "t": now - timedelta(minutes=2), "lat": p.lat, "lon": p.lon, "nav_status": 5},
        {"mmsi": "230000004", "t": now - timedelta(minutes=1), "lat": 0.0, "lon": 0.0, "nav_status": 0},
    ]
    _write_vessels(settings.data_dir, rows, now)
    body = _get(client)
    h = _pt(body, "FIHEL")
    assert (h["vessels_now"], h["underway"], h["at_anchor"], h["moored"]) == (4, 1, 1, 2)
    assert h["watchlisted_now"] == []  # no watchlist file yet
    write_vessel_watchlist(wl, {"built_at": now.isoformat()}, settings.data_dir)
    app.state.status_cache = None
    h = _pt(_get(client), "FIHEL")
    assert [w["mmsi"] for w in h["watchlisted_now"]] == [wmmsi]
    assert set(h["watchlisted_now"][0]) == {"mmsi", "name", "risk"}
    assert h["vessels_now"] == 4


def test_events_24h_grouped(app, client):
    now = utcnow()
    store: EventStore = app.state.event_store
    ekch = make_event(id=new_event_id(now), start=now - timedelta(hours=2), end=now - timedelta(hours=1))
    old = make_event(id=new_event_id(now - timedelta(days=3)), start=now - timedelta(days=3), end=now - timedelta(days=3))
    vessel = make_vessel_event(id=new_event_id(now), start=now - timedelta(hours=1), port="FIHEL")
    flight = make_event(id=new_event_id(now), airfield=None, icao24="00ffee",
                        type="watchlist_flight", start=now - timedelta(hours=1), end=now - timedelta(hours=1))
    store.append([ekch, old, vessel, flight])
    body = _get(client)
    assert _af(body, "EKCH")["events_24h"] == 1
    assert _pt(body, "FIHEL")["events_24h"] == 1
    assert sum(a["events_24h"] for a in body["airfields"]) == 1
    assert sum(p["events_24h"] for p in body["ports"]) == 1


def test_events_24h_no_paging_cap(app, client):
    now = utcnow()
    evs = [make_event(id=new_event_id(now + timedelta(milliseconds=i)), start=now - timedelta(hours=1),
                      end=now - timedelta(hours=1)) for i in range(600)]
    app.state.event_store.append(evs)
    assert _af(_get(client), "EKCH")["events_24h"] == 600


def test_cache_ttl_and_revision(app, monkeypatch):
    calls = []
    real = status_mod.build_status

    def spy(state, now=None):
        calls.append(1)
        time.sleep(0.05)
        return real(state, now)

    monkeypatch.setattr(status_mod, "build_status", spy)
    clock = [0.0]
    cache = StatusCache(10.0, clock=lambda: clock[0])
    a = cache.get(app.state)
    clock[0] = 9.0
    assert cache.get(app.state) is a and len(calls) == 1
    clock[0] = 10.5
    b = cache.get(app.state)
    assert b is not a and len(calls) == 2
    app.state.site_registry.add_airfield("XXXX", name="Custom", point=(10.0, 50.0))
    c = cache.get(app.state)
    assert len(calls) == 3 and "XXXX" in {x.icao for x in c.airfields}

    cold = StatusCache(10.0, clock=lambda: clock[0])
    calls.clear()
    threads = [threading.Thread(target=cold.get, args=(app.state,)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1

    fresh = StatusCache(10.0, clock=lambda: clock[0])
    state = {"fail": True}

    def flaky(s, now=None):
        if state["fail"]:
            raise RuntimeError("boom")
        return real(s, now)

    monkeypatch.setattr(status_mod, "build_status", flaky)
    with pytest.raises(RuntimeError):
        fresh.get(app.state)
    state["fail"] = False
    assert fresh.get(app.state).airfields


def test_slow_build_does_not_block_health(app, settings, monkeypatch):
    real = _REAL_BUILD

    def slow(state, now=None):
        time.sleep(1.0)
        return real(state, now)

    monkeypatch.setattr(status_mod, "build_status", slow)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                         headers={"X-API-Key": API_KEY}) as c:
                async def health():
                    await asyncio.sleep(0.1)
                    t0 = time.monotonic()
                    r = await c.get("/v1/health")
                    return r.status_code, time.monotonic() - t0
                slow_r, (code, took) = await asyncio.gather(c.get("/v1/status"), health())
                assert slow_r.status_code == 200
                assert code == 200 and took < 0.5
    asyncio.run(run())


_REAL_BUILD = build_status


def test_digitraffic_feed_when_ais_not_running(app, client, settings):
    now = utcnow().replace(microsecond=0)

    def feed():
        app.state.status_cache = None
        return {f["name"]: f for f in _get(client)["feeds"]}["digitraffic"]

    def write(ts):
        ep = ais_status.EndpointStatus(last_ok_at=ts, ok=1)
        ais_status.write_status(settings.data_dir, ais_status.AisStatus(updated_at=ts, locations=ep, vessels=ais_status.EndpointStatus()))

    assert feed()["last_error"] == "no status yet"  # plain API, no runner
    app.state.live_runner = SimpleNamespace(config=SimpleNamespace(ais=False), airfield_poll_status=dict)
    f = feed()
    assert f["last_error"] == "ais ingest not running" and f["last_ok_at"] is None
    write(now - timedelta(seconds=30))
    f = feed()
    assert f["last_error"] is None and f["last_ok_at"] is not None
    write(now - timedelta(minutes=20))
    assert feed()["last_error"] == "ais ingest not running"
    (settings.data_dir / "status" / "ais_ingest.json").unlink()
    app.state.live_runner = SimpleNamespace(config=SimpleNamespace(ais=True), airfield_poll_status=dict)
    assert feed()["last_error"] == "no status yet"
    assert set(feed()) == {"name", "domain", "last_ok_at", "last_error"}


def test_openapi_has_status(client):
    assert "/v1/status" in client.get("/openapi.json").json()["paths"]


def test_slow_build_does_not_block_health_mcp(app, settings, monkeypatch):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    from seclayer.api.mcp_server import mount_mcp
    mount_mcp(app)
    real = _REAL_BUILD

    def slow(state, now=None):
        time.sleep(1.0)
        return real(state, now)

    monkeypatch.setattr(status_mod, "build_status", slow)

    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                 headers=headers, timeout=timeout, auth=auth)

    async def run():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": API_KEY},
                                             httpx_client_factory=factory) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as c:
                        async def health():
                            await asyncio.sleep(0.2)
                            t0 = time.monotonic()
                            resp = await c.get("/v1/health")
                            return resp.status_code, time.monotonic() - t0
                        res, (code, took) = await asyncio.gather(session.call_tool("get_status", {}), health())
                        assert not res.isError and code == 200 and took < 0.5
    asyncio.run(run())
