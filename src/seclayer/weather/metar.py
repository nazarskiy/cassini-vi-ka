"""NOAA Aviation Weather Center METAR (JSON) to WeatherRecord (T39)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from seclayer.hazards.http import HttpClient
from seclayer.weather.model import WeatherRecord, WeatherSource, assess

METAR_URL = "https://aviationweather.gov/api/data/metar"
METAR_LICENSE = "US public domain"
METAR_SOURCE = "NOAA AWC METAR"
_COVER_PCT = {"FEW": 25, "SCT": 50, "BKN": 75, "OVC": 100, "OVX": 100, "CLR": 0, "SKC": 0, "CAVOK": 0,
              "NSC": 0, "NCD": 0}
_CEILING_COVERS = ("BKN", "OVC", "OVX")
_CATEGORIES = ("VFR", "MVFR", "IFR", "LIFR")
SM_M = 1609.34


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _epoch(v: Any) -> datetime | None:
    n = _num(v)
    if n is None:
        return None
    try:
        return datetime.fromtimestamp(n, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _observed(obj: dict) -> datetime | None:
    dt = _epoch(obj.get("obsTime"))
    if dt is not None:
        return dt
    rt = obj.get("reportTime")
    if isinstance(rt, str):
        try:
            d = datetime.fromisoformat(rt.replace("Z", "+00:00"))
            return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)
        except ValueError:
            return None
    return None


def _visibility_m(v: Any) -> float | None:
    if isinstance(v, str):
        s = v.strip()
        if s.endswith("+"):
            return 10000.0
        try:
            return round(float(s) * SM_M)
        except ValueError:
            return None
    n = _num(v)
    return round(n * SM_M) if n is not None else None


def parse_metar(obj: dict, site: str, point: tuple[float, float], retrieved_at: datetime) -> WeatherRecord | None:
    observed = _observed(obj)
    if observed is None:
        return None
    site = site.upper()
    wdir = obj.get("wdir")
    wind_dir = int(wdir) if isinstance(wdir, (int, float)) and not isinstance(wdir, bool) else None
    clouds = obj.get("clouds")
    ceiling = cover = None
    if isinstance(clouds, list):
        bases = [_num(c.get("base")) for c in clouds
                 if isinstance(c, dict) and c.get("cover") in _CEILING_COVERS]
        bases = [b for b in bases if b is not None]
        ceiling = min(bases) if bases else None
        pcts = [_COVER_PCT[c["cover"]] for c in clouds if isinstance(c, dict) and c.get("cover") in _COVER_PCT]
        cover = float(max(pcts)) if pcts else 0.0
    vis = _visibility_m(obj.get("visib"))
    wind, gust = _num(obj.get("wspd")), _num(obj.get("wgst"))
    wx = obj.get("wxString") if isinstance(obj.get("wxString"), str) and obj.get("wxString") else None
    cat = obj.get("fltCat") if obj.get("fltCat") in _CATEGORIES else None
    assessment, reasons = assess(visibility_m=vis, ceiling_ft=ceiling, wind_kt=wind, gust_kt=gust,
                                 weather_code=None, wx=wx)
    return WeatherRecord(
        id=f"metar-{site}-{observed:%Y%m%dT%H%MZ}", site=site, site_kind="airfield", point=point,
        observed_at=observed, kind="observation", temp_c=_num(obj.get("temp")), wind_dir_deg=wind_dir,
        wind_kt=wind, gust_kt=gust, visibility_m=vis, ceiling_ft=ceiling, cloud_cover_pct=cover,
        wx=wx, flight_category=cat, raw=obj.get("rawOb") if isinstance(obj.get("rawOb"), str) else None,
        assessment=assessment, assessment_reasons=reasons,
        source=WeatherSource(name=METAR_SOURCE, license=METAR_LICENSE, url=METAR_URL, retrieved_at=retrieved_at),
    )


def fetch_metars(http: HttpClient, icaos: Sequence[str], retrieved_at: datetime, *,
                 points: Mapping[str, tuple[float, float]] | None = None) -> dict[str, WeatherRecord]:
    """One request for all stations; stations absent from the answer are missing from the result.
    `points` gives the registry point per ICAO (fallback: the lat/lon of the METAR object)."""
    ids = [i.upper() for i in icaos]
    if not ids:
        return {}
    data = http.get_json(METAR_URL, {"ids": ",".join(ids), "format": "json"})
    out: dict[str, WeatherRecord] = {}
    if not isinstance(data, list):
        return out
    for obj in data:
        if not isinstance(obj, dict):
            continue
        icao = obj.get("icaoId")
        if not isinstance(icao, str) or icao.upper() not in ids:
            continue
        icao = icao.upper()
        pt = (points or {}).get(icao)
        if pt is None and _num(obj.get("lon")) is not None and _num(obj.get("lat")) is not None:
            pt = (float(obj["lon"]), float(obj["lat"]))
        if pt is None:
            continue
        try:
            rec = parse_metar(obj, icao, pt, retrieved_at)
        except Exception:  # noqa: BLE001  (one bad object never drops the others)
            continue
        if rec is not None and (icao not in out or rec.observed_at > out[icao].observed_at):
            out[icao] = rec
    return out
