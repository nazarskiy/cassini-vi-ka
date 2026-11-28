"""T24a: maritime loop in the layer process, vessel demo replay, CLI."""

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import polars as pl
import pytest
import respx

from seclayer.api.app import create_app
from seclayer.config import Settings
from seclayer.detectors import watchlist_vessel as wv
from seclayer.filters import EventFilter
from seclayer.ingest.ais.client import make_client
from seclayer.ingest.ais.normalize import POSITION_SCHEMA
from seclayer.ingest.ais.settings import AisSettings
from seclayer.ingest.ais.status import read_status
from seclayer.ingest.ais.writer import scan_vessel_states, write_positions_atomic
from seclayer.ingest.poller import LivePoller, SystemClock
from seclayer.ingest.providers import FetchResult, ReadsbProvider
from seclayer.ingest.settings import IngestSettings
from seclayer.live_maritime import MaritimeLoop, _scan_candidates, port_boxes
from seclayer.live_runner import LiveRunner, LiveRunnerConfig, build_parser
from seclayer.sites import SiteRegistry
from seclayer.watchlist.vessels import (
    VESSEL_WATCHLIST_SCHEMA,
    synthetic_vessel_watchlist,
    vessel_watchlist_path,
    write_vessel_watchlist,
)

BASE = datetime(2026, 11, 28, 14, 7, 5, tzinfo=UTC)
KEY = "test-key-0123456789"
LISTED = "273272850"
LISTED_Y = "273999111"
OTHER = "230111222"


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return BASE + timedelta(seconds=self.t)

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def watchlist_df(*mmsis, now=BASE):
    rows = [{
        "entity_id": f"ent-{m}", "name": f"VESSEL {m}", "aliases": [], "imo": None, "mmsi": m, "flag": "pa",
        "countries": [], "risk_tags": ["mare.shadow"], "risk_class": "shadow_fleet", "datasets": ["test"],
        "source_url": None, "retrieved_at": now, "synthetic": False} for m in mmsis]
    return pl.DataFrame(rows, schema=VESSEL_WATCHLIST_SCHEMA)


def write_watchlist(tmp_path, *mmsis):
    write_vessel_watchlist(watchlist_df(*mmsis), {"source": "test"}, tmp_path)


class Feed:
    """Mutable Digitraffic mock: vessels inside / outside the test port, timestamps relative to the fake clock."""

    def __init__(self, clock, port, vessels=((LISTED, True), (OTHER, True))):
        self.clock, self.port, self.vessels = clock, port, list(vessels)
        self.status = 200
        self.empty = False
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path.endswith("/vessels"):
            return httpx.Response(200, json=[])
        if self.status != 200:
            return httpx.Response(self.status)
        feats = []
        if not self.empty:
            ts = int((self.clock.now() - timedelta(seconds=20)).timestamp() * 1000)
            for mmsi, inside in self.vessels:
                lon = self.port.lon + (0.05 if inside else 5.0)
                feats.append({"mmsi": int(mmsi), "type": "Feature",
                              "geometry": {"type": "Point", "coordinates": [lon, self.port.lat]},
                              "properties": {"mmsi": int(mmsi), "sog": 3.0, "cog": 90.0, "navStat": 0, "heading": 90,
                                             "timestampExternal": ts}})
        return httpx.Response(200, json={"type": "FeatureCollection", "features": feats})


