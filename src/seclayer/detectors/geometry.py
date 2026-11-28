"""Local equirectangular projection and Polars expression helpers (T04)."""

from __future__ import annotations

import math

import polars as pl

KM_PER_DEG: float = 111.195  # 2*pi*6371/360


def project_expr(lat0: float, lon0: float) -> tuple[pl.Expr, pl.Expr, pl.Expr]:
    """(x_km, y_km, dist_km) from columns lat/lon relative to (lat0, lon0).

    x = (lon - lon0) * cos(lat0) * KM_PER_DEG, y = (lat - lat0) * KM_PER_DEG, dist = hypot.
    Equirectangular: error about 0.3 % at 55 N and up to about 1.4 % (0.7 km at 50 km) at 60 N.
    """
    k = math.cos(math.radians(lat0)) * KM_PER_DEG
    x = (pl.col("lon") - lon0) * k
    y = (pl.col("lat") - lat0) * KM_PER_DEG
    return x, y, (x**2 + y**2).sqrt()


def wrap180_expr(deg: pl.Expr) -> pl.Expr:
    """Wrap degrees to [-180, 180)."""
    return ((deg + 540.0) % 360.0) - 180.0
