"""Hourly-partitioned Parquet state files: atomic write and range scan."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from seclayer.models import utcnow

from .schema import STATE_SCHEMA, conform, empty_states


def states_dir(data_dir: Path) -> Path:
    return data_dir / "states"


def _hour_dir(data_dir: Path, hour: datetime) -> Path:
    return states_dir(data_dir) / f"dt={hour:%Y-%m-%d}" / f"hour={hour:%H}"


def write_states_atomic(df: pl.DataFrame, data_dir: Path, *, flush_at: datetime | None = None) -> list[Path]:
    """Split df by floor(t, 1h); per hour write <states_dir>/dt=YYYY-MM-DD/hour=HH/part-live-<flush_ms>-<uuid8>.parquet.

    Empty df writes nothing and returns []. Each file is written to a hidden .tmp, fsynced, then renamed.
    """
    if df.is_empty():
        return []
    df = conform(df)
    flush_ms = int((flush_at or utcnow()).timestamp() * 1000)
    paths: list[Path] = []
    for part in df.with_columns(pl.col("t").dt.truncate("1h").alias("_hour")).partition_by("_hour"):
        hour = part["_hour"][0]
        final_dir = _hour_dir(data_dir, hour)
        final_dir.mkdir(parents=True, exist_ok=True)
        final = final_dir / f"part-live-{flush_ms}-{uuid.uuid4().hex[:8]}.parquet"
        tmp = final.with_name("." + final.name + ".tmp")
        try:
            with open(tmp, "wb") as f:
                part.drop("_hour").write_parquet(f, compression="zstd")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, final)
        finally:
            tmp.unlink(missing_ok=True)  # no-op after a successful replace
        paths.append(final)
    return paths


def scan_states(data_dir: Path, start: datetime, end: datetime) -> pl.LazyFrame:
    """Rows with start <= t < end, STATE_SCHEMA columns, unique on (icao24, t) (first wins), sorted by (icao24, t).

    Lists only '*.parquet' in the hour directories the range touches (never '.tmp'); no files -> empty LazyFrame
    with STATE_SCHEMA. A 2 h window globs about 480 files (one per cycle per hour at 15 s); no compaction in T03.
    """
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    files: list[Path] = []
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour < end:
        d = _hour_dir(data_dir, hour)
        if d.is_dir():
            files.extend(sorted(d.glob("*.parquet")))
        hour += timedelta(hours=1)
    if not files:
        return empty_states().lazy()
    return (
        pl.scan_parquet(files, schema=STATE_SCHEMA)
        .filter((pl.col("t") >= start) & (pl.col("t") < end))
        .unique(subset=["icao24", "t"], keep="first", maintain_order=True)
        .sort("icao24", "t")
    )