class Env:
    def __init__(self, tmp_path, *, watch=(LISTED,), ports=("FIHEL",)):
        self.tmp = tmp_path
        self.clock = FakeClock()
        self.registry = SiteRegistry(tmp_path / "sites.json")
        self.port = self.registry.get_port("FIHEL")
        for p in [x.locode for x in self.registry.list_ports()]:
            if p not in ports:
                self.registry.remove_port(p)
        self.feed = Feed(self.clock, self.port)
        if watch is not None:
            write_watchlist(tmp_path, *watch)
        self.app = create_app(Settings(data_dir=tmp_path, api_key=KEY), site_registry=self.registry)
        self.listener = []
        self.app.state.dispatcher.add_listener(self.listener.append)
        self.client = make_client(AisSettings(), transport=httpx.MockTransport(self.feed))
        self.loop = MaritimeLoop(app=self.app, registry=self.registry, data_dir=tmp_path, ais_settings=AisSettings(),
                                 stop=threading.Event(), clock=self.clock, run_id="live-test", ais_client=self.client)

    def advance(self, s=61.0):
        self.clock.t += s

    def events(self, **kw):
        return self.app.state.event_store.query(EventFilter(**kw), limit=100).items

    def close(self):
        self.loop.poller.close()
        self.client.close()
        self.app.state.dispatcher.close(0.5)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("SECLAYER_"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    made = []

    def make(**kw):
        e = Env(tmp_path, **kw)
        made.append(e)
        return e

    yield make
    for e in made:
        e.close()


def test_step_runs_detection_only_after_new_positions(env, monkeypatch):
    e = env()
    calls = []
    real = wv.run_detection
    import seclayer.live_maritime as lm
    monkeypatch.setattr(lm, "run_detection", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert e.loop.step() is True
    evs = e.events(type=["watchlist_vessel"])
    assert len(evs) == 1 and evs[0].subject.mmsi == LISTED and evs[0].subject.port == "FIHEL"
    assert e.listener == [[evs[0]]]
    assert e.loop.step() is False and len(calls) == 1  # positions not due yet
    e.advance()
    e.loop.step()  # same feed again: guard keeps it at one event
    assert len(e.events(type=["watchlist_vessel"])) == 1


def test_failed_positions_poll_skips_detection(env):
    e = env()
    e.feed.status = 503
    assert e.loop.step() is False
    assert e.events() == [] and e.listener == []


def test_missing_watchlist_keeps_ingest_running(env, caplog):
    e = env(watch=None)
    with caplog.at_level(logging.ERROR):
        assert e.loop.step() is True
        e.advance()
        assert e.loop.step() is True
    errors = [r for r in caplog.records if "watchlist missing" in r.getMessage()]
    assert len(errors) == 1
    assert list((e.tmp / "vessels").rglob("*.parquet"))
    assert read_status(e.tmp).locations.ok == 2
    assert e.events() == [] and not e.loop.watchlist_loaded
    write_watchlist(e.tmp, LISTED)
    e.advance()
    assert e.loop.step() is True
    assert e.loop.watchlist_loaded and len(e.events(type=["watchlist_vessel"])) == 1


def test_watchlist_reloaded_on_mtime_change(env, caplog):
    e = env(watch=(LISTED,))
    e.feed.vessels = [(LISTED, True), (LISTED_Y, True)]
    e.loop.step()
    assert {x.subject.mmsi for x in e.events(type=["watchlist_vessel"])} == {LISTED}
    path = vessel_watchlist_path(e.tmp)
    write_watchlist(e.tmp, LISTED_Y)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    e.advance()
    e.loop.step()
    assert {x.subject.mmsi for x in e.events(type=["watchlist_vessel"])} == {LISTED, LISTED_Y}
    # corrupt rewrite: previous list kept, one error however many cycles follow
    path.write_bytes(b"not parquet")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 9_000_000_000))
    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            e.advance()
            e.loop.step()
    assert e.loop.watchlist_loaded
    assert len([r for r in caplog.records if "unreadable" in r.getMessage()]) == 1


def test_zero_feature_positions_poll_counts_as_ok(env):
    e = env()
    e.feed.empty = True
    assert e.loop.step() is True
    assert read_status(e.tmp).locations.ok == 1 and e.events() == []


def _frame(rows):
    return pl.DataFrame(rows, schema=POSITION_SCHEMA)


