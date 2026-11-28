"""Normalize Digitraffic AIS payloads (GeoJSON locations, vessel metadata) to Parquet-ready frames."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import polars as pl

POSITION_SCHEMA: dict[str, pl.DataType] = {
    "mmsi": pl.String(),  # 9 characters, never null
    "t": pl.Datetime("us", "UTC"),  # from timestampExternal (epoch ms), never null
    "lat": pl.Float64(),
    "lon": pl.Float64(),
    "sog": pl.Float64(),  # knots, null if unavailable
    "cog": pl.Float64(),  # [0, 360), null if unavailable
    "heading": pl.Float64(),  # [0, 360), null if unavailable
    "nav_status": pl.Int8(),  # 0..14, null if 15 or out of range
    "source": pl.String(),
    "retrieved_at": pl.Datetime("us", "UTC"),
}
STATIC_SCHEMA: dict[str, pl.DataType] = {
    "mmsi": pl.String(),
    "imo": pl.String(),
    "name": pl.String(),
    "callsign": pl.String(),
    "ship_type": pl.Int16(),
    "destination": pl.String(),
    "draught_m": pl.Float64(),
    "updated_at": pl.Datetime("us", "UTC"),
}
SOURCE = "digitraffic"
FUTURE_TOLERANCE = timedelta(minutes=10)
_DIGITS = re.compile(r"[0-9]+")
_WS = re.compile(r"\s+")


@dataclass
class NormStats:
    rows_in: int
    rows_out: int
    dropped: int  # invalid rows skipped


def empty_positions() -> pl.DataFrame:
    return pl.DataFrame(schema=POSITION_SCHEMA)


def empty_static() -> pl.DataFrame:
    return pl.DataFrame(schema=STATIC_SCHEMA)


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def normalize_mmsi(v: object) -> str | None:
    """9-digit MMSI as a string, else None. No zero-padding is ever applied."""
    if _is_int(v):
        s = str(v) if v > 0 else ""  # type: ignore[operator]
    elif isinstance(v, str) and v.isascii() and _DIGITS.fullmatch(v):
        s = v
    else:
        return None
    return s if len(s) == 9 and int(s) > 0 else None


def clean_text(v: object) -> str | None:
    if not isinstance(v, str):
        return None
    s = _WS.sub(" ", v.replace("@", " ")).strip()
    return s or None


def _angle(v: object, bad: float) -> float | None:
    if not _is_num(v) or v == bad or not (0 <= v < 360):  # type: ignore[operator]
        return None
    return float(v)  # type: ignore[arg-type]


def _heading(v: object) -> float | None:
    if not _is_num(v) or not (0 <= v <= 359):  # type: ignore[operator]
        return None
    return float(v)  # type: ignore[arg-type]


def _sog(v: object) -> float | None:
    if not _is_num(v) or v < 0 or v > 102.2:  # type: ignore[operator]
        return None
    return float(v)  # type: ignore[arg-type]


def normalize_locations(payload: dict, retrieved_at: datetime) -> tuple[pl.DataFrame, NormStats]:
    if retrieved_at.tzinfo is None:
        raise ValueError("retrieved_at must be timezone-aware")
    retrieved_at = retrieved_at.astimezone(UTC)
    limit_us = int((retrieved_at + FUTURE_TOLERANCE).timestamp() * 1000) * 1000
    features = payload.get("features") or []
    seen: set[tuple[str, int]] = set()
    rows: list[dict] = []
    for f in features:
        row = _location_row(f, limit_us)
        if row is None:
            continue
        key = (row["mmsi"], row["t"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(row)
    stats = NormStats(len(features), len(rows), len(features) - len(rows))
    if not rows:
        return empty_positions(), stats
    df = pl.DataFrame(
        {k: [r[k] for r in rows] for k in ("mmsi", "t", "lat", "lon", "sog", "cog", "heading", "nav_status")},
        schema={
            "mmsi": pl.String(),
            "t": pl.Int64(),
            "lat": pl.Float64(),
            "lon": pl.Float64(),
            "sog": pl.Float64(),
            "cog": pl.Float64(),
            "heading": pl.Float64(),
            "nav_status": pl.Int8(),
        },
        strict=False,
    )
    df = df.with_columns(
        pl.col("t").cast(pl.Datetime("us", "UTC")),
        pl.lit(SOURCE).alias("source"),
        pl.lit(retrieved_at).cast(pl.Datetime("us", "UTC")).alias("retrieved_at"),
    ).select(list(POSITION_SCHEMA))
    return df.sort("mmsi", "t"), stats


def _location_row(f: object, limit_us: int) -> dict | None:
    if not isinstance(f, dict):
        return None
    props = f.get("properties")
    if not isinstance(props, dict):
        return None
    raw = props.get("mmsi", f.get("mmsi"))
    mmsi = normalize_mmsi(raw)
    if mmsi is None:
        return None
    geom = f.get("geometry")
    if not isinstance(geom, dict) or geom.get("type") != "Point":
        return None
    coords = geom.get("coordinates")
    if not isinstance(coords, list | tuple) or len(coords) < 2 or not (_is_num(coords[0]) and _is_num(coords[1])):
        return None
    lon, lat = float(coords[0]), float(coords[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    ts = props.get("timestampExternal")
    if not _is_int(ts) or ts < 0 or ts > 10**14:
        return None
    t_us = ts * 1000
    if t_us > limit_us:
        return None
    nav = props.get("navStat")
    return {
        "mmsi": mmsi,
        "t": t_us,
        "lat": lat,
        "lon": lon,
        "sog": _sog(props.get("sog")),
        "cog": _angle(props.get("cog"), 360.0),
        "heading": _heading(props.get("heading")),
        "nav_status": nav if _is_int(nav) and 0 <= nav <= 14 else None,
    }


def _imo(v: object) -> str | None:
    if _is_int(v):
        n = v
    elif isinstance(v, str) and v.isascii() and v.isdigit():
        n = int(v)
    else:
        return None
    return str(n) if 1_000_000 <= n <= 9_999_999 else None  # type: ignore[operator]


def normalize_vessels(payload: list[dict]) -> tuple[pl.DataFrame, NormStats]:
    best: dict[str, dict] = {}
    for v in payload:
        if not isinstance(v, dict):
            continue
        mmsi = normalize_mmsi(v.get("mmsi"))
        ts = v.get("timestamp")
        if mmsi is None or not _is_int(ts) or ts < 0 or ts > 10**14:
            continue
        st = v.get("shipType")
        dr = v.get("draught")
        row = {
            "mmsi": mmsi,
            "imo": _imo(v.get("imo")),
            "name": clean_text(v.get("name")),
            "callsign": clean_text(v.get("callSign")),
            "ship_type": st if _is_int(st) and 1 <= st <= 99 else None,
            "destination": clean_text(v.get("destination")),
            "draught_m": dr / 10 if _is_num(dr) and dr > 0 else None,
            "updated_at": ts * 1000,
        }
        old = best.get(mmsi)
        if old is None or row["updated_at"] > old["updated_at"]:
            best[mmsi] = row
    stats = NormStats(len(payload), len(best), len(payload) - len(best))
    if not best:
        return empty_static(), stats
    rows = list(best.values())
    df = pl.DataFrame(
        {k: [r[k] for r in rows] for k in STATIC_SCHEMA},
        schema={**STATIC_SCHEMA, "updated_at": pl.Int64()},
        strict=False,
    ).with_columns(pl.col("updated_at").cast(pl.Datetime("us", "UTC")))
    return df.sort("mmsi"), stats
