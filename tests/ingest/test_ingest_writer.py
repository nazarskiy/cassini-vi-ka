import os
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from seclayer.ingest.schema import STATE_SCHEMA, conform
from seclayer.ingest.writer import scan_states, states_dir, write_states_atomic


def mk(rows):
    """rows: (icao24, datetime)"""
    return conform(pl.DataFrame({
        "icao24": [r[0] for r in rows],
        "t": [r[1] for r in rows],
        "lat": [50.0] * len(rows),
        "lon": [14.0] * len(rows),
        "on_ground": [False] * len(rows),
        "source": ["adsb.fi"] * len(rows),
    }))


def T(h, m=0, s=0, ms=0):
    return datetime(2026, 11, 27, h, m, s, ms * 1000, tzinfo=UTC)


def test_write_roundtrip_and_schema(tmp_path):
    df = mk([("aaaaa1", T(23, 13, 35, 949)), ("aaaaa2", T(23, 13, 17, 766))])
    paths = write_states_atomic(df, tmp_path, flush_at=T(23, 14))
    assert len(paths) == 1
    p = paths[0]
    assert p.parent == states_dir(tmp_path) / "dt=2026-11-27" / "hour=23"
    assert p.name.startswith("part-live-") and p.suffix == ".parquet"
    back = pl.read_parquet(p)
    assert back.schema == STATE_SCHEMA
    assert back.equals(df)


def test_hour_boundary_split(tmp_path):
    df = mk([("aaaaa1", T(22, 59, 58)), ("aaaaa1", T(23, 0, 2))])
    paths = write_states_atomic(df, tmp_path)
    assert sorted(p.parent.name for p in paths) == ["hour=22", "hour=23"]


def test_atomicity(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_states_atomic(mk([("aaaaa1", T(23, 1))]), tmp_path)
    assert not list(tmp_path.rglob("*.parquet")) and not list(tmp_path.rglob("*.tmp"))
    monkeypatch.undo()
    d = states_dir(tmp_path) / "dt=2026-11-27" / "hour=23"
    d.mkdir(parents=True, exist_ok=True)
    (d / ".part-x.parquet.tmp").write_bytes(b"junk")
    assert scan_states(tmp_path, T(23), T(0) + timedelta(days=1)).collect().is_empty()


def test_scan_states_range_dedupe_sort_empty(tmp_path):
    empty = scan_states(tmp_path, T(22), T(23))
    assert empty.collect_schema() == STATE_SCHEMA and empty.collect().is_empty()
    write_states_atomic(mk([("bbbbb2", T(23, 10)), ("aaaaa1", T(23, 11)), ("aaaaa1", T(23, 12))]), tmp_path)
    write_states_atomic(mk([("aaaaa1", T(23, 11)), ("aaaaa1", T(23, 40)), ("ccccc3", T(22, 59))]), tmp_path)
    out = scan_states(tmp_path, T(23, 0), T(23, 30)).collect()
    assert out.select("icao24", "t").rows() == [
        ("aaaaa1", T(23, 11)), ("aaaaa1", T(23, 12)), ("bbbbb2", T(23, 10)),
    ]
    assert out.schema == STATE_SCHEMA
    # range crossing two hour directories
    assert scan_states(tmp_path, T(22, 0), T(23, 30)).collect().height == 4


def test_empty_frame_writes_nothing(tmp_path):
    from seclayer.ingest.schema import empty_states

    assert write_states_atomic(empty_states(), tmp_path) == []
    assert not states_dir(tmp_path).exists()
