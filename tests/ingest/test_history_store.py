import os
from datetime import UTC, date, datetime, timedelta

import polars as pl

from seclayer.ingest.history import (
    SlotKey,
    SlotMeta,
    data_intervals,
    is_slot_done,
    missing_slots,
    read_meta,
    scan_history,
    write_slot,
)
from seclayer.ingest.history.store import airfield_path, meta_path, slot_dir
from seclayer.ingest.schema import STATE_SCHEMA, conform
from seclayer.ingest.writer import states_dir

D = date(2025, 9, 22)


def utc(h, m=0, day=22):
    return datetime(2025, 9, day, h, m, tzinfo=UTC)


def key(slot, day=D):
    return SlotKey(day, slot)


def rows(k, offsets_s, icao="aaaaaa"):
    ts = [k.start + timedelta(seconds=s) for s in offsets_s]
    return conform(pl.DataFrame({
        "icao24": [icao] * len(ts), "t": ts, "lat": [55.6] * len(ts), "lon": [12.6] * len(ts),
        "on_ground": [False] * len(ts), "source": ["adsb.lol-history"] * len(ts),
    }))


def meta(k, airfields, radius=100.0, **kw):
    return SlotMeta(
        day=k.day, slot=k.slot, covered_start=k.start, covered_end=k.end, repo="adsblol/globe_history_2025",
        release_tag="v2025.09.22-planes-readsb-prod-0", asset_name="v2025.09.22-planes-readsb-prod-0.tar.aa",
        radius_km=radius, airfields=airfields, raw_bytes=10, raw_sha256="ab", records_total=5, positions_total=4,
        decoded_at=utc(9), **kw,
    )


def test_write_scan_missing_and_data_intervals(tmp_path, monkeypatch):
    f36, f37 = rows(key(36), [0, 600, 1790]), rows(key(37), [0, 10])
    write_slot(tmp_path, key(36), {"EKCH": f36}, meta(key(36), {"EKCH": 3}))
    write_slot(tmp_path, key(37), {"EKCH": f37}, meta(key(37), {"EKCH": 2}))
    write_slot(tmp_path, key(39), {"EKCH": pl.DataFrame(schema=STATE_SCHEMA)}, meta(key(39), {"EKCH": 0}))

    d = states_dir(tmp_path) / "hist" / "dt=2025-09-22" / "slot=36"
    assert slot_dir(tmp_path, key(36)) == d
    assert sorted(p.name for p in d.iterdir()) == ["_meta.json", "airfield=EKCH.parquet"]
    assert not list(states_dir(tmp_path).rglob("*.tmp"))
    assert not airfield_path(tmp_path, key(39), "EKCH").exists()  # zero rows: meta only
    assert pl.read_parquet(airfield_path(tmp_path, key(36), "EKCH")).equals(f36)
    assert pl.read_parquet(airfield_path(tmp_path, key(36), "EKCH")).schema == STATE_SCHEMA
    m = read_meta(tmp_path, key(36))
    assert m.covered_start == utc(18, 0) and m.covered_end == utc(18, 30)
    assert '"covered_start":"2025-09-22T18:00:00Z"' in meta_path(tmp_path, key(36)).read_text()

    got = scan_history(tmp_path, "EKCH", utc(18, 0), utc(20, 0)).collect()
    assert got.schema == STATE_SCHEMA and got.height == 5
    assert got["t"].to_list() == sorted(got["t"].to_list())
    cut = scan_history(tmp_path, "EKCH", utc(18, 5), utc(19, 0)).collect()  # the 18:00:00 row is cut off
    assert cut.height == 4 and cut["t"].min() >= utc(18, 5)
    cut2 = scan_history(tmp_path, "EKCH", utc(18, 0), utc(18, 10)).collect()
    assert cut2.height == 1  # t == 18:10:00 is excluded (half-open)

    # crossing midnight reads slots (day, 47) and (day+1, 0)
    k47, k0 = key(47), key(0, date(2025, 9, 23))
    write_slot(tmp_path, k47, {"EKCH": rows(k47, [5])}, meta(k47, {"EKCH": 1}))
    write_slot(tmp_path, k0, {"EKCH": rows(k0, [5])}, meta(k0, {"EKCH": 1}))
    both = scan_history(tmp_path, "EKCH", utc(23, 30), utc(0, 30, day=23)).collect()
    assert both.height == 2

    assert scan_history(tmp_path, "EKCH", utc(1), utc(2)).collect_schema() == STATE_SCHEMA
    assert scan_history(tmp_path, "EKCH", utc(1), utc(2)).collect().is_empty()
    assert scan_history(tmp_path, "EDDM", utc(18), utc(20)).collect().is_empty()

    assert missing_slots(tmp_path, "EKCH", utc(18), utc(20, 30)) == [key(38), key(40)]
    assert missing_slots(tmp_path, "EDDM", utc(18), utc(18, 30)) == [key(36)]
    assert data_intervals(tmp_path, "EKCH", utc(18), utc(20, 30)) == [(utc(18), utc(19)), (utc(19, 30), utc(20))]
    assert data_intervals(tmp_path, "EKCH", utc(18, 10), utc(18, 40)) == [(utc(18, 10), utc(18, 40))]

    # a failing meta write leaves the slot not done and missing
    k = key(41)
    real = os.replace

    def failing(src, dst, *a, **kw):
        if str(dst).endswith("_meta.json"):
            raise OSError("boom")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(os, "replace", failing)
    try:
        write_slot(tmp_path, k, {"EKCH": rows(k, [0])}, meta(k, {"EKCH": 1}))
    except OSError:
        pass
    monkeypatch.setattr(os, "replace", real)
    assert not is_slot_done(tmp_path, k, ["EKCH"], 100.0)
    assert k in missing_slots(tmp_path, "EKCH", utc(20, 30), utc(21))
    assert not list(slot_dir(tmp_path, k).glob(".*tmp"))


