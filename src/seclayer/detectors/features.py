"""Public entry points: per-airfield segments, manoeuvres and hourly features (T04a)."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import NamedTuple

import polars as pl

from seclayer.airfields import MONITORED, Airfield
from seclayer.detectors.config import DEFAULT_CONFIG, TrackConfig
from seclayer.detectors.manoeuvres import detect_manoeuvres
from seclayer.detectors.movements import summarise_segments
from seclayer.detectors.schemas import (
    HOURLY_SCHEMA,
    SEGMENT_SCHEMA,
    conform_to,
    empty_hourly,
    empty_manoeuvres,
    empty_segments,
)
from seclayer.detectors.tracks import (
    DataInterval,
    add_kinematics,
    as_utc,
    normalise_intervals,
    normalise_states,
    select_context,
    split_segments,
)

_HOUR_MS = 3_600_000
_BIN_MS = 600_000


class FeatureResult(NamedTuple):
    segments: pl.DataFrame
    manoeuvres: pl.DataFrame
    hourly: pl.DataFrame
    diagnostics: dict[str, dict[str, int]]
    points: pl.DataFrame | None


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def assemble_segments(segments: pl.DataFrame, manoeuvres: pl.DataFrame, cfg: TrackConfig) -> pl.DataFrame:
    """Fills held, go_around, diverted, n_holds, n_go_arounds, classification."""
    if segments.is_empty():
        return empty_segments()
    counts = (
        manoeuvres.group_by("segment_id")
        .agg(
            (pl.col("kind") == "hold").sum().cast(pl.Int32).alias("n_holds"),
            (pl.col("kind") == "go_around").sum().cast(pl.Int32).alias("n_go_arounds"),
            (pl.col("kind") == "diversion").any().alias("diverted"),
        )
        if not manoeuvres.is_empty()
        else pl.DataFrame(
            schema={
                "segment_id": pl.String,
                "n_holds": pl.Int32,
                "n_go_arounds": pl.Int32,
                "diverted": pl.Boolean,
            }
        )
    )
    s = (
        segments.join(counts, on="segment_id", how="left")
        .with_columns(
            pl.col("n_holds").fill_null(0),
            pl.col("n_go_arounds").fill_null(0),
            pl.col("diverted").fill_null(False),
        )
        .with_columns(
            (pl.col("n_holds") > 0).alias("held"),
            (pl.col("n_go_arounds") > 0).alias("go_around"),
        )
    )
    too_short = pl.col("n_airborne") < cfg.min_points
    label = (
        pl.when(pl.col("diverted"))
        .then(pl.lit("diversion_out"))
        .when(pl.col("landed"))
        .then(pl.lit("arrival"))
        .when(pl.col("departed"))
        .then(pl.lit("departure"))
        .when(pl.col("go_around"))
        .then(pl.lit("go_around"))
        .when(pl.col("held"))
        .then(pl.lit("holding"))
        .when(~too_short & (pl.col("min_dist_km") <= cfg.overflight_km))
        .then(pl.lit("overflight"))
        .otherwise(pl.lit("other"))
    )
    return conform_to(s.with_columns(label.alias("classification")), SEGMENT_SCHEMA)


def _count_by_hour(df: pl.DataFrame, time_col: str, name: str) -> pl.DataFrame:
    return (
        df.select((pl.col(time_col).dt.epoch("ms") // _HOUR_MS * _HOUR_MS).alias("hour_ms"))
        .group_by("hour_ms")
        .agg(pl.len().cast(pl.Int32).alias(name))
    )


def _covered_fraction(hours_ms: list[int], intervals: Sequence[DataInterval]) -> list[float]:
    """Fraction of each hour inside the merged intervals (prefix sums plus bisect)."""
    starts = [_ms(s) for s, _ in intervals]
    ends = [_ms(e) for _, e in intervals]
    prefix = [0]
    for s, e in zip(starts, ends, strict=True):
        prefix.append(prefix[-1] + (e - s))

    def covered_until(t: int) -> int:
        i = bisect_right(starts, t)  # intervals that started at or before t
        if i == 0:
            return 0
        full = prefix[i - 1]
        return full + max(0, min(t, ends[i - 1]) - starts[i - 1])

    return [(covered_until(h + _HOUR_MS) - covered_until(h)) / _HOUR_MS for h in hours_ms]


def hourly_features(
    points: pl.DataFrame,
    segments: pl.DataFrame,
    manoeuvres: pl.DataFrame,
    airfield: Airfield,
    cfg: TrackConfig,
    start: datetime,
    end: datetime,
    intervals: Sequence[DataInterval],
    densify: bool,
    ground_rows: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """One row per (airfield, UTC hour) for hours h with floor(start) <= h < end."""
    first_hour = _ms(start) // _HOUR_MS * _HOUR_MS
    hours = list(range(first_hour, _ms(end), _HOUR_MS))
    if not hours:
        return empty_hourly()

    air = points.filter(~pl.col("on_ground"))
    hour_key = (pl.col("t_ms") // _HOUR_MS * _HOUR_MS).alias("hour_ms")
    cov = (
        air.group_by(hour_key)
        .agg(
            pl.col("icao24").n_unique().cast(pl.Int32).alias("unique_aircraft"),
            pl.len().cast(pl.Int32).alias("n_samples"),
            ((pl.col("agl_ft") <= cfg.cov_low_agl_ft) & (pl.col("dist_km") <= cfg.cov_low_km))
            .sum()
            .cast(pl.Int32)
            .alias("n_samples_low"),
            (pl.col("agl_ft") >= cfg.cov_enroute_agl_ft).sum().cast(pl.Int32).alias("n_samples_enroute"),
            ((pl.col("t_ms") % _HOUR_MS) // _BIN_MS).n_unique().cast(pl.Int32).alias("active_bins_10m"),
        )
    )
    gsrc = ground_rows if ground_rows is not None else points
    ground = (
        gsrc.filter(pl.col("on_ground") & (pl.col("dist_km") <= cfg.r_near_km))
        .group_by(hour_key)
        .agg(pl.len().cast(pl.Int32).alias("n_samples_ground"))
    )
    arrivals = _count_by_hour(segments.filter(pl.col("landed")), "t_touchdown", "arrivals")
    departures = _count_by_hour(segments.filter(pl.col("departed")), "t_liftoff", "departures")
    go_arounds = _count_by_hour(manoeuvres.filter(pl.col("kind") == "go_around"), "t_key", "go_arounds")
    diversions = _count_by_hour(manoeuvres.filter(pl.col("kind") == "diversion"), "t_key", "diversions")
    hold_rows = manoeuvres.filter(pl.col("kind") == "hold")
    holds_started = _count_by_hour(hold_rows, "t_key", "holds_started")
    stock = (
        hold_rows.select(
            "icao24",
            pl.int_ranges(
                pl.col("t_start").dt.epoch("ms") // _HOUR_MS * _HOUR_MS,
                pl.col("t_end").dt.epoch("ms") // _HOUR_MS * _HOUR_MS + _HOUR_MS,
                _HOUR_MS,
            ).alias("hour_ms"),
        )
        .explode("hour_ms")
        .group_by("hour_ms")
        .agg(
            pl.len().cast(pl.Int32).alias("holds"),
            pl.col("icao24").n_unique().cast(pl.Int32).alias("aircraft_holding"),
        )
    )

    grid = pl.DataFrame({"hour_ms": pl.Series(hours, dtype=pl.Int64)})
    for part in (cov, ground, arrivals, departures, go_arounds, diversions, holds_started, stock):
        grid = grid.join(part.with_columns(pl.col("hour_ms").cast(pl.Int64)), on="hour_ms", how="left")
    if not densify:
        any_data = pl.concat(
            [
                points.select(hour_key).unique(),
                gsrc.select(hour_key).unique(),
                *(p.select("hour_ms") for p in (arrivals, departures, go_arounds, diversions, stock)),
            ]
        ).unique()
        grid = grid.join(any_data.with_columns(pl.col("hour_ms").cast(pl.Int64)), on="hour_ms", how="semi")

    count_cols = [c for c, t in HOURLY_SCHEMA.items() if t == pl.Int32 and c not in ("movements",)]
    grid = grid.with_columns([pl.col(c).fill_null(0) for c in count_cols if c in grid.columns])
    hour_list = grid["hour_ms"].to_list()
    frac = _covered_fraction(hour_list, intervals)
    out = grid.with_columns(
        pl.lit(airfield.icao).alias("airfield"),
        (pl.col("arrivals") + pl.col("departures")).alias("movements"),
        pl.col("hour_ms").cast(pl.Datetime("ms", "UTC")).alias("hour"),
        pl.Series("covered_frac", frac, dtype=pl.Float64),
    ).with_columns((pl.col("covered_frac") >= cfg.min_covered_frac - 1e-9).alias("complete"))
    return conform_to(out, HOURLY_SCHEMA).sort(["airfield", "hour"])


def _resolve_window(
    points: pl.DataFrame, start: datetime | None, end: datetime | None
) -> tuple[datetime | None, datetime | None, datetime | None]:
    """(start, end, grid_end). Defaults come from the data extent; the grid end is floor(max t) + 1h
    when the caller gave no end, so a row exactly on the hour yields that hour."""
    if end is None and not points.is_empty():
        max_ms = int(points["t"].max().timestamp() * 1000)
        end_data = _from_ms(max_ms)
        grid_end = _from_ms(max_ms // _HOUR_MS * _HOUR_MS + _HOUR_MS)
    else:
        end_data = end
        grid_end = end
    if start is None and not points.is_empty():
        start = points["t"].min()
    return start, end_data, grid_end


def _run_airfield(
    points: pl.DataFrame,
    airfield: Airfield,
    cfg: TrackConfig,
    start: datetime | None,
    end: datetime | None,
    grid_end: datetime | None,
    data_intervals: Sequence[DataInterval] | None,
    other_airfields: Sequence[Airfield],
    densify: bool,
    keep_points: bool,
    n_input_rows: int,
) -> FeatureResult:
    have_window = start is not None and end is not None and grid_end is not None
    intervals = normalise_intervals(data_intervals, start, end) if have_window else []

    ctx, n_jump = select_context(points, airfield, cfg)
    ctx = split_segments(ctx, airfield, cfg) if not ctx.is_empty() else ctx.head(0)
    if not ctx.is_empty():
        ctx = add_kinematics(ctx, cfg)
    n_total = ctx["segment_id"].n_unique() if not ctx.is_empty() else 0

    segs = summarise_segments(ctx, airfield, cfg, intervals) if not ctx.is_empty() else empty_segments()
    kept_ids = segs["segment_id"] if not segs.is_empty() else pl.Series("segment_id", [], dtype=pl.String)
    kept_points = ctx.filter(pl.col("segment_id").is_in(kept_ids.implode())) if not ctx.is_empty() else ctx
    ground_rows = ctx.filter(pl.col("on_ground")) if not ctx.is_empty() else None

    manoeuvres = (
        detect_manoeuvres(kept_points, segs, airfield, cfg, other_airfields)
        if not segs.is_empty()
        else empty_manoeuvres()
    )
    segs = assemble_segments(segs, manoeuvres, cfg)
    if have_window:
        assert start is not None and end is not None and grid_end is not None
        hourly = hourly_features(
            kept_points, segs, manoeuvres, airfield, cfg, start, grid_end, intervals, densify, ground_rows
        )
    else:
        hourly = empty_hourly()

    diagnostics = {
        "n_input_rows": n_input_rows,
        "n_context_rows": ctx.height,
        "n_jump_dropped": n_jump,
        "n_segments": segs.height,
        "n_ground_only_dropped": n_total - segs.height,
        "n_too_short": int((segs["n_airborne"] < cfg.min_points).sum()) if not segs.is_empty() else 0,
    }
    pts: pl.DataFrame | None = None
    if keep_points:
        pts = kept_points.with_columns(pl.lit(airfield.icao).alias("airfield"))
    return FeatureResult(segs, manoeuvres, hourly, {airfield.icao: diagnostics}, pts)


def compute_airfield_features(
    states: pl.DataFrame | pl.LazyFrame,
    airfield: Airfield,
    *,
    config: TrackConfig = DEFAULT_CONFIG,
    start: datetime | None = None,
    end: datetime | None = None,
    data_intervals: Sequence[DataInterval] | None = None,
    other_airfields: Sequence[Airfield] = (),
    densify: bool = True,
    keep_points: bool = False,
) -> FeatureResult:
    start, end = as_utc(start, "start"), as_utc(end, "end")
    points = normalise_states(states, start, end)
    r_start, r_end, grid_end = _resolve_window(points, start, end)
    return _run_airfield(
        points,
        airfield,
        config,
        r_start,
        r_end,
        grid_end,
        data_intervals,
        other_airfields,
        densify,
        keep_points,
        points.height,
    )


def compute_features(
    states: pl.DataFrame | pl.LazyFrame,
    airfields: Mapping[str, Airfield] | Iterable[Airfield] | None = None,
    *,
    config: TrackConfig = DEFAULT_CONFIG,
    start: datetime | None = None,
    end: datetime | None = None,
    data_intervals: Sequence[DataInterval] | None = None,
    densify: bool = True,
    keep_points: bool = False,
) -> FeatureResult:
    """Runs the per-airfield computation for every airfield (default MONITORED) and concatenates the results.
    For each field the other fields of the same call are passed as `other_airfields`.

    `data_intervals`: UTC ranges for which input data exists (default [(start, end)]); T04 never reads files.
    """
    if airfields is None:
        fields = list(MONITORED.values())
    elif isinstance(airfields, Mapping):
        fields = list(airfields.values())
    else:
        fields = list(airfields)
    start, end = as_utc(start, "start"), as_utc(end, "end")
    points = normalise_states(states, start, end)
    r_start, r_end, grid_end = _resolve_window(points, start, end)
    results = [
        _run_airfield(
            points,
            af,
            config,
            r_start,
            r_end,
            grid_end,
            data_intervals,
            [o for o in fields if o.icao != af.icao],
            densify,
            keep_points,
            points.height,
        )
        for af in fields
    ]
    diagnostics: dict[str, dict[str, int]] = {}
    for r in results:
        diagnostics.update(r.diagnostics)

    def cat(frames: list[pl.DataFrame], empty: pl.DataFrame) -> pl.DataFrame:
        frames = [f for f in frames if not f.is_empty()]
        return pl.concat(frames) if frames else empty

    hourly = cat([r.hourly for r in results], empty_hourly())
    if not hourly.is_empty():
        hourly = hourly.sort(["airfield", "hour"])
    pts = cat([r.points for r in results if r.points is not None], pl.DataFrame()) if keep_points else None
    return FeatureResult(
        cat([r.segments for r in results], empty_segments()),
        cat([r.manoeuvres for r in results], empty_manoeuvres()),
        hourly,
        diagnostics,
        pts,
    )