def test_scan_candidates_equals_filtered_scan_vessel_states(tmp_path):
    import random

    rng = random.Random(5)
    reg = SiteRegistry(tmp_path / "sites.json")
    ports = [reg.get_port("FIHEL"), reg.get_port("FIHMN")]
    boxes = port_boxes(ports)
    mm = [f"2{i:08d}" for i in range(30)]
    rows = []
    for i in range(1500):
        p = rng.choice(ports)
        near = rng.random() < 0.5
        rows.append({"mmsi": rng.choice(mm), "t": BASE - timedelta(seconds=i * 7),
                     "lat": p.lat + (rng.uniform(-0.3, 0.3) if near else rng.uniform(2, 3)),
                     "lon": p.lon + (rng.uniform(-0.5, 0.5) if near else rng.uniform(2, 3)),
                     "sog": 1.0, "cog": 1.0, "heading": 1.0, "nav_status": 0, "source": "t", "retrieved_at": BASE})
    rows += rows[:50]  # exact duplicates
    write_positions_atomic(_frame(rows), tmp_path, flush_at=BASE)
    cands = mm[:7]
    start, end = BASE - timedelta(hours=6), BASE + timedelta(seconds=1)
    got = _scan_candidates(tmp_path, start, end, cands, boxes).collect()
    inbox = pl.any_horizontal([(pl.col("lat") >= a) & (pl.col("lat") <= b) & (pl.col("lon") >= c) & (pl.col("lon") <= d)
                               for a, b, c, d in boxes])
    want = scan_vessel_states(tmp_path, start, end).filter(pl.col("mmsi").is_in(cands) & inbox).collect()
    assert got.height > 0 and got.equals(want)