def test_is_slot_done_conditions(tmp_path):
    k = key(36)
    write_slot(tmp_path, k, {"EKCH": rows(k, [0])}, meta(k, {"EKCH": 1}))
    assert is_slot_done(tmp_path, k, ["EKCH"], 100.0)
    assert not is_slot_done(tmp_path, k, ["EKCH"], 80.0)
    assert not is_slot_done(tmp_path, k, ["EKCH", "EDDM"], 100.0)
    assert not is_slot_done(tmp_path, key(37), ["EKCH"], 100.0)

    # writing another airfield merges into one meta
    write_slot(tmp_path, k, {"EDDM": rows(k, [10], "bbbbbb")}, meta(k, {"EDDM": 1}))
    assert read_meta(tmp_path, k).airfields == {"EKCH": 1, "EDDM": 1}
    assert is_slot_done(tmp_path, k, ["EKCH", "EDDM"], 100.0)

    # idempotent rewrite
    write_slot(tmp_path, k, {"EKCH": rows(k, [0])}, meta(k, {"EKCH": 1}))
    assert read_meta(tmp_path, k).airfields == {"EKCH": 1, "EDDM": 1}
    assert len(scan_history(tmp_path, "EKCH", utc(18), utc(18, 30)).collect()) == 1

    # deleting a parquet file with rows > 0
    airfield_path(tmp_path, k, "EDDM").unlink()
    assert not is_slot_done(tmp_path, k, ["EKCH", "EDDM"], 100.0)
    # corrupt meta and a foreign format_version
    mp = meta_path(tmp_path, k)
    good = mp.read_text()
    mp.write_text("{not json")
    assert read_meta(tmp_path, k) is None and not is_slot_done(tmp_path, k, ["EKCH"], 100.0)
    mp.write_text(good.replace('"format_version":1', '"format_version":99'))
    assert read_meta(tmp_path, k) is None

    # another radius drops stale parquet files and keeps only the new set
    mp.write_text(good)
    write_slot(tmp_path, k, {"EKCH": rows(k, [0])}, meta(k, {"EKCH": 1}, radius=80.0))
    assert read_meta(tmp_path, k).airfields == {"EKCH": 1}
    assert not airfield_path(tmp_path, k, "EDDM").exists()
    assert is_slot_done(tmp_path, k, ["EKCH"], 80.0)
