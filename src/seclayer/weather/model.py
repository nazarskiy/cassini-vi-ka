"""Weather record (CLAUDE.md section 4.9) and the fixed assessment rule (T39).

METAR is hourly and only at airports with a station; Open-Meteo current values are model-based; ERA5 is a
~31 km reanalysis without visibility or ceiling. This is not an aviation weather briefing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from seclayer.facilities.model import to_iso_z  # noqa: F401  (re-exported for the weather package)
from seclayer.models import UtcDatetime

Assessment = Literal["benign", "marginal", "severe"]
SiteKind = Literal["airfield", "port", "point"]
RecordKind = Literal["observation", "reanalysis"]
FlightCategory = Literal["VFR", "MVFR", "IFR", "LIFR"]

ASSESSMENTS: tuple[Assessment, ...] = ("benign", "marginal", "severe")


class WeatherSource(BaseModel):
    name: str
    license: str
    url: str
    retrieved_at: UtcDatetime


class WeatherRecord(BaseModel):
    """Exactly section 4.9."""

    id: str
    site: str
    site_kind: SiteKind
    point: tuple[float, float]  # lon, lat (site point from the registry)
    observed_at: UtcDatetime
    kind: RecordKind
    temp_c: float | None = None
    wind_dir_deg: int | None = None
    wind_kt: float | None = None
    gust_kt: float | None = None
    visibility_m: float | None = None
    ceiling_ft: float | None = None
    cloud_cover_pct: float | None = None
    precip_mm: float | None = None
    weather_code: int | None = None
    wx: str | None = None
    flight_category: FlightCategory | None = None
    raw: str | None = None
    assessment: Assessment
    assessment_reasons: list[str]
    source: WeatherSource


def _tokens(wx: str | None) -> list[str]:
    return [t.lstrip("+-") for t in wx.split()] if wx else []


def assess(*, visibility_m=None, ceiling_ft=None, wind_kt=None, gust_kt=None, weather_code=None,
           wx=None) -> tuple[Assessment, list[str]]:
    """Fixed rule (unknown inputs are skipped): the highest tier reached and only that tier's reasons."""
    toks = _tokens(wx)

    def has(sub: str) -> bool:
        return any(sub in t for t in toks)

    severe: list[str] = []
    marginal: list[str] = []
    if visibility_m is not None:
        if visibility_m < 1500:
            severe.append(f"visibility {round(visibility_m)} m")
        elif visibility_m < 5000:
            marginal.append(f"visibility {round(visibility_m)} m")
    if ceiling_ft is not None:
        if ceiling_ft < 500:
            severe.append(f"ceiling {round(ceiling_ft)} ft")
        elif ceiling_ft < 1500:
            marginal.append(f"ceiling {round(ceiling_ft)} ft")
    if wind_kt is not None:
        if wind_kt >= 30:
            severe.append(f"wind {round(wind_kt)} kt")
        elif wind_kt >= 20:
            marginal.append(f"wind {round(wind_kt)} kt")
    if gust_kt is not None:
        if gust_kt >= 40:
            severe.append(f"gust {round(gust_kt)} kt")
        elif gust_kt >= 30:
            marginal.append(f"gust {round(gust_kt)} kt")
    wc = weather_code
    if (wc is not None and 95 <= wc <= 99) or has("TS"):
        severe.append("thunderstorm")
    if wc in (56, 57, 66, 67) or has("FZ"):
        severe.append("freezing precipitation")
    if (wc is not None and (71 <= wc <= 77 or wc in (85, 86))) or has("SN"):
        marginal.append("snow")
    if wc in (45, 48) or has("FG"):
        marginal.append("fog")
    if severe:
        return "severe", severe
    if marginal:
        return "marginal", marginal
    return "benign", []
