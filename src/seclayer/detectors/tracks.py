"""Input normalisation, context selection, segment splitting and kinematics (T04a)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime

import polars as pl

from seclayer.airfields import Airfield
from seclayer.detectors.config import TrackConfig
from seclayer.detectors.geometry import KM_PER_DEG, project_expr, wrap180_expr
from seclayer.ingest.schema import STATE_SCHEMA

DataInterval = tuple[datetime, datetime]

_REQUIRED = ("icao24", "t", "lat", "lon", "on_ground")
_OPTIONAL = ("alt_baro_ft", "callsign", "registration", "type_code")
_USED = (*_REQUIRED, *_OPTIONAL)
_KT_PER_KM_S = 1943.84
_EPS_KM = 1e-6  # tolerance so a row exactly on the radius is kept despite float round-trips


def as_utc(value: datetime | None, name: str) -> datetime | None:
    """Return the datetime in UTC; naive datetimes raise ValueError."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware (UTC)")
    return value.astimezone(UTC)


def normalise_states(
    states: pl.DataFrame | pl.LazyFrame, start: datetime | None, end: datetime | None
) -> pl.DataFrame:
    """Select the used columns (missing optional ones become null), drop rows with null icao24/t/lat/lon,
    keep t in [start, end) if given, unique on (icao24, t) keeping the first, sort by (icao24, t)."""
    start = as_utc(start, "start")
    end = as_utc(end, "end")
    lf = states.lazy() if isinstance(states, pl.DataFrame) else states
    names = lf.collect_schema().names()
    missing = [c for c in _REQUIRED if c not in names]
    if missing:
        raise ValueError(f"missing required columns: {missing}")
    lf = lf.select(
        [
            (pl.col(c).cast(STATE_SCHEMA[c]) if c in names else pl.lit(None, dtype=STATE_SCHEMA[c]).alias(c))
            for c in _USED
        ]
    )
    lf = lf.drop_nulls(["icao24", "t", "lat", "lon"]).with_columns(pl.col("on_ground").fill_null(False))
    if start is not None:
        lf = lf.filter(pl.col("t") >= start)
    if end is not None:
        lf = lf.filter(pl.col("t") < end)
    return lf.unique(subset=["icao24", "t"], keep="first", maintain_order=True).sort(["icao24", "t"]).collect()


def normalise_intervals(
    intervals: Sequence[DataInterval] | None, start: datetime, end: datetime
) -> list[DataInterval]:
    """Default [(start, end)]. Otherwise validate, clip to [start, end), sort, merge overlapping or touching ones."""
    if intervals is None:
        return [(start, end)] if start < end else []
    clipped: list[DataInterval] = []
    for s, e in intervals:
        s_utc, e_utc = as_utc(s, "interval start"), as_utc(e, "interval end")
        assert s_utc is not None and e_utc is not None
        if not s_utc < e_utc:
            raise ValueError(f"data interval start must be < end: {s_utc} / {e_utc}")
        s_utc, e_utc = max(s_utc, start), min(e_utc, end)
        if s_utc < e_utc:
            clipped.append((s_utc, e_utc))
    clipped.sort()
    merged: list[DataInterval] = []
    for s, e in clipped:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def select_context(points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig) -> tuple[pl.DataFrame, int]:
    """Adds x_km, y_km, dist_km, t_ms (Int64 epoch ms) and agl_ft; keeps dist_km <= r_context_km;
    removes jump outliers. Returns (frame, n_jump_dropped)."""
    lat0, lon0 = airfield.lat, airfield.lon
    dlat = cfg.r_context_km / KM_PER_DEG * 1.001
    dlon = cfg.r_context_km / (KM_PER_DEG * math.cos(math.radians(lat0))) * 1.001
    x, y, d = project_expr(lat0, lon0)
    f = (
        points.filter(((pl.col("lat") - lat0).abs() <= dlat) & ((pl.col("lon") - lon0).abs() <= dlon))
        .with_columns(x.alias("x_km"), y.alias("y_km"), d.alias("dist_km"))
        .filter(pl.col("dist_km") <= cfg.r_context_km + _EPS_KM)
        .with_columns(
            pl.col("t").dt.epoch("ms").alias("t_ms"),
            pl.when(~pl.col("on_ground") & pl.col("alt_baro_ft").is_not_null())
            .then(pl.col("alt_baro_ft").cast(pl.Float64) - airfield.elev_ft - cfg.baro_offset_ft)
            .alias("agl_ft"),
        )
        .sort(["icao24", "t_ms"])
    )
    prev_dt = (pl.col("t_ms") - pl.col("t_ms").shift().over("icao24")) / 1000.0
    next_dt = (pl.col("t_ms").shift(-1).over("icao24") - pl.col("t_ms")) / 1000.0
    prev_dist = (
        (pl.col("x_km") - pl.col("x_km").shift().over("icao24")) ** 2
        + (pl.col("y_km") - pl.col("y_km").shift().over("icao24")) ** 2
    ).sqrt()
    next_dist = (
        (pl.col("x_km").shift(-1).over("icao24") - pl.col("x_km")) ** 2
        + (pl.col("y_km").shift(-1).over("icao24") - pl.col("y_km")) ** 2
    ).sqrt()
    f = f.with_columns(
        ((prev_dist / prev_dt * _KT_PER_KM_S) > cfg.max_speed_kt).fill_null(False).alias("_fast_prev"),
        ((next_dist / next_dt * _KT_PER_KM_S) > cfg.max_speed_kt).fill_null(False).alias("_fast_next"),
    )
    kept = f.filter(~(pl.col("_fast_prev") & pl.col("_fast_next"))).drop("_fast_prev", "_fast_next")
    return kept, f.height - kept.height


