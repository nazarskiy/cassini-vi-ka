"""Hourly-partitioned vessel position Parquet files, range scan, and the static metadata table."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from seclayer.models import utcnow

from .normalize import POSITION_SCHEMA, STATIC_SCHEMA, empty_positions, empty_static

log = logging.getLogger(__name__)
_REQUIRED = ("mmsi", "t", "lat", "lon")


def vessels_dir(data_dir: Path) -> Path:
    return data_dir / "vessels"


def static_path(data_dir: Path) -> Path:
    return vessels_dir(data_dir) / "static.parquet"


def _hour_dir(data_dir: Path, hour: datetime) -> Path:
    return vessels_dir(data_dir) / f"dt={hour:%Y-%m-%d}" / f"hour={hour:%H}"


def _conform(df: pl.DataFrame) -> pl.DataFrame:
    missing = [c for c in _REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"missing required columns: {missing}")
    out = df.select(
        [
            pl.col(n).cast(dt) if n in df.columns else pl.lit(None, dtype=dt).alias(n)
            for n, dt in POSITION_SCHEMA.items()
        ]
    )
    for n in _REQUIRED:
        if out[n].null_count():
            raise ValueError(f"required column {n!r} contains nulls")
    return out


def _write_parquet_atomic(df: pl.DataFrame, final: Path) -> None:
    tmp = final.with_name("." + final.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            df.write_parquet(f, compression="zstd")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)  # no-op after a successful replace


def write_positions_atomic(df: pl.DataFrame, data_dir: Path, *, flush_at: datetime | None = None) -> list[Path]:
    """Split df by floor(t, 1h); write <vessels>/dt=YYYY-MM-DD/hour=HH/part-live-<flush_ms>-<uuid8>.parquet per hour."""
    if df.is_empty():
        return []
    df = _conform(df)
    flush_ms = int((flush_at or utcnow()).timestamp() * 1000)
    paths: list[Path] = []
    for part in df.with_columns(pl.col("t").dt.truncate("1h").alias("_hour")).partition_by("_hour"):
        hour = part["_hour"][0]
        final_dir = _hour_dir(data_dir, hour)
        final_dir.mkdir(parents=True, exist_ok=True)
        final = final_dir / f"part-live-{flush_ms}-{uuid.uuid4().hex[:8]}.parquet"
        _write_parquet_atomic(part.drop("_hour"), final)
        paths.append(final)
    return paths


def scan_vessel_states(data_dir: Path, start: datetime, end: datetime) -> pl.LazyFrame:
    """Rows with start <= t < end, unique on (mmsi, t) (first wins), sorted by (mmsi, t)."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    files: list[Path] = []
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour < end:
        d = _hour_dir(data_dir, hour)
        if d.is_dir():
            files.extend(p for p in sorted(d.glob("*.parquet")) if not p.name.startswith("."))
        hour += timedelta(hours=1)
    if not files:
        return empty_positions().lazy()
    return (
        pl.scan_parquet(files, schema=POSITION_SCHEMA)
        .filter((pl.col("t") >= start) & (pl.col("t") < end))
        .unique(subset=["mmsi", "t"], keep="first", maintain_order=True)
        .sort("mmsi", "t")
    )


def read_static(data_dir: Path) -> pl.DataFrame:
    path = static_path(data_dir)
    if not path.exists():
        return empty_static()
    try:
        return pl.read_parquet(path).select(list(STATIC_SCHEMA)).cast(STATIC_SCHEMA)
    except Exception as exc:  # corrupt or wrong shape: replaced on the next successful static poll
        log.warning("static table %s unreadable (%s); treating as empty", path, exc)
        return empty_static()


_FILL = ("imo", "name", "callsign", "ship_type")


def merge_static(old: pl.DataFrame, new: pl.DataFrame) -> pl.DataFrame:
    """Latest row per mmsi (ties: new wins); imo/name/callsign/ship_type null-filled from older rows."""
    both = pl.concat(
        [
            old.select(list(STATIC_SCHEMA)).with_columns(pl.lit(0, pl.Int8).alias("_src")),
            new.select(list(STATIC_SCHEMA)).with_columns(pl.lit(1, pl.Int8).alias("_src")),
        ]
    )
    if both.is_empty():
        return empty_static()
    both = both.sort("mmsi", "updated_at", "_src")  # newest last within each mmsi
    fills = [pl.col(c).drop_nulls().last().alias(c) for c in _FILL]
    filled = both.group_by("mmsi").agg(fills)
    last = both.group_by("mmsi").agg(
        [pl.col(c).last() for c in STATIC_SCHEMA if c not in ("mmsi", *_FILL)]
    )
    out = last.join(filled, on="mmsi", how="inner")
    return out.select(list(STATIC_SCHEMA)).cast(STATIC_SCHEMA).sort("mmsi")


def write_static_atomic(df: pl.DataFrame, data_dir: Path) -> Path:
    final = static_path(data_dir)
    final.parent.mkdir(parents=True, exist_ok=True)
    _write_parquet_atomic(df.select(list(STATIC_SCHEMA)).cast(STATIC_SCHEMA), final)
    return final


STATIC_LOCK = threading.Lock()


def update_static(data_dir: Path, new: pl.DataFrame) -> pl.DataFrame:
    """Under STATIC_LOCK: read_static, merge_static(old, new), write_static_atomic; returns the merged table.
    An empty `new` writes nothing (the current table is returned)."""
    with STATIC_LOCK:
        old = read_static(data_dir)
        if new.is_empty():
            return old
        merged = merge_static(old, new)
        write_static_atomic(merged, data_dir)
        return merged
