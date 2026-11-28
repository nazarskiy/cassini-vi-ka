import os
import re
from datetime import UTC, datetime

import polars as pl
import pytest

from seclayer.ingest.ais import writer
from seclayer.ingest.ais.normalize import POSITION_SCHEMA, empty_positions
from seclayer.ingest.ais.writer import scan_vessel_states, vessels_dir, write_positions_atomic


def D(h, m=0, s=0, day=28):
    return datetime(2026, 11, day, h, m, s, tzinfo=UTC)


def frame(rows):
    """rows: (mmsi, t, lat)"""
    return pl.DataFrame(
        {"mmsi": [r[0] for r in rows], "t": [r[1] for r in rows], "lat": [r[2] for r in rows],
         "lon": [20.0] * len(rows), "sog": [1.0] * len(rows)},
        schema_overrides={"t": pl.Datetime("us", "UTC")},
    )


def test_write_roundtrip_and_schema(tmp_path):
    paths = write_positions_atomic(frame([("230000001", D(14, 1), 60.0)]), tmp_path)
    df = pl.read_parquet(paths[0])
    assert df.schema == POSITION_SCHEMA and df["mmsi"][0] == "230000001" and df["cog"][0] is None


def test_layout_and_hour_split(tmp_path):
    paths = write_positions_atomic(
        frame([("230000001", D(13, 59), 60.0), ("230000001", D(14, 1), 60.1)]), tmp_path, flush_at=D(14, 2)
    )
    assert len(paths) == 2
    rel = sorted(str(p.relative_to(vessels_dir(tmp_path))) for p in paths)
    ms_ = int(D(14, 2).timestamp() * 1000)
    assert re.fullmatch(rf"dt=2026-11-28/hour=13/part-live-{ms_}-[0-9a-f]{{8}}\.parquet", rel[0])
    assert re.fullmatch(rf"dt=2026-11-28/hour=14/part-live-{ms_}-[0-9a-f]{{8}}\.parquet", rel[1])


def test_two_flushes_same_instant_do_not_collide(tmp_path):
    a = write_positions_atomic(frame([("230000001", D(14, 1), 60.0)]), tmp_path, flush_at=D(14, 2))
    b = write_positions_atomic(frame([("230000002", D(14, 1), 60.0)]), tmp_path, flush_at=D(14, 2))
    assert a[0] != b[0] and a[0].exists() and b[0].exists()
    assert scan_vessel_states(tmp_path, D(14), D(15)).collect().height == 2


def test_atomicity(tmp_path, monkeypatch):
    def boom(*a):
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_positions_atomic(frame([("230000001", D(14, 1), 60.0)]), tmp_path)
    left = [p for p in vessels_dir(tmp_path).rglob("*") if p.is_file()]
    assert left == []


def test_empty_writes_nothing(tmp_path):
    assert write_positions_atomic(empty_positions(), tmp_path) == []
    assert not vessels_dir(tmp_path).exists()


def test_scan_range_dedupe_sort(tmp_path):
    write_positions_atomic(frame([("230000002", D(14, 10), 1.0), ("230000001", D(14, 20), 2.0)]), tmp_path)
    write_positions_atomic(frame([("230000002", D(14, 10), 9.0), ("230000001", D(14, 0), 3.0),
                                  ("230000001", D(14, 30), 4.0)]), tmp_path)
    hour_dir = next(vessels_dir(tmp_path).glob("dt=*/hour=14"))
    (hour_dir / ".part-x.parquet.tmp").write_bytes(b"junk")
    df = scan_vessel_states(tmp_path, D(14, 0), D(14, 30)).collect()
    assert list(zip(df["mmsi"], df["t"], strict=True)) == [
        ("230000001", D(14, 0)), ("230000001", D(14, 20)), ("230000002", D(14, 10))]
    assert df.filter(pl.col("mmsi") == "230000002")["lat"][0] == 1.0  # first wins (sorted file order)


def test_scan_empty(tmp_path):
    df = scan_vessel_states(tmp_path, D(0), D(1)).collect()
    assert df.is_empty() and df.schema == POSITION_SCHEMA


def test_scan_naive_datetime_rejected(tmp_path):
    with pytest.raises(ValueError):
        scan_vessel_states(tmp_path, datetime(2026, 11, 28), D(1))


def test_scan_spans_hours_with_missing_dir(tmp_path):
    write_positions_atomic(frame([("230000001", D(13, 5), 1.0), ("230000001", D(15, 5), 2.0)]), tmp_path)
    assert not (vessels_dir(tmp_path) / "dt=2026-11-28" / "hour=14").exists()
    assert scan_vessel_states(tmp_path, D(13), D(16)).collect().height == 2
    assert writer.static_path(tmp_path).name == "static.parquet"


def test_conform_rejects_null_mmsi(tmp_path):
    df = frame([("230000001", D(14, 1), 60.0)]).with_columns(pl.lit(None, pl.String).alias("mmsi"))
    with pytest.raises(ValueError):
        write_positions_atomic(df, tmp_path)
    with pytest.raises(ValueError):
        write_positions_atomic(frame([("230000001", D(14, 1), 60.0)]).drop("lat"), tmp_path)
    assert not vessels_dir(tmp_path).exists()
