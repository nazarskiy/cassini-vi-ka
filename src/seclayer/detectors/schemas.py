"""Output schemas of the track-feature module (T04). T05 depends on these names and dtypes."""

from __future__ import annotations

import polars as pl

CLASSIFICATIONS: tuple[str, ...] = (
    "arrival",
    "departure",
    "go_around",
    "holding",
    "diversion_out",
    "overflight",
    "other",
)

_DT = pl.Datetime("ms", "UTC")

SEGMENT_SCHEMA: dict[str, pl.DataType] = {
    # deterministic within one call only (the first row moves with the window start);
    # do not dedupe across overlapping windows with it.
    "segment_id": pl.String(),  # f"{airfield}:{icao24}:{first_row_unix_s}"
    "airfield": pl.String(),
    "icao24": pl.String(),
    "callsign": pl.String(),  # last non-null among airborne rows, nullable
    "registration": pl.String(),
    "type_code": pl.String(),
    "t_first": _DT,  # first / last row of the segment (any row)
    "t_last": _DT,
    "n_points": pl.Int32(),
    "n_airborne": pl.Int32(),
    "t_liftoff": _DT,  # nullable: first anchor row (airborne, AGL known), set when departed
    "t_touchdown": _DT,  # nullable: last airborne row with known altitude, set when landed
    "d_first_km": pl.Float64(),  # first / last airborne row with known AGL (nullable)
    "d_last_km": pl.Float64(),
    "agl_first_ft": pl.Float64(),
    "agl_last_ft": pl.Float64(),
    "min_dist_km": pl.Float64(),  # closest approach over airborne rows
    "t_min_dist": _DT,
    "min_agl_ft": pl.Float64(),
    "cum_turn_deg": pl.Float64(),  # sum of |dheading| over airborne rows
    "median_step_s": pl.Float64(),
    "landed": pl.Boolean(),
    "departed": pl.Boolean(),
    "held": pl.Boolean(),
    "go_around": pl.Boolean(),
    "diverted": pl.Boolean(),
    "n_holds": pl.Int32(),
    "n_go_arounds": pl.Int32(),
    "movement_evidence": pl.String(),  # "ground" | "track_near" | "track_far"
    "after_ground": pl.Boolean(),
    "censored_start": pl.Boolean(),
    "censored_end": pl.Boolean(),
    "classification": pl.String(),
}

# Columns filled by features.assemble_segments, not by movements.summarise_segments.
MANOEUVRE_DERIVED: tuple[str, ...] = (
    "held",
    "go_around",
    "diverted",
    "n_holds",
    "n_go_arounds",
    "classification",
)

MANOEUVRE_SCHEMA: dict[str, pl.DataType] = {
    "manoeuvre_id": pl.String(),  # f"{segment_id}#{kind}{n}", same stability caveat as segment_id
    "segment_id": pl.String(),
    "airfield": pl.String(),
    "icao24": pl.String(),
    "callsign": pl.String(),
    "kind": pl.String(),  # "hold" | "go_around" | "diversion"
    "subkind": pl.String(),  # diversion only: "approach_abort" | "after_hold"
    "t_start": _DT,
    "t_end": _DT,
    "t_key": _DT,  # time used for hour attribution
    "lat": pl.Float64(),  # position at t_key
    "lon": pl.Float64(),
    "dist_km": pl.Float64(),
    "agl_ft": pl.Float64(),
    "turn_deg": pl.Float64(),  # hold only
    "climb_ft": pl.Float64(),  # go-around only
    "censored_start": pl.Boolean(),  # hold only
}

HOURLY_SCHEMA: dict[str, pl.DataType] = {
    "airfield": pl.String(),
    "hour": _DT,  # hour start, UTC
    "arrivals": pl.Int32(),
    "departures": pl.Int32(),
    "movements": pl.Int32(),
    "holds": pl.Int32(),  # hold rows overlapping the hour (stock)
    "holds_started": pl.Int32(),  # hold rows with t_key in the hour (flow)
    "aircraft_holding": pl.Int32(),  # distinct icao24 among the holds counted in `holds`
    "go_arounds": pl.Int32(),
    "diversions": pl.Int32(),
    "unique_aircraft": pl.Int32(),
    "n_samples": pl.Int32(),
    "n_samples_low": pl.Int32(),
    "active_bins_10m": pl.Int32(),
    "n_samples_ground": pl.Int32(),
    "n_samples_enroute": pl.Int32(),
    "covered_frac": pl.Float64(),
    "complete": pl.Boolean(),
}


def conform_to(df: pl.DataFrame, schema: dict[str, pl.DataType]) -> pl.DataFrame:
    """Select the schema columns in order, adding missing ones as null, and cast to the schema dtypes."""
    exprs = [
        (pl.col(n).cast(t) if n in df.columns else pl.lit(None, dtype=t).alias(n)) for n, t in schema.items()
    ]
    return df.select(exprs)


def empty_segments() -> pl.DataFrame:
    return pl.DataFrame(schema=SEGMENT_SCHEMA)


def empty_manoeuvres() -> pl.DataFrame:
    return pl.DataFrame(schema=MANOEUVRE_SCHEMA)


def empty_hourly() -> pl.DataFrame:
    return pl.DataFrame(schema=HOURLY_SCHEMA)
