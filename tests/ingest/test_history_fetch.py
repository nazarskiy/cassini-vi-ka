import hashlib
from datetime import date

import httpx
import polars as pl

from seclayer.ingest.history import SlotKey, build_adhoc_plan, scan_history
from seclayer.ingest.history.fetch import HistoryFetcher
from seclayer.ingest.history.store import airfield_path, read_meta
from seclayer.ingest.history.tar import walk_heatmap_index
from seclayer.ingest.history.testing import FakeGitHub, build_day_tar, make_settings, synthetic_heatmaps
from seclayer.ingest.schema import STATE_SCHEMA

DAY = date(2025, 9, 22)
DAY2 = date(2025, 9, 23)


def make(tmp_path, days, **kw):
    fake = FakeGitHub()
    for d, tar in days.items():
        fake.add_day(d, tar)
    settings = make_settings(tmp_path, **kw)
    fetcher = HistoryFetcher(settings, client=httpx.Client(transport=httpx.MockTransport(fake)), sleep=lambda s: None)
    return fake, settings, fetcher


def plan_for(tmp_path, days, slots):
    return build_adhoc_plan(days, slots, data_dir=tmp_path)


def test_fetch_end_to_end_exact_bytes(tmp_path):
    maps = synthetic_heatmaps(DAY, [36, 37, 38, 39], ekch_slots=[37, 38])
    tar = build_day_tar(DAY, maps, order=[38, 36, 39, 37])
    fake, settings, fetcher = make(tmp_path, {DAY: tar})
    plan = plan_for(tmp_path, [DAY], [36, 37, 38, 39])
    summary = fetcher.fetch_plan(plan)
    assert summary.ok and [r.status for r in summary.results] == ["fetched"] * 4

    for s in (37, 38):
        df = pl.read_parquet(airfield_path(tmp_path, SlotKey(DAY, s), "EKCH"))
        assert df.schema == STATE_SCHEMA and df.height == 3
        assert sorted(set(df["icao24"])) == ["45fe4b", "4aca83"] and "NSZ2913" in set(df["callsign"])
    assert not airfield_path(tmp_path, SlotKey(DAY, 36), "EKCH").exists()
    meta = read_meta(tmp_path, SlotKey(DAY, 37))
    assert meta.raw_sha256 == hashlib.sha256(maps[37]).hexdigest() and meta.raw_bytes == len(maps[37])
    assert meta.airfields["EKCH"] == 3 and meta.release_tag.startswith("v2025.09.22")
    assert not list((settings.cache_dir / "raw").rglob("*.bin.ttf*"))  # raw files deleted

    # no byte other than the 512-byte headers and the four members was requested
    gets = [r for r in fake.requests if r.method == "GET" and "githubusercontent" in r.url]
    n_headers = 4 + 4 + 1  # ./, LICENSE, README, acas, four heatmaps, the traces entry that ends the walk
    assert sum(r.range_length for r in gets) == 512 * n_headers + sum(len(m) for m in maps.values())
    assert sum(r.bytes_downloaded for r in summary.results) == sum(len(m) for m in maps.values())
    index = walk_heatmap_index(lambda o, n: tar[o : o + n])
    sizes = fetcher.exact_sizes(plan_for(tmp_path / "fresh", [DAY], [36, 37, 99 % 48]))
    assert sizes == {SlotKey(DAY, s): index.slots[s][1] for s in (36, 37)}


def test_second_run_makes_zero_requests(tmp_path):
    maps = synthetic_heatmaps(DAY, range(36, 41), ekch_slots=[37])
    tar = build_day_tar(DAY, maps)
    fake, settings, fetcher = make(tmp_path, {DAY: tar})
    plan = plan_for(tmp_path, [DAY], [36, 37, 38, 39])
    assert fetcher.fetch_plan(plan).ok
    fake.requests.clear()

    again = HistoryFetcher(settings, client=httpx.Client(transport=httpx.MockTransport(fake)))
    summary = again.fetch_plan(plan_for(tmp_path, [DAY], [36, 37, 38, 39]))
    assert [r.status for r in summary.results] == ["skipped_done"] * 4 and fake.requests == []

    third = HistoryFetcher(settings, client=httpx.Client(transport=httpx.MockTransport(fake)), sleep=lambda s: None)
    assert third.fetch_slot(SlotKey(DAY, 40)).status == "fetched"
    assert not [r for r in fake.requests if "api.github.com" in r.url]  # release resolution is cached on disk
    assert not [r for r in fake.requests if r.range_length == 512]  # the tar index is cached too


def test_corrupt_gzip_redownloaded_once(tmp_path):
    maps = synthetic_heatmaps(DAY, [36, 37, 38, 39], ekch_slots=[37])
    tar = build_day_tar(DAY, maps)
    index = walk_heatmap_index(lambda o, n: tar[o : o + n])
    off37, size37 = index.slots[37]
    fake, settings, fetcher = make(tmp_path, {DAY: tar})
    fake.corrupt(off37 + size37 // 2, times=1)
    r = {x.key.slot: x for x in fetcher.fetch_plan(plan_for(tmp_path, [DAY], [36, 37, 38])).results}
    assert r[37].status == "fetched" and r[37].bytes_downloaded == 2 * size37  # downloaded twice
    assert r[36].status == r[38].status == "fetched"
    assert scan_history(tmp_path, "EKCH", SlotKey(DAY, 37).start, SlotKey(DAY, 38).start).collect().height == 3

    # corrupt both times: failed, the other slots are unaffected
    fake2, _, fetcher2 = make(tmp_path / "b", {DAY: tar})
    fake2.corrupt(off37 + size37 // 2, times=2)
    r2 = {x.key.slot: x for x in fetcher2.fetch_plan(plan_for(tmp_path / "b", [DAY], [36, 37, 38])).results}
    assert r2[37].status == "failed" and "corrupt" in r2[37].error
    assert r2[36].status == r2[38].status == "fetched"
    assert not list((tmp_path / "b" / "cache").rglob("37.bin.ttf*"))

    # a full-size raw file left by a crash is reused without a data request
    off39, size39 = index.slots[39]
    raw = settings.cache_dir / "raw" / "dt=2025-09-22" / "39.bin.ttf"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(tar[off39 : off39 + size39])
    fake.requests.clear()
    res = fetcher.fetch_slot(SlotKey(DAY, 39))
    assert res.status == "fetched" and res.bytes_downloaded == 0 and fake.requests == []
    assert not raw.exists()


def test_missing_slot_and_missing_release(tmp_path):
    maps = synthetic_heatmaps(DAY, [38, 40], ekch_slots=[38])
    fake, _, fetcher = make(tmp_path, {DAY: build_day_tar(DAY, maps)})
    summary = fetcher.fetch_plan(plan_for(tmp_path, [DAY, DAY2], [38, 39]))
    by = {(r.key.day, r.key.slot): r for r in summary.results}
    assert by[(DAY, 38)].status == "fetched" and by[(DAY, 39)].status == "missing_in_archive"
    assert by[(DAY2, 38)].status == by[(DAY2, 39)].status == "failed"
    assert "no release" in by[(DAY2, 38)].error
    assert not summary.ok
    assert read_meta(tmp_path, SlotKey(DAY, 39)) is None  # a missing slot is not stored

    only_day1 = fetcher.fetch_plan(plan_for(tmp_path, [DAY], [38, 39]))
    assert only_day1.ok and [r.status for r in only_day1.results] == ["skipped_done", "missing_in_archive"]
