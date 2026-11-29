"""Copernicus EMS Rapid Mapping activations to hazard records (T35b, best effort).

The public dashboard list needs no activation code. The detail `extent` is the bounding polygon of the mapped
areas of interest (NOT the damage footprint), so the UI must label it "mapped area".
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from seclayer.hazards.gdacs import GeomCache
from seclayer.hazards.geometry import parse_wkt, simplify_geometry
from seclayer.hazards.http import HttpClient, HttpError
from seclayer.hazards.model import MAX_AGE_D, SOURCE_LICENSES, HazardRecord, HazardSource, Kind
from seclayer.hazards.normalise import EUROPE_BBOX, build_record, country_from_name, parse_dt

log = logging.getLogger(__name__)

LIST_URL = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations-info/"
DETAIL_URL = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations/"
PORTAL_URL = "https://rapidmapping.emergency.copernicus.eu/"  # portal URL form unverified
PAGE_SIZE = 100
MAX_PAGES = 3
_KINDS: dict[str, Kind] = {"wildfire": "wildfire", "flood": "flood"}


def _kind(category: str | None) -> Kind:
    return _KINDS.get((category or "").strip().lower(), "other")


def fetch_cems(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime, geom_cache: GeomCache,
               max_age_days: int = MAX_AGE_D, max_details: int = 25) -> list[HazardRecord]:
    cutoff = now - timedelta(days=max_age_days)
    kept: list[tuple[dict, datetime, tuple[float, float]]] = []
    for page in range(MAX_PAGES):
        payload = http.get_json(LIST_URL, {"limit": str(PAGE_SIZE), "offset": str(page * PAGE_SIZE),
                                           "ordering": "-eventTime"})
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise HttpError(f"{LIST_URL}: unexpected response (no results list)")
        older = False
        for act in results:
            event_time = parse_dt((act or {}).get("eventTime"))
            if event_time is None:
                continue
            if event_time < cutoff:
                older = True
                continue
            geom = parse_wkt(act.get("centroid") or "")
            if not geom or geom["type"] != "Point":
                continue
            lon, lat = geom["coordinates"]
            if not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]) or not act.get("code"):
                continue
            kept.append((act, event_time, (float(lon), float(lat))))
        if older or len(results) < PAGE_SIZE or not payload.get("next"):
            break

    out: list[HazardRecord] = []
    for i, (act, event_time, point) in enumerate(kept):
        code = str(act["code"])
        geometry = None
        if i < max_details:
            key = f"cems_{code}_{act.get('lastUpdate')}"
            geometry = geom_cache.get(key)
            if geometry is None:
                try:
                    detail = http.get_json(DETAIL_URL, {"code": code})
                    extent = ((detail.get("results") or [{}])[0] or {}).get("extent")
                    parsed = parse_wkt(extent) if isinstance(extent, str) else None
                    if parsed and parsed["type"] != "Point":
                        geometry = simplify_geometry(parsed)
                        geom_cache.put(key, geometry)
                except Exception as exc:  # noqa: BLE001  (best effort: keep the Point)
                    log.warning("cems: detail for %s failed: %s", code, exc)
        countries = act.get("countries") or []
        try:
            out.append(build_record(
                id=f"cems-{code}", kind=_kind(act.get("category")), name=act.get("name") or f"Activation {code}",
                geometry=geometry, point=point, country=country_from_name(countries[0]) if countries else None,
                severity=None, area_ha=None, observed_at=event_time,
                updated_at=parse_dt(act.get("lastUpdate")) or event_time, ref_at=event_time,
                is_current=not act.get("closed"),
                source=HazardSource(name="CEMS-RM", license=SOURCE_LICENSES["CEMS-RM"],
                                    url=f"{PORTAL_URL}{code}", retrieved_at=now),
                now=now))
        except Exception as exc:  # noqa: BLE001
            log.debug("cems: skipping %s: %s", code, exc)
    return out
