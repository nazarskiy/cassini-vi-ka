import json
import threading

import polars as pl
import pytest
from fastapi import FastAPI

from seclayer.config import Settings
from seclayer.facilities import overpass as op
from seclayer.facilities.model import KINDS
from seclayer.facilities.ring_fetch import RingFetcher, ring_fetch_extension
from seclayer.facilities.store import FacilityStore
from seclayer.facilities.testing import make_facility, write_facilities_parquet

from .test_build import DATA, Net

LAT, LON = 60.3184, 24.9633


def mk_client(net, cache):
    return op.OverpassClient(mirrors=("https://m0",), transport=net, sleep=lambda s: None, cache_dir=cache, max_attempts=2)


def fetcher(tmp_path, net, cache=None, **kw):
    kw.setdefault("start_thread", False)
    return RingFetcher(tmp_path, client_factory=lambda: mk_client(net, cache or tmp_path / "facilities_raw"), **kw)


def meta(tmp_path):
    return json.loads((tmp_path / "facilities_meta.json").read_text())


def region_ids(tmp_path):
    df = pl.read_parquet(tmp_path / "facilities.parquet")
    return {r["id"]: set(r["region_ids"]) for r in df.to_dicts()}


def seed_other(tmp_path):
    write_facilities_parquet(tmp_path / "facilities.parquet", [make_facility(id="osm-way-999")])


def test_schedule_returns_immediately_and_dedupes_pending(tmp_path):
    f = fetcher(tmp_path, Net())
    assert f.schedule(code="EFHK", lat=LAT, lon=LON) is True
    assert f.schedule(code="EFHK", lat=LAT, lon=LON) is True
    assert f.pending == ["EFHK"]
    assert f.run_pending() == 1
    assert f.pending == []


def test_schedule_backpressure_returns_false(tmp_path):
    f = fetcher(tmp_path, Net(), queue_max=2)
    assert f.schedule(code="A", lat=LAT, lon=LON) and f.schedule(code="B", lat=LAT, lon=LON)
    assert f.schedule(code="C", lat=LAT, lon=LON) is False


def test_merge_adds_ring_rows_and_updates_meta(tmp_path):
    seed_other(tmp_path)
    f = fetcher(tmp_path, Net())
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    regs = region_ids(tmp_path)
    assert regs["osm-way-999"] == {"test"}
    assert any("ring:EFHK:50" in r for r in regs.values())
    m = meta(tmp_path)
    entry = next(r for r in m["regions"] if r["id"] == "ring:EFHK:50")
    assert entry["status"] == "ok" and entry["centre"] == [LON, LAT] and entry["radius_km"] == 50
    assert sum(entry["counts"].values()) > 0 and m["total"] == len(regs) and set(m["counts"]) == set(KINDS)
    s = FacilityStore(tmp_path / "facilities.parquet")
    assert len(s) == len(regs)


def test_refetch_replaces_ring_rows_and_keeps_other_regions(tmp_path):
    seed_other(tmp_path)
    f = fetcher(tmp_path, Net())
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    full = len(region_ids(tmp_path))
    (tmp_path / "facilities_meta.json").unlink()  # forget the coverage so the ring is fetched again
    small = {k: v[:2] for k, v in DATA.items()}
    f2 = fetcher(tmp_path, Net(ring_data=small), cache=tmp_path / "cache2")
    f2.schedule(code="EFHK", lat=LAT, lon=LON)
    f2.run_pending()
    regs = region_ids(tmp_path)
    assert len(regs) < full and "osm-way-999" in regs and regs["osm-way-999"] == {"test"}


def test_failure_sets_meta_last_error_and_keeps_parquet(tmp_path):
    seed_other(tmp_path)
    before = (tmp_path / "facilities.parquet").read_bytes()
    f = fetcher(tmp_path, Net(fail={"hospital"}), retry_delay_s=3600)
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    assert (tmp_path / "facilities.parquet").read_bytes() == before
    m = meta(tmp_path)
    assert m["last_error"]["region"] == "ring:EFHK:50" and m["last_error"]["error"]
    entry = next(r for r in m["regions"] if r["id"] == "ring:EFHK:50")
    assert entry["status"] == "failed" and entry["error"]
    f.close()  # cancels the retry timer


def test_failure_retries_once_after_delay(tmp_path):
    net = Net(fail={"hospital"})
    f = fetcher(tmp_path, net, retry_delay_s=0.01)
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    for _ in range(200):
        if f.pending:
            break
        threading.Event().wait(0.01)
    assert f.pending == ["EFHK"]
    net.fail = set()
    assert f.run_pending() == 1
    assert next(r for r in meta(tmp_path)["regions"] if r["id"] == "ring:EFHK:50")["status"] == "ok"
    f.close()


def test_failed_retry_is_not_retried_again(tmp_path):
    f = fetcher(tmp_path, Net(fail={"hospital"}), retry_delay_s=0.01)
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    for _ in range(200):
        if f.pending:
            break
        threading.Event().wait(0.01)
    f.run_pending()
    threading.Event().wait(0.1)
    assert f.pending == []
    assert f.run_pending() == 0


def test_skip_when_ring_already_covered(tmp_path):
    f = fetcher(tmp_path, Net())
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    f.run_pending()
    net2 = Net()
    f2 = fetcher(tmp_path, net2, cache=tmp_path / "cache2")
    f2.schedule(code="EFHL", lat=LAT + 0.1, lon=LON + 0.1)  # ~13 km away, within 25 km
    f2.run_pending()
    assert net2.calls == []
    f2.schedule(code="FAR", lat=LAT + 3, lon=LON)  # ~330 km away
    f2.run_pending()
    assert net2.calls


def test_close_stops_worker(tmp_path):
    f = RingFetcher(tmp_path, client_factory=lambda: mk_client(Net(), tmp_path / "facilities_raw"))
    f.schedule(code="EFHK", lat=LAT, lon=LON)
    for _ in range(300):
        if not f.pending:
            break
        threading.Event().wait(0.02)
    t = f._thread
    assert t is not None and t.name == "seclayer-facilities-ring"
    f.close()
    assert not t.is_alive()
    assert f.schedule(code="X", lat=LAT, lon=LON) is False


@pytest.mark.parametrize("value,installed", [("0", False), (None, True), ("1", True)])
def test_live_runner_installs_fetcher_unless_env_0(tmp_path, value, installed):
    env = {} if value is None else {"SECLAYER_FACILITIES_RING_FETCH": value}
    app = FastAPI()
    app.state.lifespan_hooks = []
    ring_fetch_extension(Settings(_env_file=None, data_dir=tmp_path), env)(app)
    assert (app.state.ring_fetcher is not None) is installed
    assert len(app.state.lifespan_hooks) == (1 if installed else 0)
    if installed:
        assert isinstance(app.state.ring_fetcher, RingFetcher) and app.state.ring_fetcher.pending == []
