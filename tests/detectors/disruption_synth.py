"""Synthetic T05 hourly rows for deterministic detector tests."""

from datetime import UTC, datetime, timedelta

import polars as pl

from seclayer.detectors.schemas import HOURLY_SCHEMA


def hourly_row(airfield: str, hour: datetime, *, movements: int = 30, holding: int = 0, diversions: int = 0,
               go_arounds: int = 0, complete: bool = True, covered_frac: float = 1.0,
               n_samples_ground: int = 0, n_samples_enroute: int = 100) -> dict[str, object]:
    return {
        "airfield": airfield, "hour": hour, "arrivals": movements // 2, "departures": movements - movements // 2,
        "movements": movements, "holds": holding, "holds_started": holding, "aircraft_holding": holding,
        "go_arounds": go_arounds, "diversions": diversions, "unique_aircraft": 30, "n_samples": 500,
        "n_samples_low": 20, "active_bins_10m": 6, "n_samples_ground": n_samples_ground,
        "n_samples_enroute": n_samples_enroute, "covered_frac": covered_frac, "complete": complete,
    }


def hourly_frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=HOURLY_SCHEMA)


def baseline_pair(*, target_hour: datetime | None = None, observed: int = 0) -> tuple[pl.DataFrame, pl.DataFrame]:
    target_hour = target_hour or datetime(2025, 9, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EKCH", target_hour, movements=observed, n_samples_enroute=100)])
    history = hourly_frame([
        hourly_row("EKCH", target_hour - timedelta(days=7 * week), movements=30, n_samples_enroute=100)
        for week in (1, 2)
    ])
    return target, history