def split_segments(points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig) -> pl.DataFrame:
    """Adds seg_no, segment_id, after_ground, step_s. Output sorted by (segment_id, t_ms)."""
    low = (
        (pl.col("dist_km") <= cfg.low_near_km) & (pl.col("on_ground") | (pl.col("agl_ft") <= cfg.low_near_agl_ft))
    ).fill_null(False)
    p = (
        points.sort(["icao24", "t_ms"])
        .with_columns(low.alias("_low"))
        .with_columns(
            ((pl.col("t_ms") - pl.col("t_ms").shift().over("icao24")) / 1000.0).alias("_gap_s"),
            pl.col("_low").shift().over("icao24").fill_null(False).alias("_low_prev"),
            (pl.col("on_ground").shift().over("icao24").fill_null(False) & ~pl.col("on_ground")).alias("_to_air"),
        )
    )
    threshold = (
        pl.when(pl.col("_low") & pl.col("_low_prev")).then(cfg.gap_split_low_s).otherwise(cfg.gap_split_s)
    )
    p = p.with_columns(
        (pl.col("_gap_s").is_null() | (pl.col("_gap_s") > threshold) | pl.col("_to_air")).alias("_new")
    )
    p = p.with_columns(pl.col("_new").cast(pl.Int32).cum_sum().over("icao24").alias("seg_no"))
    p = p.with_columns(
        pl.format(
            "{}:{}:{}",
            pl.lit(airfield.icao),
            pl.col("icao24"),
            pl.col("t_ms").first().over(["icao24", "seg_no"]) // 1000,
        ).alias("segment_id")
    )
    p = p.with_columns(
        (pl.col("_new") & pl.col("_to_air")).any().over("segment_id").alias("after_ground"),
        pl.when(pl.col("_new")).then(None).otherwise(pl.col("_gap_s")).alias("step_s"),
    )
    return p.drop("_low", "_gap_s", "_low_prev", "_to_air", "_new").sort(["segment_id", "t_ms"])


def add_kinematics(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Adds heading_deg and dheading_deg (signed, wrapped, degrees) per row; null where undefined."""
    p = points.sort(["segment_id", "t_ms"])
    dx = pl.col("x_km") - pl.col("x_km").shift().over("segment_id")
    dy = pl.col("y_km") - pl.col("y_km").shift().over("segment_id")
    step_m = (dx**2 + dy**2).sqrt() * 1000.0
    air_pair = ~pl.col("on_ground") & ~pl.col("on_ground").shift().over("segment_id").fill_null(True)
    ok = (
        air_pair
        & (pl.col("step_s") >= cfg.min_step_s)
        & (pl.col("step_s") <= cfg.max_step_s)
        & (step_m >= cfg.min_step_m)
    ).fill_null(False)
    p = p.with_columns(
        pl.when(ok).then(pl.arctan2(dx, dy).degrees() % 360.0).otherwise(None).alias("heading_deg")
    )
    d = wrap180_expr(pl.col("heading_deg") - pl.col("heading_deg").shift().over("segment_id"))
    p = p.with_columns(
        pl.when((d.abs() / pl.col("step_s")) > cfg.max_turn_rate_dps)
        .then(None)
        .otherwise(d)
        .alias("dheading_deg")
    )
    return p
