"""Deterministic track GeoJSON from a state-vector DataFrame (T03 column names)."""

from __future__ import annotations

import math
from typing import Any

import polars as pl

from .canonical import iso_ms

MAX_POINTS_PER_TRACK: int = 500
MAX_TRACKS: int = 50
COORD_DIGITS: int = 5  # ~1 m

_REQUIRED = ("icao24", "t", "lat", "lon")
_SORT_COLS = ("icao24", "t", "lat", "lon", "alt_baro_ft", "gs_kt", "callsign", "registration")


class EmptyTrackError(ValueError):
    """No usable point after cleaning."""


def _num(v: Any, digits: int) -> float | None:
    if v is None:
        return None
    x = float(v)
    if not math.isfinite(x):
        return None
    x = round(x, digits)
    return 0.0 if x == 0 else x


def _alt(v: Any) -> int | None:
    if v is None:
        return None
    x = float(v)
    return int(x) if math.isfinite(x) else None


def _indices(n: int, m: int) -> list[int]:
    if n <= m:
        return list(range(n))
    return [(i * (n - 1) + (m - 1) // 2) // (m - 1) for i in range(m)]


def _first_non_null(values: list[Any]) -> Any:
    return next((v for v in values if v is not None), None)


def build_track_geojson(
    states: pl.DataFrame,
    *,
    max_points: int = MAX_POINTS_PER_TRACK,
    max_tracks: int = MAX_TRACKS,
) -> dict[str, Any]:
    if max_points < 2:
        raise ValueError("max_points must be >= 2")
    if max_tracks < 1:
        raise ValueError("max_tracks must be >= 1")
    missing = [c for c in _REQUIRED if c not in states.columns]
    if missing:
        raise ValueError(f"missing required columns: {missing}")
    t_dtype = states.schema["t"]
    if not isinstance(t_dtype, pl.Datetime) or t_dtype.time_zone is None:
        raise ValueError("column t must be a timezone-aware Datetime")

    # 1. select columns, add missing optionals as null, cast t to ms UTC
    optional = {
        "alt_baro_ft": pl.Float64,
        "gs_kt": pl.Float64,
        "callsign": pl.String,
        "registration": pl.String,
    }
    df = states.select(
        pl.col("icao24").cast(pl.String),
        pl.col("t").cast(pl.Datetime("ms", "UTC")),
        pl.col("lat").cast(pl.Float64),
        pl.col("lon").cast(pl.Float64),
        *[
            (pl.col(c) if c in states.columns else pl.lit(None, dtype=dt).alias(c))
            for c, dt in optional.items()
        ],
    )

    # 2. drop invalid rows
    df = df.filter(
        pl.col("icao24").is_not_null()
        & pl.col("t").is_not_null()
        & pl.col("lat").is_finite()
        & pl.col("lon").is_finite()
        & pl.col("lat").is_between(-90, 90)
        & pl.col("lon").is_between(-180, 180)
    )

    # 3. full-tuple sort (nulls last) makes the dedup choice independent of input order
    df = df.sort(list(_SORT_COLS), nulls_last=True).unique(
        subset=["icao24", "t"], keep="first", maintain_order=True
    )
    if df.is_empty():
        raise EmptyTrackError("no usable points after cleaning")

    groups = df.partition_by("icao24", maintain_order=True)
    tracks_in = len(groups)

    # select tracks: by (-n_points, icao24), keep max_tracks, then order by icao24
    groups.sort(key=lambda g: (-g.height, g["icao24"][0]))
    kept = sorted(groups[:max_tracks], key=lambda g: g["icao24"][0])
    downsampled = tracks_in > len(kept)

    features: list[dict[str, Any]] = []
    for g in kept:
        n = g.height
        idx = _indices(n, max_points)
        if n > max_points:
            downsampled = True
        lons = g["lon"].to_list()
        lats = g["lat"].to_list()
        ts = g["t"].to_list()
        alts = g["alt_baro_ft"].to_list()
        gss = g["gs_kt"].to_list()
        coords = [[_num(lons[i], COORD_DIGITS), _num(lats[i], COORD_DIGITS)] for i in idx]
        geometry: dict[str, Any] = (
            {"type": "Point", "coordinates": coords[0]}
            if len(coords) == 1
            else {"type": "LineString", "coordinates": coords}
        )
        features.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "icao24": g["icao24"][0],
                    "callsign": _first_non_null(g["callsign"].to_list()),
                    "registration": _first_non_null(g["registration"].to_list()),
                    "points_in": n,
                    "points_out": len(idx),
                    "times": [iso_ms(ts[i]) for i in idx],
                    "alt_baro_ft": [_alt(alts[i]) for i in idx],
                    "gs_kt": [_num(gss[i], 1) for i in idx],
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "features": features,
        "seclayer": {
            "version": 1,
            "downsampled": downsampled,
            "tracks_in": tracks_in,
            "tracks_out": len(kept),
        },
    }
