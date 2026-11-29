"""EFFIS burnt areas (WFS 2.0.0, layer `ms:modis.ba.poly.month`, last 30 days) to hazard records (T35b).

Axis order: with the `urn:ogc:def:crs:EPSG::4326` CRS the WFS bbox is `minLat,minLon,maxLat,maxLon`
(swapping gives Turkey instead of Spain); the returned GeoJSON coordinates are lon, lat.
"""

from __future__ import annotations

import logging
from datetime import datetime

from seclayer.hazards.http import HttpClient, HttpError
from seclayer.hazards.model import SOURCE_LICENSES, HazardRecord, HazardSource
from seclayer.hazards.normalise import (
    EUROPE_BBOX,
    build_record,
    effis_country,
    parse_dt,
    severity_from_area_ha,
)

log = logging.getLogger(__name__)

EFFIS_URL = "https://maps.effis.emergency.copernicus.eu/effis"
EFFIS_HOME = "https://effis.jrc.ec.europa.eu"
TIMEOUT_S = 90.0


def _bbox_param(bbox: tuple[float, float, float, float]) -> str:
    min_lon, min_lat, max_lon, max_lat = bbox
    return f"{min_lat:g},{min_lon:g},{max_lat:g},{max_lon:g},urn:ogc:def:crs:EPSG::4326"


def fetch_effis(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime,
                layer: str = "modis.ba.poly.month") -> list[HazardRecord]:
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": f"ms:{layer}",
        "outputFormat": "application/json; subtype=geojson", "bbox": _bbox_param(bbox),
    }
    payload = http.get_json(EFFIS_URL, params, timeout_s=TIMEOUT_S)
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise HttpError(f"{EFFIS_URL}: unexpected response (no feature list)")
    return parse_effis(payload, now=now)


def _float(text) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _name(props: dict, country: str | None) -> str:
    parts = []
    for key in ("COMMUNE", "PROVINCE"):
        v = props.get(key)
        if isinstance(v, str) and v.strip() and v.strip().upper() != "N.A.":
            parts.append(v.strip())
    if parts:
        return "Burnt area, " + ", ".join(parts)
    return f"Burnt area ({country})" if country else "Burnt area"


def parse_effis(payload: dict, *, now: datetime) -> list[HazardRecord]:
    source = HazardSource(name="EFFIS", license=SOURCE_LICENSES["EFFIS"], url=EFFIS_HOME, retrieved_at=now)
    out: list[HazardRecord] = []
    seen: set[str] = set()
    skipped = 0
    for feature in payload.get("features") or []:
        props = (feature or {}).get("properties") or {}
        geom = (feature or {}).get("geometry")
        fid = str(props.get("id") or "").strip()
        fire = parse_dt(props.get("FIREDATE"))
        if (not fid or fid in seen or fire is None or not isinstance(geom, dict)
                or geom.get("type") not in ("Polygon", "MultiPolygon") or not geom.get("coordinates")):
            skipped += 1
            continue
        seen.add(fid)
        country = effis_country(props.get("COUNTRY"))
        area = _float(props.get("AREA_HA"))
        try:
            out.append(build_record(
                id=f"effis-ba-{fid}", kind="burnt_area", name=_name(props, country), geometry=geom, point=None,
                country=country, severity=severity_from_area_ha(area), area_ha=area, observed_at=fire,
                updated_at=parse_dt(props.get("LASTUPDATE")) or fire, ref_at=fire, is_current=True,
                source=source, now=now))
        except Exception as exc:  # noqa: BLE001  (one odd feature never fails the source)
            log.debug("effis: skipping feature %s: %s", fid, exc)
            skipped += 1
    if skipped:
        log.debug("effis: skipped %d unusable features", skipped)
    return out
