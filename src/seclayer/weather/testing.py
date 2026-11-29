"""Helpers for tests of T39/T40/T41: fixture weather records and a Parquet writer."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from seclayer.weather.model import WeatherRecord, WeatherSource
from seclayer.weather.store import write_records

FIXED_NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
EKCH = (12.656, 55.618)  # lon, lat


def write_weather_parquet(path: Path, records: Sequence[WeatherRecord]) -> None:
    """Atomically write `records` (same writer as the fetch side; `now` = FIXED_NOW for pruning)."""
    write_records(path, records, now=lambda: FIXED_NOW)


def make_weather(**overrides: Any) -> WeatherRecord:
    """A valid benign METAR record at EKCH observed 1 h before FIXED_NOW. `overrides` take every
    WeatherRecord field (`source` may be a dict or WeatherSource); `id` derives from source, site and time
    unless given."""
    src = overrides.pop("source", None)
    if isinstance(src, WeatherSource):
        source = src
    else:
        s = {"name": "NOAA AWC METAR", "license": "US public domain",
             "url": "https://aviationweather.gov/api/data/metar",
             "retrieved_at": FIXED_NOW - timedelta(minutes=5), **(src or {})}
        source = WeatherSource(**s)
    data: dict[str, Any] = {
        "site": "EKCH", "site_kind": "airfield", "point": EKCH,
        "observed_at": FIXED_NOW - timedelta(hours=1), "kind": "observation",
        "temp_c": 5.0, "wind_dir_deg": 240, "wind_kt": 9.0, "gust_kt": None, "visibility_m": 10000.0,
        "ceiling_ft": None, "cloud_cover_pct": 25.0, "precip_mm": None, "weather_code": None, "wx": None,
        "flight_category": "VFR", "raw": None, "assessment": "benign", "assessment_reasons": [],
    }
    data.update(overrides)
    data["source"] = source
    if "id" not in data:
        prefix = {"NOAA AWC METAR": "metar", "Open-Meteo": "om", "Open-Meteo ERA5": "era5"}.get(source.name, "wx")
        data["id"] = f"{prefix}-{data['site']}-{data['observed_at']:%Y%m%dT%H%MZ}"
    return WeatherRecord.model_validate(data)
