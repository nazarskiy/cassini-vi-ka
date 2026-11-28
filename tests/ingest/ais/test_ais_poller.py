import copy
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from conftest import BASE, LOCATIONS, VESSELS, FakeClock
from seclayer.ingest.ais import poller as poller_mod
from seclayer.ingest.ais import writer as writer_mod
from seclayer.ingest.ais.client import make_client
from seclayer.ingest.ais.poller import AisPoller
from seclayer.ingest.ais.settings import AisSettings
from seclayer.ingest.ais.status import read_status, status_path
from seclayer.ingest.ais.writer import read_static, scan_vessel_states

WIDE = (datetime(2026, 11, 28, tzinfo=UTC), datetime(2026, 11, 29, tzinfo=UTC))
FIX_MAX_MS = 1795874718966


def rows(data_dir):
    return scan_vessel_states(data_dir, *WIDE).collect()


def payload(*reports):
    """reports: (mmsi, t_ms)"""
    return {"features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [24.0, 60.0]},
         "properties": {"mmsi": m, "sog": 1.0, "cog": 10.0, "heading": 10, "navStat": 0, "timestampExternal": t}}
        for m, t in reports]}


def now_ms(clock):
    return int(clock.now().timestamp() * 1000)


def test_poll_positions_writes_rows(mkpoller, tmp_path):
    p = mkpoller()
    assert p.poll_positions() == 3
    assert rows(tmp_path / "data").height == 3
    st = p.status()
    assert st.locations.last_ok_at is not None and st.locations.last_error is None
    assert st.rows_new_total == 3 and st.locations.rows_new == 3
    assert read_status(tmp_path / "data") == st or read_status(tmp_path / "data").locations == st.locations


def test_second_poll_dedupes(mkpoller, server, tmp_path):
    p = mkpoller()
    p.poll_positions()
    files = sorted((tmp_path / "data" / "vessels").rglob("*.parquet"))
    assert p.poll_positions() == 0
    assert sorted((tmp_path / "data" / "vessels").rglob("*.parquet")) == files
    server.loc = payload(("265033420", FIX_MAX_MS + 1000))
    assert p.poll_positions() == 1
    assert rows(tmp_path / "data").height == 4


def test_incremental_from_used(mkpoller, server, clock):
    p = mkpoller()
    p.poll_positions()
    p.poll_positions()
    a, b = server.locs()
    assert "from" not in a.url.params
    assert int(b.url.params["from"]) == FIX_MAX_MS - 120000
    server.requests.clear()
    p2 = mkpoller(use_from=False)
    p2.poll_positions()
    p2.poll_positions()
    assert all("from" not in r.url.params for r in server.locs())


def test_empty_response_is_success(mkpoller, server, tmp_path):
    server.loc = {"features": []}
    p = mkpoller()
    assert p.poll_positions() == 0
    st = p.status()
    assert st.locations.ok == 1 and st.locations.failed == 0
    assert not (tmp_path / "data" / "vessels").exists()


def test_backoff_on_429_retry_after(mkpoller, server, clock):
    server.loc_resp = lambda: httpx.Response(429, headers={"Retry-After": "120"})
    p = mkpoller()
    assert p.poll_positions() == 0
    st = p.status()
    assert "429" in st.locations.last_error and st.locations.failed == 1
    clock.t += 119
    p.tick()
    assert len(server.locs()) == 1
    clock.t += 2
    p.tick()
    assert len(server.locs()) == 2


def test_5xx_delay_sequence_and_reset(mkpoller, server, clock):
    server.loc_resp = lambda: httpx.Response(503)
    p = mkpoller()
    delays = []
    for _ in range(5):
        p.poll_positions()
        delays.append(p._pos.next_due - clock.t)
    assert delays == [60, 120, 240, 300, 300]
    server.loc_resp = None
    p.poll_positions()
    assert p._pos.next_due - clock.t == 60


