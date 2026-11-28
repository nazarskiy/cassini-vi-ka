"""Holds, go-arounds and diversions from annotated track points (T04b)."""

from __future__ import annotations

import math
from collections.abc import Sequence

import polars as pl

from seclayer.airfields import Airfield
from seclayer.detectors.config import TrackConfig
from seclayer.detectors.geometry import KM_PER_DEG
from seclayer.detectors.schemas import MANOEUVRE_SCHEMA, conform_to, empty_manoeuvres


def _win(seconds: float) -> str:
    return f"{int(round(seconds * 1000))}i"


def _finish(df: pl.DataFrame, kind: str) -> pl.DataFrame:
    """Add airfield, manoeuvre_id (n = 1.. in time order per segment) and kind; conform to the schema."""
    if df.is_empty():
        return empty_manoeuvres()
    df = df.sort(["segment_id", "t_key"]).with_columns(
        pl.col("segment_id").str.split(":").list.first().alias("airfield"),
        pl.lit(kind).alias("kind"),
        (pl.int_range(pl.len()).over("segment_id") + 1).alias("_n"),
    )
    df = df.with_columns(pl.format("{}#{}{}", pl.col("segment_id"), pl.col("kind"), pl.col("_n")).alias("manoeuvre_id"))
    return conform_to(df, MANOEUVRE_SCHEMA)


