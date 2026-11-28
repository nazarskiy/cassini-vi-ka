"""Per-slot Parquet store for decoded history, plus the read API (scan_history, missing_slots, data_intervals)."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
from pydantic import ValidationError

from seclayer.ingest.schema import STATE_SCHEMA, conform, empty_states
from seclayer.ingest.writer import states_dir
from seclayer.models import UtcDatetime, _Base

from .plan import SlotKey, slots_overlapping

FORMAT_VERSION: int = 1


def hist_dir(data_dir: Path) -> Path:
    return states_dir(data_dir) / "hist"


def slot_dir(data_dir: Path, key: SlotKey) -> Path:
    return hist_dir(data_dir) / f"dt={key.day:%Y-%m-%d}" / f"slot={key.slot:02d}"


def airfield_path(data_dir: Path, key: SlotKey, icao: str) -> Path:
    return slot_dir(data_dir, key) / f"airfield={icao}.parquet"


def meta_path(data_dir: Path, key: SlotKey) -> Path:
    return slot_dir(data_dir, key) / "_meta.json"


class SlotMeta(_Base):
    format_version: int = FORMAT_VERSION
    day: date
    slot: int
    covered_start: UtcDatetime  # slot start
    covered_end: UtcDatetime  # slot start + 30 min
    repo: str
    release_tag: str
    asset_name: str
    radius_km: float
    airfields: dict[str, int]  # ICAO -> rows written (0 = processed, nothing near it)
    raw_bytes: int
    raw_sha256: str  # of the downloaded bytes; populated even with keep_raw off
    records_total: int
    positions_total: int
    decoded_at: UtcDatetime  # use as provenance.sources[].retrieved_at


def read_meta(data_dir: Path, key: SlotKey) -> SlotMeta | None:
    try:
        meta = SlotMeta.model_validate_json(meta_path(data_dir, key).read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError):  # ValidationError is a ValueError; kept for clarity
        return None
    return meta if meta.format_version == FORMAT_VERSION else None


def is_slot_done(data_dir: Path, key: SlotKey, airfields: Collection[str], radius_km: float) -> bool:
    meta = read_meta(data_dir, key)
    if meta is None or meta.radius_km != radius_km or not set(airfields) <= set(meta.airfields):
        return False
    return all(airfield_path(data_dir, key, a).exists() for a, rows in meta.airfields.items() if rows > 0)


def _atomic_write(final: Path, write) -> None:
    tmp = final.with_name("." + final.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)  # no-op after a successful replace


def write_slot(data_dir: Path, key: SlotKey, frames: Mapping[str, pl.DataFrame], meta: SlotMeta) -> list[Path]:
    d = slot_dir(data_dir, key)
    d.mkdir(parents=True, exist_ok=True)
    existing = read_meta(data_dir, key)
    if existing is not None and existing.radius_km == meta.radius_km:
        meta = meta.model_copy(update={"airfields": {**existing.airfields, **meta.airfields}})
    else:
        for old in d.glob("airfield=*.parquet"):
            old.unlink(missing_ok=True)
    paths: list[Path] = []
    for icao, df in frames.items():
        final = airfield_path(data_dir, key, icao)
        if df.height == 0:
            final.unlink(missing_ok=True)
            continue
        _atomic_write(final, lambda f, df=df: conform(df).write_parquet(f, compression="zstd"))
        paths.append(final)
    _atomic_write(meta_path(data_dir, key), lambda f: f.write(meta.model_dump_json().encode("utf-8")))
    return paths


def scan_history(data_dir: Path, airfield: str, start: datetime, end: datetime) -> pl.LazyFrame:
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    files = [p for k in slots_overlapping(start, end) if (p := airfield_path(data_dir, k, airfield)).is_file()]
    if not files:
        return empty_states().lazy()
    return (
        pl.scan_parquet(files, schema=STATE_SCHEMA)
        .filter((pl.col("t") >= start) & (pl.col("t") < end))
        .sort("icao24", "t")
    )


def missing_slots(data_dir: Path, airfield: str, start: datetime, end: datetime) -> list[SlotKey]:
    out = []
    for k in slots_overlapping(start.astimezone(UTC), end.astimezone(UTC)):
        meta = read_meta(data_dir, k)
        if meta is None or airfield not in meta.airfields:
            out.append(k)
    return out


def data_intervals(data_dir: Path, airfield: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    spans: list[tuple[datetime, datetime]] = []
    for k in slots_overlapping(start, end):
        meta = read_meta(data_dir, k)
        if meta is not None and airfield in meta.airfields:
            spans.append((meta.covered_start, meta.covered_end))
    spans.sort()
    merged: list[tuple[datetime, datetime]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return [(max(s, start), min(e, end)) for s, e in merged if min(e, end) > max(s, start)]
