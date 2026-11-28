import asyncio
import json
import logging
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import polars as pl
import pytest
from websockets.exceptions import ConnectionClosed

from seclayer.ingest.ais import aisstream as A
from seclayer.ingest.ais.aisstream import AisStreamIngest, AisStreamSettings, read_status
from seclayer.ingest.ais.writer import read_static, scan_vessel_states, update_static
from seclayer.sites import SiteRegistry

BASE = datetime(2026, 11, 28, 14, 5, 0, tzinfo=UTC)
KEY = "SENTINEL-KEY-xyz"


def pos_frame(mmsi=273272850, lat=38.69, lon=-9.17, t=None):
    t = t or BASE - timedelta(seconds=30)
    return json.dumps({"MessageType": "PositionReport",
                       "MetaData": {"MMSI": mmsi, "time_utc": t.strftime("%Y-%m-%d %H:%M:%S.123456789 +0000 UTC")},
                       "Message": {"PositionReport": {"UserID": mmsi, "Latitude": lat, "Longitude": lon, "Sog": 0.1}}}).encode()


CONF = b'{"MessageType":"SubscriptionConfirmation","Message":{"CompressionEnabled":true}}'


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_sleep = None

    def now(self):
        return BASE + timedelta(seconds=self.t)

    def monotonic(self):
        return self.t

    async def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self)
        await asyncio.sleep(0)


class FakeWS:
    def __init__(self, script, stop, clock):
        self.script, self.stop, self.clock = list(script), stop, clock
        self.sent, self.closed = [], False

    async def send(self, msg):
        if self.closed:
            raise ConnectionClosed(None, None)
        self.sent.append(json.loads(msg))

    async def close(self):
        self.closed = True

    async def recv(self):
        if not self.script:
            self.stop.set()
            raise TimeoutError
        item = self.script.pop(0)
        if isinstance(item, (bytes, str)):
            return item
        kind, arg = item
        if kind == "advance":
            self.clock.t += arg
            await asyncio.sleep(0)
            raise TimeoutError
        if kind == "call":
            arg()
            raise TimeoutError
        if kind == "close":
            raise ConnectionClosed(None, None)
        if kind == "block":
            await asyncio.Event().wait()
        raise AssertionError(kind)


class Env:
    def __init__(self, tmp_path, scripts, *, ports=("PTLIS",), clock=None, key=KEY, jitter=0.0, **settings):
        self.stop = threading.Event()
        self.clock = clock or FakeClock()
        self.reg = SiteRegistry(tmp_path / "sites.json")
        for p in ports:
            self.reg.add_port(p)
        self.scripts = list(scripts)
        self.errors_at_connect, self.connect_times, self.sockets, self.open_now, self.max_open = [], [], [], 0, 0
        self.data = tmp_path / "data"
        s = AisStreamSettings(**settings)
        self.ing = AisStreamIngest(self.reg, self.data, s, api_key=key, connect=self._connect, clock=self.clock,
                                   stop=self.stop, jitter=lambda: jitter)

    def _connect(self, url, **kw):
        self.connect_times.append(self.clock.monotonic())
        self.errors_at_connect.append(self.ing.status().last_error)
        if not self.scripts:
            self.stop.set()
            raise OSError("no more scripts")
        item = self.scripts.pop(0)
        if isinstance(item, Exception):
            raise item
        ws = FakeWS(item, self.stop, self.clock)
        self.sockets.append(ws)
        env = self

        class CM:
            async def __aenter__(self):
                env.open_now += 1
                env.max_open = max(env.max_open, env.open_now)
                return ws

            async def __aexit__(self, *a):
                env.open_now -= 1

        return CM()

    def run(self):
        asyncio.run(self.ing._main())
        return self