def test_scan_candidates_is_fast(tmp_path):
    reg = SiteRegistry(tmp_path / "sites.json")
    ports = [reg.get_port("FIHEL"), reg.get_port("FIHMN")]
    n_v, per = 5000, 100
    mm = [f"3{i:08d}" for i in range(n_v)]
    base = BASE.replace(minute=0, second=0)
    for h in range(3):
        t0 = base - timedelta(hours=h)
        df = pl.DataFrame({
            "mmsi": [m for m in mm for _ in range(per // 3 + 1)][: n_v * per // 3 + n_v],
        })
        n = df.height
        df = pl.DataFrame({
            "mmsi": df["mmsi"], "t": [t0 + timedelta(seconds=i % 3500) for i in range(n)],
            "lat": [59.0 + (i % 997) * 0.001 for i in range(n)], "lon": [24.0 + (i % 991) * 0.001 for i in range(n)],
            "sog": [1.0] * n, "cog": [1.0] * n, "heading": [1.0] * n, "nav_status": [0] * n,
            "source": ["t"] * n, "retrieved_at": [BASE] * n}, schema=POSITION_SCHEMA)
        write_positions_atomic(df, tmp_path, flush_at=t0)
    listed = mm[:3]
    wl = watchlist_df(*listed)
    t0 = time.monotonic()
    states = _scan_candidates(tmp_path, BASE - timedelta(hours=6), BASE + timedelta(seconds=1), listed,
                              port_boxes(ports)).collect()
    wv.run_detection(states, pl.DataFrame(schema=__import__("seclayer.ingest.ais.normalize", fromlist=["x"]).STATIC_SCHEMA),
                     wl, ports, _NullStore(), run_id="t")
    assert time.monotonic() - t0 < 2.0


class _NullStore:
    def query(self, *a, **k):
        from seclayer.store import EventStore  # noqa: F401
        return type("P", (), {"items": []})()

    def append(self, events):
        return len(events)


def test_no_ports_idle(env, monkeypatch):
    e = env(ports=())
    import seclayer.live_maritime as lm
    calls = []
    monkeypatch.setattr(lm, "run_detection", lambda *a, **k: calls.append(1))
    assert e.loop.step() is True
    assert calls == [] and list((e.tmp / "vessels").rglob("*.parquet"))


@respx.mock(assert_all_called=False)
def test_event_reaches_webhook_and_watch(env, respx_mock):
    from seclayer.webhooks import sign

    e = env()
    route = respx_mock.post("http://hook.test/h").respond(200)
    e.app.state.subscriptions.create("http://hook.test/h", EventFilter(port=["FIHEL"]), "secret-0123456789")
    e.loop.step()
    stored = e.events(type=["watchlist_vessel"])
    assert len(stored) == 1 and e.listener[0][0].id == stored[0].id
    for _ in range(100):
        if route.called:
            break
        time.sleep(0.05)
    req = route.calls.last.request
    assert req.headers["X-Signature"] == sign("secret-0123456789", req.content)
    assert json.loads(req.content)["event"]["id"] == stored[0].id


def test_detector_exception_does_not_stop_loop(env, monkeypatch, caplog):
    e = env()
    import seclayer.live_maritime as lm

    def boom(*a, **k):
        raise RuntimeError("detector bug")

    monkeypatch.setattr(lm, "run_detection", boom)
    with caplog.at_level(logging.ERROR):
        assert e.loop.step() is True
    assert "vessel detector failed" in caplog.text
    assert len(list(scan_vessel_states(e.tmp, BASE - timedelta(hours=1), BASE + timedelta(hours=1)).collect().rows())) == 2


def _stub_provider():
    class P(ReadsbProvider):
        def __init__(self):
            super().__init__("stub", "https://invalid/{lat}/{lon}/{radius}", "test", min_gap_s=0)

        def fetch_point(self, point, client):
            return FetchResult(self.name, point, 1_795_000_000_000, [], None, 200, 0.01, datetime.now(UTC))
    return P()


def _runner(tmp_path, clock=None, **cfg):
    reg = SiteRegistry(tmp_path / "sites.json")
    runner = LiveRunner(Settings(data_dir=tmp_path, api_key=KEY), IngestSettings(), LiveRunnerConfig(("EKCH",), **cfg),
                        providers=[_stub_provider()], clock=clock, registry=reg,
                        ais_client=cfg.pop("ais_client", None))
    return runner, reg


def test_thread_starts_and_stops_fast(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    reg = SiteRegistry(tmp_path / "sites.json")
    port = reg.get_port("FIHEL")

    class Wall:
        now = staticmethod(lambda: datetime.now(UTC))

    feed = Feed(Wall, port)
    write_watchlist(tmp_path, LISTED)
    client = make_client(AisSettings(), transport=httpx.MockTransport(feed))
    app = create_app(Settings(data_dir=tmp_path, api_key=KEY), site_registry=reg)
    runner = LiveRunner(Settings(data_dir=tmp_path, api_key=KEY), IngestSettings(),
                        LiveRunnerConfig(("EKCH",), interval_s=1000, ais=True), providers=[_stub_provider()],
                        registry=reg, ais_client=client)
    runner.start(app)
    try:
        for _ in range(100):
            if (tmp_path / "status" / "ais_ingest.json").exists():
                break
            time.sleep(0.1)
        assert (tmp_path / "status" / "ais_ingest.json").exists()
        assert any(t.name == "seclayer-ais" for t in threading.enumerate())
    finally:
        t0 = time.monotonic()
        runner.close()
        elapsed = time.monotonic() - t0
        app.state.dispatcher.close(0.5)
    assert elapsed < 3
    assert not any(t.name == "seclayer-ais" for t in threading.enumerate())
    client.close()


def test_ais_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert LiveRunnerConfig().ais is False
    reg = SiteRegistry(tmp_path / "sites.json")
    app = create_app(Settings(data_dir=tmp_path, api_key=KEY), site_registry=reg)
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",), interval_s=1000),
                        providers=[_stub_provider()], registry=reg)
    runner.start(app)
    try:
        assert runner._maritime is None
        assert not any(t.name == "seclayer-ais" for t in threading.enumerate())
    finally:
        runner.close()
        app.state.dispatcher.close(0.5)


def _demo(tmp_path, monkeypatch, **cfg):
    monkeypatch.chdir(tmp_path)
    clock = FakeClock()
    reg = SiteRegistry(tmp_path / "sites.json")
    app = create_app(Settings(data_dir=tmp_path, api_key=KEY), site_registry=reg)
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",), **cfg),
                        providers=[_stub_provider()], clock=clock, registry=reg)
    runner._app = app
    runner._poller = LivePoller([], runner.providers, runner.ingest_settings, tmp_path, clock=clock)
    got = []
    app.state.dispatcher.add_listener(got.append)
    return runner, app, clock, got


@respx.mock(assert_all_called=False)
def test_demo_replay_vessel_emits_labelled_event(tmp_path, monkeypatch, respx_mock):
    runner, app, clock, got = _demo(tmp_path, monkeypatch, demo_replay_vessel="fihel", demo_replay_delay_s=0,
                                    demo_replay_every_s=10)
    route = respx_mock.post("http://hook.test/h").respond(200)
    app.state.subscriptions.create("http://hook.test/h", EventFilter(mmsi=["999000001"]), "secret-0123456789")
    runner._demo_vessel_due = 0.0
    runner._maybe_demo_vessel_replay()
    evs = app.state.event_store.query(EventFilter(type=["watchlist_vessel"]), limit=10).items
    assert len(evs) == 1 and evs[0].type.value == "watchlist_vessel"
    assert evs[0].summary.startswith("SYNTHETIC: ") and evs[0].provenance.run_id.startswith("synthetic-")
    assert got == [[evs[0]]]
    assert runner._demo_vessel_due == clock.monotonic() + 10
    clock.t += 11
    runner._maybe_demo_vessel_replay()
    assert len(app.state.event_store.query(EventFilter(type=["watchlist_vessel"]), limit=10).items) == 2
    for _ in range(100):
        if route.call_count >= 2:
            break
        time.sleep(0.05)
    assert route.call_count >= 1
    app.state.dispatcher.close(0.5)


def test_demo_replay_vessel_one_shot(tmp_path, monkeypatch):
    runner, app, clock, got = _demo(tmp_path, monkeypatch, demo_replay_vessel="FIHEL")
    runner._demo_vessel_due = 0.0
    runner._maybe_demo_vessel_replay()
    assert runner._demo_vessel_due is None and len(got) == 1
    app.state.dispatcher.close(0.5)


def test_demo_vessel_works_without_ais_and_watchlist_file(tmp_path, monkeypatch):
    runner, app, clock, got = _demo(tmp_path, monkeypatch, demo_replay_vessel="FIHEL", ais=False)
    assert not vessel_watchlist_path(tmp_path).exists()
    runner._demo_vessel_due = 0.0
    runner._maybe_demo_vessel_replay()
    assert len(got) == 1
    app.state.dispatcher.close(0.5)


def test_demo_vessel_catalog_port_not_in_registry(tmp_path, monkeypatch):
    runner, app, clock, got = _demo(tmp_path, monkeypatch, demo_replay_vessel="FIHKO")
    runner._demo_vessel_due = 0.0
    runner._maybe_demo_vessel_replay()
    assert got and got[0][0].subject.port == "FIHKO"
    app.state.dispatcher.close(0.5)


def test_demo_vessel_unknown_port_raises(tmp_path):
    for bad in ("ZZZZZ", "FIH", "fi-hel"):
        with pytest.raises(ValueError, match="unknown port"):
            LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",), demo_replay_vessel=bad),
                       providers=[_stub_provider()], registry=SiteRegistry(tmp_path / "sites.json"))
    with pytest.raises(ValueError, match="vessel_lookback"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(),
                   LiveRunnerConfig(("EKCH",), vessel_lookback=timedelta(0)), providers=[_stub_provider()],
                   registry=SiteRegistry(tmp_path / "sites.json"))


