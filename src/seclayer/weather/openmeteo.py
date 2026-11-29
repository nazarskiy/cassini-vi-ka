"""Open-Meteo current conditions (ports, airfields without METAR) and ERA5 archive (backtest) (T39)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from seclayer.hazards.http import HttpClient
from seclayer.weather.model import WeatherRecord, WeatherSource, assess

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
OM_LICENSE = "CC BY 4.0"
CURRENT_VARS = ("temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,visibility,cloud_cover,"
                "precipitation,weather_code")
HOURLY_VARS = ("temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,cloud_cover,precipitation,"
               "weather_code")

SiteSpec = tuple[str, str, tuple[float, float]]  # (site, site_kind, (lon, lat))


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v: Any) -> int | None:
    n = _num(v)
    return round(n) if n is not None else None


def _time(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        return None
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def _record(prefix: str, name: str, url: str, kind: str, site: str, site_kind: str, point, observed: datetime,
            vals: dict, retrieved_at: datetime, visibility: float | None) -> WeatherRecord:
    wind, gust, code = _num(vals.get("wind")), _num(vals.get("gust")), _int(vals.get("code"))
    assessment, reasons = assess(visibility_m=visibility, ceiling_ft=None, wind_kt=wind, gust_kt=gust,
                                 weather_code=code, wx=None)
    site = site.upper()
    return WeatherRecord(
        id=f"{prefix}-{site}-{observed:%Y%m%dT%H%MZ}", site=site, site_kind=site_kind, point=tuple(point),
        observed_at=observed, kind=kind, temp_c=_num(vals.get("temp")), wind_dir_deg=_int(vals.get("dir")),
        wind_kt=wind, gust_kt=gust, visibility_m=visibility, cloud_cover_pct=_num(vals.get("cloud")),
        precip_mm=_num(vals.get("precip")), weather_code=code, assessment=assessment,
        assessment_reasons=reasons,
        source=WeatherSource(name=name, license=OM_LICENSE, url=url, retrieved_at=retrieved_at),
    )


def parse_current(obj: dict, site: str, site_kind: str, point, retrieved_at: datetime) -> WeatherRecord | None:
    cur = obj.get("current") if isinstance(obj, dict) else None
    if not isinstance(cur, dict) or obj.get("error"):
        return None
    observed = _time(cur.get("time"))
    if observed is None:
        return None
    vals = {"temp": cur.get("temperature_2m"), "wind": cur.get("wind_speed_10m"),
            "dir": cur.get("wind_direction_10m"), "gust": cur.get("wind_gusts_10m"),
            "cloud": cur.get("cloud_cover"), "precip": cur.get("precipitation"),
            "code": cur.get("weather_code")}
    return _record("om", "Open-Meteo", FORECAST_URL, "observation", site, site_kind, point, observed, vals,
                   retrieved_at, _num(cur.get("visibility")))


def fetch_current(http: HttpClient, sites: Sequence[SiteSpec], retrieved_at: datetime) -> dict[str, WeatherRecord]:
    """One request for all sites (answer: one object for one site, a list for several)."""
    if not sites:
        return {}
    params = {"latitude": ",".join(f"{p[1]:.4f}" for _, _, p in sites),
              "longitude": ",".join(f"{p[0]:.4f}" for _, _, p in sites),
              "current": CURRENT_VARS, "wind_speed_unit": "kn"}
    data = http.get_json(FORECAST_URL, params)
    answers = data if isinstance(data, list) else [data]
    out: dict[str, WeatherRecord] = {}
    for (site, kind, point), obj in zip(sites, answers, strict=False):
        try:
            rec = parse_current(obj, site, kind, point, retrieved_at) if isinstance(obj, dict) else None
        except Exception:  # noqa: BLE001
            rec = None
        if rec is not None:
            out[site.upper()] = rec
    return out


def parse_archive(obj: dict, site: str, site_kind: str, point, retrieved_at: datetime) -> list[WeatherRecord]:
    hourly = obj.get("hourly") if isinstance(obj, dict) else None
    if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
        return []
    cols = {"temp": "temperature_2m", "wind": "wind_speed_10m", "dir": "wind_direction_10m",
            "gust": "wind_gusts_10m", "cloud": "cloud_cover", "precip": "precipitation", "code": "weather_code"}
    series = {k: hourly.get(v) if isinstance(hourly.get(v), list) else [] for k, v in cols.items()}
    out: list[WeatherRecord] = []
    for i, t in enumerate(hourly["time"]):
        observed = _time(t)
        if observed is None:
            continue
        vals = {k: (s[i] if i < len(s) else None) for k, s in series.items()}
        if all(_num(v) is None for v in vals.values()):
            continue  # ERA5 lags about 5 days: trailing hours are all null
        out.append(_record("era5", "Open-Meteo ERA5", ARCHIVE_URL, "reanalysis", site, site_kind, point,
                           observed, vals, retrieved_at, None))
    return out


def fetch_archive(http: HttpClient, site: str, site_kind: str, point, start: date, end: date,
                  retrieved_at: datetime) -> list[WeatherRecord]:
    params = {"latitude": f"{point[1]:.4f}", "longitude": f"{point[0]:.4f}", "start_date": start.isoformat(),
              "end_date": end.isoformat(), "hourly": HOURLY_VARS, "wind_speed_unit": "kn"}
    return parse_archive(http.get_json(ARCHIVE_URL, params), site, site_kind, point, retrieved_at)