def detect_holds(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Racetrack holds: >= hold_min_turn_deg of signed turn within hold_window_s, inside the altitude, extent
    and radius limits. Runs of flagged rows closer than hold_merge_s are one hold."""
    p = points.filter(~pl.col("on_ground")).sort(["segment_id", "t_ms"])
    if p.is_empty():
        return empty_manoeuvres()
    w = _win(cfg.hold_window_s)
    seg = "segment_id"

    def roll(expr: pl.Expr, how: str) -> pl.Expr:
        return getattr(expr, f"rolling_{how}_by")("t_ms", w, closed="both").over(seg)

    seg_first = points.group_by(seg).agg(pl.col("t_ms").min().alias("_seg_first_ms"))
    p = p.join(seg_first, on=seg, how="left").with_columns(
        roll(pl.col("dheading_deg").fill_null(0.0), "sum").alias("_turn"),
        roll(pl.col("t_ms").is_not_null().cast(pl.Int32), "sum").alias("_npts"),
        roll(pl.col("agl_ft"), "min").alias("_agl_min"),
        roll(pl.col("agl_ft"), "max").alias("_agl_max"),
        roll(pl.col("x_km"), "max").alias("_xmax"),
        roll(pl.col("x_km"), "min").alias("_xmin"),
        roll(pl.col("y_km"), "max").alias("_ymax"),
        roll(pl.col("y_km"), "min").alias("_ymin"),
    )
    ext = ((pl.col("_xmax") - pl.col("_xmin")) ** 2 + (pl.col("_ymax") - pl.col("_ymin")) ** 2).sqrt()
    flagged = (
        (pl.col("_turn").abs() >= cfg.hold_min_turn_deg - 1e-6)  # tolerance: exact 360 sums carry float noise
        & (pl.col("_npts") >= cfg.hold_min_points)
        & (pl.col("_agl_min") >= cfg.hold_min_agl_ft)
        & (pl.col("_agl_max") <= cfg.hold_max_agl_ft)
        & (ext <= cfg.hold_max_extent_km)
        & (pl.col("dist_km") <= cfg.hold_max_r_km)
    ).fill_null(False)
    f = p.filter(flagged)
    if f.is_empty():
        return empty_manoeuvres()
    gap = pl.col("t_ms") - pl.col("t_ms").shift().over(seg)
    f = f.with_columns((gap.is_null() | (gap > int(cfg.hold_merge_s * 1000))).alias("_new"))
    f = f.with_columns(pl.col("_new").cast(pl.Int32).cum_sum().over(seg).alias("_run"))
    holds = f.group_by([seg, "_run"], maintain_order=True).agg(
        pl.col("icao24").first(),
        pl.col("callsign").drop_nulls().last(),
        pl.col("t").first().alias("t_start"),
        pl.col("t").last().alias("t_end"),
        pl.col("t").first().alias("t_key"),
        pl.col("_turn").abs().max().alias("turn_deg"),
        pl.col("agl_ft").median().alias("agl_ft"),
        pl.col("lat").first(),
        pl.col("lon").first(),
        pl.col("dist_km").first(),
        pl.col("t_ms").first().alias("_start_ms"),
        pl.col("_seg_first_ms").first(),
    )
    holds = holds.with_columns(
        ((pl.col("_start_ms") - pl.col("_seg_first_ms")) < int(cfg.hold_window_s * 1000)).alias("censored_start")
    )
    return _finish(holds, "hold")


def detect_go_arounds(points: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Dip candidates (low, close, lowest within +-ga_half_window_s, descent and inbound before, climb after,
    no ground contact), clustered within ga_merge_s; one go-around per cluster at its lowest row."""
    seg = "segment_id"
    p = points.sort([seg, "t_ms"])
    if p.is_empty():
        return empty_manoeuvres()
    half, look, climb = _win(cfg.ga_half_window_s), _win(cfg.ga_lookback_s), _win(cfg.ga_climb_window_s)

    def back(expr: pl.Expr, how: str, win: str) -> pl.Expr:
        return getattr(expr, f"rolling_{how}_by")("t_ms", win, closed="both").over(seg)

    p = p.with_columns(
        back(pl.col("agl_ft"), "min", half).alias("_bmin"),
        back(pl.col("agl_ft"), "max", look).alias("_bmax_agl"),
        back(pl.col("dist_km"), "max", look).alias("_bmax_dist"),
    )
    rev = p.select(seg, "t_ms", (-pl.col("t_ms")).alias("_negt"), "agl_ft", pl.col("on_ground").cast(pl.Int32).alias("_g"))
    rev = rev.sort([seg, "_negt"])

    def fwd(expr: pl.Expr, how: str, win: str) -> pl.Expr:
        return getattr(expr, f"rolling_{how}_by")("_negt", win, closed="both").over(seg)

    rev = rev.with_columns(
        fwd(pl.col("agl_ft"), "min", half).alias("_fmin"),
        fwd(pl.col("agl_ft"), "max", climb).alias("_fmax"),
        fwd(pl.col("_g"), "sum", climb).alias("_gcount"),
    ).select(seg, "t_ms", "_fmin", "_fmax", "_gcount")
    p = p.join(rev, on=[seg, "t_ms"], how="left")

    agl = pl.col("agl_ft")
    cand = (
        agl.is_not_null()
        & (agl <= cfg.ga_floor_agl_ft)
        & (pl.col("dist_km") <= cfg.ga_max_dist_km)
        & (agl <= pl.col("_bmin"))
        & (agl <= pl.col("_fmin"))
        & ((pl.col("_bmax_agl") - agl) >= cfg.ga_min_descent_ft)
        & ((pl.col("_bmax_dist") - pl.col("dist_km")) >= cfg.ga_min_inbound_km)
        & ((pl.col("_fmax") - agl) >= cfg.ga_min_climb_ft)
        & (pl.col("_gcount") == 0)
    ).fill_null(False)
    c = p.filter(~pl.col("on_ground") & cand)
    if c.is_empty():
        return empty_manoeuvres()
    gap = pl.col("t_ms") - pl.col("t_ms").shift().over(seg)
    c = c.with_columns((gap.is_null() | (gap > int(cfg.ga_merge_s * 1000))).alias("_new"))
    c = c.with_columns(pl.col("_new").cast(pl.Int32).cum_sum().over(seg).alias("_cluster"))
    best = c.sort([seg, "_cluster", "agl_ft"]).group_by([seg, "_cluster"], maintain_order=True).first()
    out = best.with_columns(
        pl.col("t").alias("t_start"),
        pl.col("t").alias("t_end"),
        pl.col("t").alias("t_key"),
        (pl.col("_fmax") - pl.col("agl_ft")).alias("climb_ft"),
    )
    return _finish(out, "go_around")


def _other_field_guard(last: pl.DataFrame, airfield: Airfield, cfg: TrackConfig, others: Sequence[Airfield]) -> pl.Series:
    """True where the last anchor row is close to, and low above, another monitored field."""
    hit = pl.Series("hit", [False] * last.height, dtype=pl.Boolean)
    if cfg.div_other_field_km == 0 or last.is_empty():
        return hit
    for other in others:
        k = math.cos(math.radians(other.lat)) * KM_PER_DEG
        dx = (pl.col("_last_lon") - other.lon) * k
        dy = (pl.col("_last_lat") - other.lat) * KM_PER_DEG
        agl_other = pl.col("_last_agl") + airfield.elev_ft + cfg.baro_offset_ft - other.elev_ft
        near = (((dx**2 + dy**2).sqrt() <= cfg.div_other_field_km) & (agl_other <= cfg.div_other_field_agl_ft)).fill_null(False)
        hit = hit | last.select(near.alias("hit"))["hit"]
    return hit


def detect_diversions(
    points: pl.DataFrame,
    segments: pl.DataFrame,
    holds: pl.DataFrame,
    airfield: Airfield,
    cfg: TrackConfig,
    other_airfields: Sequence[Airfield] = (),
) -> pl.DataFrame:
    """Segments that were not landed, did not touch the ground near the field and left the radius after an
    aborted approach (with a reversal) or after a hold."""
    seg = "segment_id"
    if segments.is_empty() or points.is_empty():
        return empty_manoeuvres()
    p = points.sort([seg, "t_ms"])
    win = _win(cfg.div_lookback_s)
    p = p.with_columns(
        pl.col("agl_ft").rolling_max_by("t_ms", win, closed="both").over(seg).alias("_bmax_agl"),
        pl.col("dist_km").rolling_max_by("t_ms", win, closed="both").over(seg).alias("_bmax_dist"),
    )
    air = ~pl.col("on_ground")
    anchor = air & pl.col("agl_ft").is_not_null()
    app_rows = p.filter(
        air
        & (pl.col("dist_km") <= cfg.div_approach_km)
        & (pl.col("agl_ft") <= cfg.div_max_agl_ft)
        & ((pl.col("_bmax_agl") - pl.col("agl_ft")) >= cfg.div_min_descent_ft)
        & ((pl.col("_bmax_dist") - pl.col("dist_km")) >= cfg.div_min_inbound_km)
    )
    approach = app_rows.group_by(seg).agg(
        pl.col("t").first().alias("_t_app"), pl.col("x_km").first().alias("_x_app"), pl.col("y_km").first().alias("_y_app")
    )
    info = p.group_by(seg).agg(
        (pl.col("on_ground") & (pl.col("dist_km") <= cfg.r_near_km)).any().alias("_ground_near"),
        pl.col("x_km").filter(air).last().alias("_x_last"),
        pl.col("y_km").filter(air).last().alias("_y_last"),
        pl.col("lat").filter(anchor).last().alias("_last_lat"),
        pl.col("lon").filter(anchor).last().alias("_last_lon"),
        pl.col("agl_ft").filter(anchor).last().alias("_last_agl"),
    )
    at_min = p.join(segments.select(seg, "t_min_dist"), left_on=[seg, "t"], right_on=[seg, "t_min_dist"]).select(
        seg,
        pl.col("x_km").alias("_x_min"),
        pl.col("y_km").alias("_y_min"),
        pl.col("lat").alias("_lat_m"),
        pl.col("lon").alias("_lon_m"),
        pl.col("dist_km").alias("_dist_m"),
        pl.col("agl_ft").alias("_agl_m"),
    )
    held = (
        holds.group_by(seg).agg(pl.col("t_start").min().alias("_hold_start"))
        if not holds.is_empty()
        else pl.DataFrame(schema={seg: pl.String, "_hold_start": pl.Datetime("ms", "UTC")})
    )
    d = (
        segments.join(info, on=seg, how="left")
        .join(approach, on=seg, how="left")
        .join(at_min, on=seg, how="left")
        .join(held, on=seg, how="left")
    )
    ix, iy = pl.col("_x_min") - pl.col("_x_app"), pl.col("_y_min") - pl.col("_y_app")
    ox, oy = pl.col("_x_last") - pl.col("_x_min"), pl.col("_y_last") - pl.col("_y_min")
    n_in, n_out = (ix**2 + iy**2).sqrt(), (ox**2 + oy**2).sqrt()
    cosang = ((ix * ox + iy * oy) / (n_in * n_out)).clip(-1.0, 1.0)
    reversal = pl.when((n_in >= 1.0) & (n_out >= 1.0)).then(cosang.arccos().degrees()).otherwise(None)
    d = d.with_columns(
        reversal.alias("_reversal"),
        pl.col("_hold_start").is_not_null().alias("_held"),
    )
    base = (
        ~pl.col("landed")
        & ~pl.col("_ground_near")
        & (pl.col("d_last_km") >= cfg.div_exit_km)
        & ((pl.col("d_last_km") - pl.col("min_dist_km")) >= cfg.div_min_gain_km)
    )
    abort = (
        pl.col("_t_app").is_not_null()
        & (pl.col("min_dist_km") <= cfg.div_approach_km)
        & (pl.col("_reversal") >= cfg.div_min_reversal_deg)
    )
    after = pl.col("_held") & (pl.col("min_dist_km") <= cfg.hold_max_r_km)
    d = d.with_columns((base & (abort.fill_null(False) | after.fill_null(False))).fill_null(False).alias("_div"))
    d = d.filter(pl.col("_div"))
    if d.is_empty():
        return empty_manoeuvres()
    guard = _other_field_guard(d, airfield, cfg, other_airfields)
    d = d.filter(~guard)
    if d.is_empty():
        return empty_manoeuvres()
    is_abort = abort.fill_null(False)
    out = d.with_columns(
        pl.when(is_abort).then(pl.lit("approach_abort")).otherwise(pl.lit("after_hold")).alias("subkind"),
        pl.when(is_abort)
        .then(pl.min_horizontal("_t_app", "t_min_dist"))
        .otherwise(pl.min_horizontal("_hold_start", "t_min_dist"))
        .alias("t_start"),
        pl.col("t_last").alias("t_end"),
        pl.col("t_min_dist").alias("t_key"),
        pl.col("_lat_m").alias("lat"),
        pl.col("_lon_m").alias("lon"),
        pl.col("_dist_m").alias("dist_km"),
        pl.col("_agl_m").alias("agl_ft"),
    )
    return _finish(out, "diversion")


def detect_manoeuvres(
    points: pl.DataFrame,
    segments: pl.DataFrame,
    airfield: Airfield,
    cfg: TrackConfig,
    other_airfields: Sequence[Airfield] = (),
) -> pl.DataFrame:
    """MANOEUVRE_SCHEMA frame with holds, go-arounds and diversions. `points` is the output of add_kinematics,
    `segments` the output of summarise_segments."""
    holds = detect_holds(points, cfg)
    gos = detect_go_arounds(points, cfg)
    divs = detect_diversions(points, segments, holds, airfield, cfg, other_airfields)
    frames = [f for f in (holds, gos, divs) if not f.is_empty()]
    if not frames:
        return empty_manoeuvres()
    return pl.concat(frames).sort(["segment_id", "t_key", "kind"])
