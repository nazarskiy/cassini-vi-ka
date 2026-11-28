"""Per-segment summaries and arrival / departure rules (T04a)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import polars as pl

from seclayer.airfields import Airfield
from seclayer.detectors.config import TrackConfig
from seclayer.detectors.schemas import MANOEUVRE_DERIVED, SEGMENT_SCHEMA, conform_to

DataInterval = tuple[datetime, datetime]


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def censor_exprs(intervals: Sequence[DataInterval], censor_s: float) -> tuple[pl.Expr, pl.Expr]:
    """(censored_start, censored_end) expressions on columns t_first / t_last."""
    c = int(censor_s * 1000)
    first = pl.col("t_first").dt.epoch("ms")
    last = pl.col("t_last").dt.epoch("ms")
    starts = [(first >= _ms(s)) & (first < _ms(s) + c) for s, _ in intervals]
    ends = [(last >= _ms(e) - c) & (last <= _ms(e)) for _, e in intervals]
    if not intervals:
        return pl.lit(False), pl.lit(False)
    return pl.any_horizontal(starts), pl.any_horizontal(ends)


def summarise_segments(
    points: pl.DataFrame, airfield: Airfield, cfg: TrackConfig, intervals: Sequence[DataInterval]
) -> pl.DataFrame:
    """One row per segment that has at least one airborne row. SEGMENT_SCHEMA minus the manoeuvre-derived
    columns (filled by features.assemble_segments). Ground-only segments are dropped."""
    schema = {k: v for k, v in SEGMENT_SCHEMA.items() if k not in MANOEUVRE_DERIVED}
    if points.is_empty():
        return pl.DataFrame(schema=schema)

    air = ~pl.col("on_ground")
    anchor = air & pl.col("agl_ft").is_not_null()
    lookback = int(cfg.approach_lookback_s * 1000)

    anchors = points.group_by("segment_id").agg(
        pl.col("t_ms").filter(anchor).min().alias("_tfa"),
        pl.col("t_ms").filter(anchor).max().alias("_tla"),
        pl.col("t_ms").filter(air).max().alias("_tlast_air"),
    )
    p = points.join(anchors, on="segment_id", how="left")

    def nn(col: str) -> pl.Expr:
        return pl.col(col).filter(air & pl.col(col).is_not_null()).last()

    raw = p.group_by("segment_id", maintain_order=True).agg(
        pl.col("icao24").first(),
        nn("callsign"),
        nn("registration"),
        nn("type_code"),
        pl.col("t").min().alias("t_first"),
        pl.col("t").max().alias("t_last"),
        pl.len().alias("n_points"),
        air.sum().alias("n_airborne"),
        pl.col("t").filter(anchor).first().alias("_t_first_anchor"),
        pl.col("t").filter(anchor).last().alias("_t_last_anchor"),
        pl.col("dist_km").filter(anchor).first().alias("d_first_km"),
        pl.col("dist_km").filter(anchor).last().alias("d_last_km"),
        pl.col("agl_ft").filter(anchor).first().alias("agl_first_ft"),
        pl.col("agl_ft").filter(anchor).last().alias("agl_last_ft"),
        pl.col("dist_km").filter(air).min().alias("min_dist_km"),
        pl.col("t").filter(air).sort_by(pl.col("dist_km").filter(air)).first().alias("t_min_dist"),
        pl.col("agl_ft").min().alias("min_agl_ft"),
        pl.col("dheading_deg").abs().filter(air).sum().alias("cum_turn_deg"),
        pl.col("step_s").median().alias("median_step_s"),
        pl.col("agl_ft").filter(anchor & (pl.col("t_ms") >= pl.col("_tla") - lookback)).max().alias("_pre_max"),
        pl.col("agl_ft").filter(anchor & (pl.col("t_ms") <= pl.col("_tfa") + lookback)).max().alias("_post_max"),
        (pl.col("on_ground") & (pl.col("dist_km") <= cfg.r_near_km) & (pl.col("t_ms") > pl.col("_tlast_air")))
        .any()
        .alias("_ground_after"),
        pl.col("after_ground").first(),
    )
    raw = raw.filter(pl.col("n_airborne") > 0)
    if raw.is_empty():
        return pl.DataFrame(schema=schema)

    enough = pl.col("n_airborne") >= cfg.min_points
    landed = (
        enough
        & ((pl.col("_pre_max") - pl.col("agl_last_ft")) >= cfg.min_descent_ft)
        & (pl.col("d_last_km") <= cfg.r_far_km)
        & (pl.col("agl_last_ft") <= cfg.far_agl_ft)
    ).fill_null(False)
    departed = (
        enough
        & ((pl.col("_post_max") - pl.col("agl_first_ft")) >= cfg.min_climb_ft)
        & (pl.col("d_first_km") <= cfg.r_far_km)
        & (pl.col("agl_first_ft") <= cfg.far_agl_ft)
    ).fill_null(False)
    near_last = (pl.col("d_last_km") <= cfg.r_near_km) & (pl.col("agl_last_ft") <= cfg.near_agl_ft)
    near_first = (pl.col("d_first_km") <= cfg.r_near_km) & (pl.col("agl_first_ft") <= cfg.near_agl_ft)
    evidence = (
        pl.when(pl.col("landed"))
        .then(
            pl.when(pl.col("_ground_after"))
            .then(pl.lit("ground"))
            .when(near_last)
            .then(pl.lit("track_near"))
            .otherwise(pl.lit("track_far"))
        )
        .when(pl.col("departed"))
        .then(
            pl.when(pl.col("after_ground") & (pl.col("d_first_km") <= cfg.r_near_km))
            .then(pl.lit("ground"))
            .when(near_first)
            .then(pl.lit("track_near"))
            .otherwise(pl.lit("track_far"))
        )
        .otherwise(None)
    )
    cs, ce = censor_exprs(intervals, cfg.censor_s)
    out = (
        raw.with_columns(
            pl.lit(airfield.icao).alias("airfield"),
            landed.alias("landed"),
            departed.alias("departed"),
        )
        .with_columns(
            pl.when(pl.col("landed")).then(pl.col("_t_last_anchor")).alias("t_touchdown"),
            pl.when(pl.col("departed")).then(pl.col("_t_first_anchor")).alias("t_liftoff"),
            evidence.alias("movement_evidence"),
            cs.alias("censored_start"),
            ce.alias("censored_end"),
        )
        .sort(["t_first", "segment_id"])
    )
    return conform_to(out, schema)
