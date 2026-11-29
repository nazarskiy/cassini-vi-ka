"""Shared normaliser rules for the hazard fetchers (T35b): status, severity, countries, records."""

from __future__ import annotations

import logging
import unicodedata
from datetime import UTC, datetime

import h3

from seclayer.hazards.geometry import geom_bbox, geom_centroid, simplify_geometry
from seclayer.hazards.model import (  # noqa: F401  (compute_status and the constants are re-exported)
    ACTIVE_H,
    MAX_AGE_D,
    RECENT_D,
    Hazard,
    HazardRecord,
    HazardSource,
    Kind,
    Severity,
    compute_status,
)

log = logging.getLogger(__name__)

EUROPE_BBOX = (-25.0, 34.0, 45.0, 72.0)  # minLon, minLat, maxLon, maxLat

_COUNTRIES = {
    "austria": "AT", "belgium": "BE", "bulgaria": "BG", "croatia": "HR", "cyprus": "CY",
    "czechia": "CZ", "czech republic": "CZ", "denmark": "DK", "estonia": "EE", "finland": "FI",
    "france": "FR", "germany": "DE", "greece": "GR", "hungary": "HU", "ireland": "IE", "italy": "IT",
    "latvia": "LV", "lithuania": "LT", "luxembourg": "LU", "malta": "MT", "netherlands": "NL",
    "the netherlands": "NL", "poland": "PL", "portugal": "PT", "romania": "RO", "slovakia": "SK",
    "slovenia": "SI", "spain": "ES", "sweden": "SE",
    "norway": "NO", "iceland": "IS", "switzerland": "CH", "united kingdom": "GB", "uk": "GB",
    "albania": "AL", "bosnia and herzegovina": "BA", "montenegro": "ME", "north macedonia": "MK",
    "serbia": "RS", "kosovo": "XK", "ukraine": "UA", "moldova": "MD", "turkey": "TR", "turkiye": "TR",
    "belarus": "BY",
}


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold().strip()


def country_from_name(name: str | None) -> str | None:
    """CEMS-RM country names to ISO alpha-2 (accent and case insensitive); unknown names give None."""
    if not name:
        return None
    code = _COUNTRIES.get(_fold(name))
    if code is None:
        log.debug("hazards: unknown country name %r", name)
    return code


def effis_country(code: str | None) -> str | None:
    """EFFIS already uses codes; `EL` is Greece and `UK` the United Kingdom, unknown ones are kept as given."""
    if not code or not code.strip():
        return None
    c = code.strip().upper()
    return {"EL": "GR", "UK": "GB"}.get(c, c)


def severity_from_gdacs(level: str | None) -> Severity | None:
    return {"green": "low", "orange": "medium", "red": "high"}.get((level or "").strip().lower())  # type: ignore[return-value]


def severity_from_area_ha(area_ha: float | None) -> Severity | None:
    if area_ha is None:
        return None
    if area_ha < 100:
        return "low"
    if area_ha < 1000:
        return "medium"
    return "high"


def parse_dt(text: str | None) -> datetime | None:
    """`2026-11-12T01:00:00`, `2026-10-30 00:00:00`, with fractions, `Z` or an offset; naive means UTC."""
    if not text or not isinstance(text, str):
        return None
    try:
        dt = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _whole_seconds(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(microsecond=0)


def build_record(*, id: str, kind: Kind, name: str, geometry: dict | None, point: tuple[float, float] | None,
                 country: str | None, severity: Severity | None, area_ha: float | None,
                 observed_at: datetime, updated_at: datetime, ref_at: datetime, is_current: bool,
                 source: HazardSource, now: datetime) -> HazardRecord:
    """Simplify the geometry, truncate times to whole seconds, derive bbox / point / h3 and the status.
    `point` None means the centroid of the geometry; no geometry means a Point geometry at `point`."""
    if geometry is not None:
        geom = simplify_geometry(geometry)
        pt = point if point is not None else geom_centroid(geom)
    else:
        if point is None:
            raise ValueError("build_record needs a geometry or a point")
        pt = point
        geom = {"type": "Point", "coordinates": [pt[0], pt[1]]}
    pt = (round(pt[0], 6), round(pt[1], 6))
    src = source.model_copy(update={"retrieved_at": _whole_seconds(source.retrieved_at)})
    hazard = Hazard(
        id=id, kind=kind, status=compute_status(ref_at, is_current, now), name=name, geometry=geom,
        point=pt, h3=h3.latlng_to_cell(pt[1], pt[0], 7), bbox=geom_bbox(geom), country=country,
        severity=severity, area_ha=area_ha, observed_at=_whole_seconds(observed_at),
        updated_at=_whole_seconds(updated_at), source=src,
    )
    return HazardRecord(hazard=hazard, ref_at=ref_at, is_current=is_current)