def test_subscription_sent_first_and_single_connection(tmp_path):
    e = Env(tmp_path, [[CONF, ("advance", 1)]]).run()
    (frame,) = e.sockets[0].sent
    assert set(frame) == {"APIKey", "BoundingBoxes", "FilterMessageTypes"} and frame["APIKey"] == KEY
    assert frame["BoundingBoxes"][0][0][0] < frame["BoundingBoxes"][0][1][0] and len(frame["FilterMessageTypes"]) == 4
    assert e.max_open == 1 and len(e.connect_times) == 1


def test_no_eligible_ports_does_not_connect(tmp_path):
    clock = FakeClock()
    clock.on_sleep = lambda c: c.t > 5 and e.stop.set()
    e = Env(tmp_path, [], ports=(), clock=clock)
    e.run()
    assert e.connect_times == [] and read_status(e.data).state == "idle"


def test_registry_change_resubscribes_debounced(tmp_path):
    e = Env(tmp_path, [[CONF, ("advance", 1),
                        ("call", lambda: e.reg.add_port("PTSIN")), ("advance", 0.6),
                        ("call", lambda: e.reg.add_port("PTLEI")), ("advance", 0.6), ("advance", 0.1),
                        ("call", lambda: e.reg.add_airfield("EFHK")), ("advance", 3), ("advance", 3)]],
            registry_poll_s=0.5)
    e.run()
    sent = e.sockets[0].sent
    assert len(sent) == 2 and len(sent[1]["BoundingBoxes"]) == 3 and e.max_open == 1


def test_empty_boxes_close_and_idle_then_reconnect(tmp_path):
    clock = FakeClock()
    states = []

    def hook(c):
        st = read_status(e.data)
        states.append(st.state if st else None)
        if c.t > 20 and len(e.sockets) == 1:
            e.reg.add_port("PTLIS")

    clock.on_sleep = hook
    e = Env(tmp_path, [[CONF, ("call", lambda: e.reg.remove_port("PTLIS")), ("advance", 6), ("advance", 6)], [CONF]],
            clock=clock, registry_poll_s=5.0)
    e.run()
    assert e.sockets[0].closed and len(e.sockets) == 2 and "idle" in states


def test_confirmation_marks_connected(tmp_path):
    seen = {}
    e = Env(tmp_path, [[CONF, ("call", lambda: seen.update(st=e.ing.status()))]])
    e.run()
    assert seen["st"].state == "connected" and seen["st"].last_ok_at == BASE and seen["st"].last_error is None
    assert not (e.data / "vessels").exists()