def test_demo_vessel_default_locode_cli(capsys):
    p = build_parser()
    assert p.parse_args(["--demo-replay-vessel"]).demo_replay_vessel == "FIHEL"
    assert p.parse_args(["--demo-replay-vessel", "FIHMN"]).demo_replay_vessel == "FIHMN"
    assert p.parse_args([]).demo_replay_vessel is None and p.parse_args(["--no-ais"]).no_ais is True
    assert p.parse_args([]).vessel_lookback_h == 6.0
    with pytest.raises(SystemExit):
        p.parse_args(["--vessel-lookback-h", "0"])


def test_both_demos_fire_and_wait_uses_nearest_due(tmp_path, monkeypatch):
    runner, app, clock, got = _demo(tmp_path, monkeypatch, demo_replay="XX-SYN01", demo_replay_vessel="FIHEL",
                                    demo_replay_delay_s=5, interval_s=1000)
    cycles = []

    def cycle():
        cycles.append(clock.t)
        if len(cycles) == 3:
            runner._stop.set()

    runner._cycle = cycle
    runner._run()
    types = {x.type.value for batch in got for x in batch}
    assert types == {"watchlist_flight", "watchlist_vessel"}
    assert clock.sleeps[0] == 5.0  # woke for the nearest due time, not the 1000 s interval
    app.state.dispatcher.close(0.5)
