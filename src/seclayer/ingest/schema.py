"""Shared state-vector schema: the on-disk Parquet schema for T02 and T03.

State rows use Datetime("ms", "UTC"); T01's EVENT_SCHEMA uses "us" (deliberately different).
"""

from __future__ import annotations

import polars as pl

STATE_SCHEMA: dict[str, pl.DataType] = {
    "icao24": pl.String(),  # lowercase 6-hex, never null
    "t": pl.Datetime("ms", "UTC"),  # position time, never null
    "lat": pl.Float64(),
    "lon": pl.Float64(),
    "alt_baro_ft": pl.Int32(),  # null when on_ground or unknown
    "alt_geom_ft": pl.Int32(),  # null when on_ground or unknown
    "gs_kt": pl.Float32(),
    "track_deg": pl.Float32(),  # [0, 360)
    "baro_rate_fpm": pl.Int32(),
    "callsign": pl.String(),
    "registration": pl.String(),
    "type_code": pl.String(),  # ICAO type designator, e.g. "A21N"
    "squawk": pl.String(),  # 4 octal digits
    "on_ground": pl.Boolean(),  # never null
    "nic": pl.Int8(),  # 0..11 (0 = unknown)
    "nacp": pl.Int8(),  # 0..11
    "source": pl.String(),  # "adsb.fi" | "adsb.lol" | "airplanes.live" | (T02: its own value)
    "pos_type": pl.String(),  # raw API `type` lowercased; T02 may leave null
}

STATE_COLUMNS: list[str] = list(STATE_SCHEMA)
REQUIRED_COLUMNS: frozenset[str] = frozenset({"icao24", "t", "lat", "lon", "on_ground", "source"})


class SchemaError(ValueError):
    pass


def empty_states() -> pl.DataFrame:
    return pl.DataFrame(schema=STATE_SCHEMA)


def conform(df: pl.DataFrame) -> pl.DataFrame:
    """Cast to STATE_SCHEMA, add missing nullable columns as null, order columns.

    Raises SchemaError if a REQUIRED column is missing or contains nulls.
    """
    missing_required = REQUIRED_COLUMNS - set(df.columns)
    if missing_required:
        raise SchemaError(f"missing required columns: {sorted(missing_required)}")
    exprs = [
        (pl.col(name).cast(dtype) if name in df.columns else pl.lit(None, dtype=dtype).alias(name))
        for name, dtype in STATE_SCHEMA.items()
    ]
    out = df.select(exprs)
    for name in REQUIRED_COLUMNS:
        if out[name].null_count():
            raise SchemaError(f"required column {name!r} contains nulls")
    return out