def test_rejected_key_close_without_confirmation(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    e = Env(tmp_path, [[("close", None)], [("close", None)], [("close", None)]])
    e.run()
    assert e.connect_times[1] >= 60 and e.connect_times[2] - e.connect_times[1] >= 120
    assert e.errors_at_connect[1] == e.errors_at_connect[2] == "subscription rejected or invalid key"
    assert KEY not in caplog.text and KEY not in (e.data / "status" / "aisstream_ingest.json").read_text()


def test_close_after_data_uses_normal_backoff(tmp_path):
    e = Env(tmp_path, [[pos_frame(), ("close", None)], []]).run()
    assert 2 <= e.connect_times[1] - e.connect_times[0] < 5


def test_error_frame_tolerated(tmp_path):
    err = json.dumps({"error": f"Api Key Is Not Valid {KEY}"})
    e = Env(tmp_path, [[err], []]).run()
    assert e.connect_times[1] >= 60
    le = e.ing.status().last_error
    assert "***" in le and KEY not in le


def test_reconnect_backoff(tmp_path):
    e = Env(tmp_path, [OSError("x")] * 4 + [OSError("x")], backoff_max_s=5.0).run()
    d = [b - a for a, b in zip(e.connect_times, e.connect_times[1:])]
    assert d[:3] == [2.0, 4.0, 5.0] or d[:3] == pytest.approx([2, 4, 5], abs=1.01)
    assert d[3] == pytest.approx(5, abs=1.01)
    # reset after a session that saw a frame
    e = Env(tmp_path / "b", [OSError("x"), OSError("x"), [pos_frame(), ("close", None)], OSError("x")]).run()
    d = [b - a for a, b in zip(e.connect_times, e.connect_times[1:])]
    assert d[0] == pytest.approx(2, abs=1.01) and d[1] == pytest.approx(4, abs=1.01) and d[2] == pytest.approx(2, abs=1.01)


def test_quiet_connection_not_reconnected_before_stale_limit(tmp_path):
    n = {}
    e = Env(tmp_path, [[pos_frame(), ("advance", 600), ("call", lambda: n.update(c=len(e.connect_times))),
                        ("advance", 301)], []])
    e.run()
    assert n["c"] == 1 and len(e.connect_times) == 2


def test_keepalive_timeout_reconnects(tmp_path):
    e = Env(tmp_path, [[CONF, ("close", None)], []]).run()
    assert len(e.connect_times) == 2


def test_idle_heartbeat_keeps_status_fresh(tmp_path):
    gaps = []

    def check():
        st = read_status(e.data)
        gaps.append((e.clock.now() - st.updated_at).total_seconds())

    e = Env(tmp_path, [[CONF] + sum([[("advance", 30), ("call", check)] for _ in range(8)], [])])
    e.run()
    assert gaps and max(gaps) <= 61
    # idle
    clock = FakeClock()
    idle = []

    def hook(c):
        st = read_status(e2.data)
        idle.append((st.state, st.last_error, (c.now() - st.updated_at).total_seconds()))
        if c.t > 300:
            e2.stop.set()

    clock.on_sleep = hook
    e2 = Env(tmp_path / "i", [], ports=(), clock=clock)
    e2.run()
    assert all(s == "idle" and err is None and g <= 61 for s, err, g in idle)


def test_flush_writes_hourly_partitions_with_source(tmp_path):
    t1, t2 = datetime(2026, 11, 28, 13, 59, 30, tzinfo=UTC), datetime(2026, 11, 28, 14, 0, 30, tzinfo=UTC)
    e = Env(tmp_path, [[pos_frame(t=t1), pos_frame(t=t1), pos_frame(t=t2), ("advance", 50), ("advance", 1)]]).run()
    files = sorted((e.data / "vessels").rglob("part-live-*.parquet"))
    assert len(files) == 2
    df = scan_vessel_states(e.data, BASE - timedelta(hours=2), BASE).collect()
    assert df.height == 2 and set(df["source"]) == {"aisstream"}
    assert e.ing.status().rows_new_total == 2 or e.ing.status().rows_new_total >= 2


def test_flush_failure_keeps_buffer_then_recovers(tmp_path, monkeypatch):
    real = A.write_positions_atomic
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk")
        return real(*a, **k)

    monkeypatch.setattr(A, "write_positions_atomic", flaky)
    errs = []
    e = Env(tmp_path, [[pos_frame(), ("advance", 50), ("call", lambda: errs.append(e.ing.status().last_error)),
                        ("advance", 50), ("advance", 1)]])
    e.run()
    assert errs[0] and "flush failed" in errs[0] and e.ing.status().last_error is None
    assert scan_vessel_states(e.data, BASE - timedelta(hours=2), BASE).collect().height == 1


def test_static_rows_written_and_merged(tmp_path):
    body = {"MessageType": "ShipStaticData", "MetaData": {"MMSI": 273272850, "time_utc": "2026-11-28 14:04:00 +0000 UTC"},
            "Message": {"ShipStaticData": {"ImoNumber": 9300001, "Name": "GEFEST", "Type": 80}}}
    e = Env(tmp_path, [[json.dumps(body), ("advance", 130), ("advance", 1)]]).run()
    assert read_static(e.data)["imo"].to_list() == ["9300001"]


def _srow(m, imo=None, name=None, t=1):
    return {"mmsi": m, "imo": imo, "name": name, "callsign": None, "ship_type": None, "destination": None,
            "draught_m": None, "updated_at": datetime(2026, 11, 28, 14, 0, t, tzinfo=UTC)}


def test_static_merge_with_digitraffic_no_lost_update(tmp_path, mkpoller):
    from seclayer.ingest.ais import poller as poller_mod
    from seclayer.ingest.ais.normalize import STATIC_SCHEMA

    assert poller_mod.update_static is update_static

    def df(rows):
        return pl.DataFrame(rows, schema=STATIC_SCHEMA)

    def worker(prefix, off):
        for i in range(200):
            update_static(tmp_path, df([_srow(f"{prefix}{i:08d}", name="N", t=1 + off)]))

    ts = [threading.Thread(target=worker, args=("2", 0)), threading.Thread(target=worker, args=("3", 1))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    out = read_static(tmp_path)
    assert out.height == 400
    update_static(tmp_path, df([_srow("200000001", imo="9300001", t=5)]))
    assert read_static(tmp_path).filter(pl.col("mmsi") == "200000001")["name"].to_list() == ["N"]
    assert update_static(tmp_path, df([])).height == 400
    # the poller merges on top of what another writer put there
    p = mkpoller(tmp_path / "poller")
    update_static(tmp_path / "poller", df([_srow("999999999", name="AISSTREAM")]))
    p.poll_static()
    assert "999999999" in read_static(tmp_path / "poller")["mmsi"].to_list()


def test_digitraffic_rows_still_have_source_digitraffic(mkpoller, tmp_path):
    p = mkpoller()
    p.poll_positions()
    df = scan_vessel_states(tmp_path / "data", datetime(2026, 11, 28, tzinfo=UTC), datetime(2026, 11, 29, tzinfo=UTC)).collect()
    assert df.height and set(df["source"]) == {"digitraffic"}


def test_key_never_logged_or_persisted(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    e = Env(tmp_path, [OSError(f"connect failed with {KEY}"), [("close", None)], [json.dumps({"error": f"bad {KEY}"})], []])
    e.run()
    text = caplog.text + (e.data / "status" / "aisstream_ingest.json").read_text()
    for obj in (e.ing.settings, e.ing, e.ing.status().model_dump_json(), text):
        assert KEY not in repr(obj)
    assert KEY not in json.dumps(e.sockets[0].sent[1:]) if len(e.sockets[0].sent) > 1 else True
    assert all(KEY == s.sent[0]["APIKey"] for s in e.sockets)


def test_shutdown_is_prompt(tmp_path):
    t = datetime.now(UTC)
    e = Env(tmp_path, [[pos_frame(t=t), ("block", None)]], clock=A._RealClock())
    e.ing.start()
    time.sleep(0.4)
    t0 = time.monotonic()
    e.stop.set()
    assert e.ing.join(3.0) and time.monotonic() - t0 < 2.0
    assert scan_vessel_states(e.data, t - timedelta(hours=1), t + timedelta(hours=1)).collect().height == 1


# -- runner / status ---------------------------------------------------------------------------------------------
def _mock_client():
    from seclayer.ingest.ais.client import make_client
    from seclayer.ingest.ais.settings import AisSettings

    return make_client(AisSettings(), transport=httpx.MockTransport(lambda r: httpx.Response(503)))


def _runner(tmp_path, ais, factory=None):
    from seclayer.api.app import create_app
    from seclayer.config import Settings
    from seclayer.ingest.settings import IngestSettings
    from seclayer.live_runner import LiveRunner, LiveRunnerConfig
    from test_live_maritime import _stub_provider

    reg = SiteRegistry(tmp_path / "sites.json")
    app = create_app(Settings(data_dir=tmp_path, api_key="k"), site_registry=reg)
    client = _mock_client() if ais else None
    r = LiveRunner(Settings(data_dir=tmp_path, api_key="k"), IngestSettings(),
                   LiveRunnerConfig(("EKCH",), interval_s=1000, ais=ais), providers=[_stub_provider()],
                   registry=reg, ais_client=client, aisstream_factory=factory)
    return r, app


@pytest.mark.parametrize("ais,key", [(True, None), (True, ""), (False, "k")])
def test_key_absent_thread_not_started(tmp_path, monkeypatch, ais, key):
    monkeypatch.chdir(tmp_path)
    if key is not None:
        monkeypatch.setenv("AISSTREAM_API_KEY", key)
    made = []
    r, app = _runner(tmp_path, ais, lambda **kw: made.append(kw))
    r.start(app)
    try:
        assert r.aisstream is None and not made
        assert not (tmp_path / "status" / "aisstream_ingest.json").exists()
        assert not any(t.name == "seclayer-aisstream" for t in threading.enumerate())
    finally:
        r.close()
        app.state.dispatcher.close(0.5)


def test_runner_starts_factory_when_key_set(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AISSTREAM_API_KEY", "k")
    fake = SimpleNamespace(started=False, joined=False)
    fake.start = lambda: setattr(fake, "started", True)
    fake.join = lambda t: setattr(fake, "joined", True) or True
    r, app = _runner(tmp_path, True, lambda **kw: fake)
    r.start(app)
    try:
        assert fake.started and r.aisstream is fake
    finally:
        r.close()
        app.state.dispatcher.close(0.5)
    assert fake.joined


def test_status_feed_entry(tmp_path):
    from seclayer.api.status import _aisstream_feed

    now = datetime(2026, 11, 28, 14, 5, tzinfo=UTC)
    assert _aisstream_feed(tmp_path, None, now) is None
    assert _aisstream_feed(tmp_path, SimpleNamespace(aisstream=None), now) is None
    st = A.AisStreamStatus(updated_at=now - timedelta(seconds=30), state="connected", last_ok_at=now - timedelta(seconds=40),
                           last_error="boom")
    A.write_status(tmp_path, st)
    f = _aisstream_feed(tmp_path, None, now)
    assert (f.name, f.domain, f.last_error, f.last_ok_at) == ("aisstream", "maritime", "boom", st.last_ok_at)
    assert _aisstream_feed(tmp_path, SimpleNamespace(aisstream=None), now) is None  # --no-ais / no key
    f = _aisstream_feed(tmp_path, SimpleNamespace(aisstream=object()), now)
    assert f.last_error == "boom"
    f = _aisstream_feed(tmp_path, SimpleNamespace(aisstream=object()), now + timedelta(minutes=6))
    assert f.last_error == "aisstream not running"
    assert _aisstream_feed(tmp_path / "none", SimpleNamespace(aisstream=object()), now).last_error == "no status yet"


def test_vessel_detector_source_agnostic(tmp_path):
    sys.path.insert(0, str(Path(__file__).parents[2] / "detectors"))
    from vessel_helpers import D0, IMO_A, make_states, make_static, make_watchlist

    from seclayer.detectors.watchlist_vessel import SOURCE_LICENSES, run_detection
    from seclayer.evidence import EvidenceStore
    from seclayer.store import EventStore

    reg = SiteRegistry(tmp_path / "sites.json")
    port = reg.add_port("PTLIS")
    mmsi = "273272850"
    rows = [(mmsi, D0, port.lat, port.lon, 5, "aisstream", 0.1)]
    wl = make_watchlist({"entity_id": "X", "name": "Gefest", "imo": IMO_A, "mmsi": mmsi, "flag": "RU"})
    ev = EvidenceStore(tmp_path / "ev")
    rep = run_detection(make_states(rows), make_static((mmsi, IMO_A, "GEFEST", "UBCD", 80, D0)), wl, [port],
                        EventStore(tmp_path / "events"), run_id="t", detected_at=D0 + timedelta(hours=100), evidence=ev)
    (e,) = rep.events
    assert e.evidence[0].source == "aisstream"
    src = {s.name: s.license for s in e.provenance.sources}
    assert src["aisstream"] == SOURCE_LICENSES["aisstream"] == "AISStream.io terms of use (free API key)"