def test_retry_after_capped(mkpoller, server, clock):
    server.loc_resp = lambda: httpx.Response(429, headers={"Retry-After": "99999"})
    p = mkpoller()
    p.poll_positions()
    assert p._pos.next_due - clock.t == 900


def test_error_then_recovery(mkpoller, server):
    server.loc_resp = lambda: httpx.Response(500)
    p = mkpoller()
    p.poll_positions()
    assert p.status().locations.last_error and p.status().locations.last_error_at
    server.loc_resp = None
    p.poll_positions()
    st = p.status()
    assert st.locations.last_error is None and st.locations.ok == 1 and st.locations.failed == 1


def test_static_poll_merges_and_persists(mkpoller, server, tmp_path):
    p = mkpoller()
    assert p.poll_static() == 3
    assert p.status().vessels_known == 3 and (tmp_path / "data" / "vessels" / "static.parquet").exists()
    server.ves = copy.deepcopy(VESSELS)
    server.ves[0]["destination"] = "HELSINKI"
    server.ves[0]["timestamp"] += 1000
    assert p.poll_static() == 3
    p2 = mkpoller()
    assert p2.status().vessels_known == 3
    df = read_static(tmp_path / "data")
    assert df.filter(df["mmsi"] == "667002070")["destination"][0] == "HELSINKI"


def test_static_failure_keeps_positions_running(mkpoller, server, tmp_path):
    server.ves_resp = lambda: httpx.Response(500)
    p = mkpoller()
    p.tick()
    st = p.status()
    assert rows(tmp_path / "data").height == 3
    assert st.vessels.failed == 1 and st.locations.last_error is None
    assert st.vessels.last_error is not None  # not cleared by the positions success
    assert st.last_error == st.vessels.last_error


def test_tick_schedule(mkpoller, server, clock):
    p = mkpoller()
    p.tick()
    assert (len(server.vess()), len(server.locs())) == (1, 1)
    clock.t += 60
    p.tick()
    assert (len(server.vess()), len(server.locs())) == (1, 2)
    clock.t += 540
    p.tick()
    assert (len(server.vess()), len(server.locs())) == (2, 3)


def test_run_max_ticks_and_stop(mkpoller, server, clock, tmp_path):
    p = mkpoller()
    p.run(max_ticks=3)
    assert len(server.locs()) == 3 and len(clock.sleeps) == 2  # ticks at t=0, 60, 120
    assert read_status(tmp_path / "data") is not None
    server.requests.clear()
    p2 = mkpoller(tmp_path / "d2")
    clock.on_sleep = p2.stop.set
    p2.run()
    assert len(server.locs()) == 1
    assert read_status(tmp_path / "d2") is not None


def test_network_error_does_not_raise(mkpoller, server):
    def boom():
        raise httpx.ConnectError("down")

    server.loc_resp = boom
    server.ves_resp = boom
    p = mkpoller()
    assert p.poll_positions() == 0
    p.poll_static()
    assert p.status().locations.failed == 1 and p.status().vessels.failed == 1


def test_future_vessel_does_not_push_from(mkpoller, server, clock):
    n = now_ms(clock)
    server.loc = payload(("230000001", n + 9 * 60_000), ("230000002", n - 5000), ("230000003", n + 11 * 60_000))
    p = mkpoller()
    assert p.poll_positions() == 2
    assert p._max_t_ms == n + 9 * 60_000
    p.poll_positions()
    assert int(server.locs()[1].url.params["from"]) <= n - 120000
    assert "230000003" not in p._last_t


def test_write_failure_then_retry_keeps_rows(mkpoller, monkeypatch, tmp_path):
    p = mkpoller()
    real = poller_mod.write_positions_atomic
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(*a, **k)

    monkeypatch.setattr(poller_mod, "write_positions_atomic", flaky)
    assert p.poll_positions() == 0
    st = read_status(tmp_path / "data")
    assert st.locations.failed == 1 and "disk full" in st.locations.last_error
    assert not (tmp_path / "data" / "vessels").exists()
    assert p.poll_positions() == 3
    assert p.status().locations.last_error is None


def test_static_write_failure_keeps_old_table(mkpoller, server, monkeypatch, tmp_path):
    p = mkpoller()
    p.poll_static()
    server.ves = copy.deepcopy(VESSELS)
    server.ves[0]["destination"] = "CHANGED"
    server.ves[0]["timestamp"] += 1000

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(writer_mod, "write_static_atomic", boom)
    p.poll_static()
    assert p.status().vessels.failed == 1
    assert "CHANGED" not in p._static["destination"].to_list()
    assert "CHANGED" not in read_static(tmp_path / "data")["destination"].to_list()


def test_unexpected_exception_does_not_kill_run(mkpoller, monkeypatch):
    def bad(*a, **k):
        raise ValueError("bug")

    monkeypatch.setattr(poller_mod, "normalize_locations", bad)
    p = mkpoller()
    p.run(max_ticks=2)
    st = p.status()
    assert st.locations.failed >= 1 and "bug" in st.locations.last_error


def test_stop_interrupts_real_sleep(server, tmp_path):
    s = AisSettings()
    p = AisPoller(s, tmp_path / "data", client=make_client(s, transport=httpx.MockTransport(server)))
    threading.Timer(0.2, p.stop.set).start()
    t0 = time.monotonic()
    p.run()
    assert time.monotonic() - t0 < 1.0
    assert read_status(tmp_path / "data") is not None


def test_static_error_not_cleared_by_positions_success(mkpoller, server):
    server.ves_resp = lambda: httpx.Response(500)
    p = mkpoller()
    p.poll_static()
    p.poll_positions()
    st = p.status()
    assert st.vessels.last_error and st.locations.last_error is None


def test_static_backoff_never_below_interval(mkpoller, server, clock):
    server.ves_resp = lambda: httpx.Response(500)
    p = mkpoller()
    p.poll_static()
    assert p._ves.next_due - clock.t == 600
    p.poll_static()
    assert p._ves.next_due - clock.t == 600
    server.ves_resp = lambda: httpx.Response(429, headers={"Retry-After": "900"})
    p.poll_static()
    assert p._ves.next_due - clock.t == 900


def test_status_snapshot_thread_safe(mkpoller):
    p = mkpoller()
    errors = []
    done = threading.Event()

    def reader():
        while not done.is_set():
            try:
                p.status()
            except Exception as e:  # pragma: no cover
                errors.append(e)

    th = threading.Thread(target=reader)
    th.start()
    for _ in range(5):
        p.poll_positions()
        p.poll_static()
    done.set()
    th.join()
    assert not errors


def test_status_file_written_on_failure(mkpoller, server, tmp_path):
    server.loc_resp = lambda: httpx.Response(500)
    p = mkpoller()
    p.poll_positions()
    st = read_status(tmp_path / "data")
    assert st.locations.failed == 1 and st.locations.last_error
    assert status_path(tmp_path / "data").name == "ais_ingest.json"


def test_restart_full_fetch_duplicates_deduped(mkpoller, server, tmp_path):
    p1 = mkpoller()
    p1.poll_positions()
    server.requests.clear()
    p2 = mkpoller()
    assert p2.poll_positions() == 3
    assert "from" not in server.locs()[0].url.params
    df = rows(tmp_path / "data")
    assert df.height == 3 and df.select(["mmsi", "t"]).is_unique().all()


def test_deduper_eviction(mkpoller, server, clock):
    n = now_ms(clock)
    server.loc = payload(("230000001", n - 1000))
    p = mkpoller()
    p.poll_positions()
    clock.t += 3660
    server.loc = payload(("230000002", n + 3660_000 - 1000))
    p.poll_positions()
    assert list(p._last_t) == ["230000002"]
    server.loc = payload(("230000001", n - 1000))
    assert p.poll_positions() == 1  # evicted entry: treated as new
