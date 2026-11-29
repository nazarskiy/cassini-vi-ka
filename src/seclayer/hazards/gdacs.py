"""GDACS wildfire and flood events to hazard records (T35b).

The list endpoint returns one Point per event (pages of at most 100, `pagesize` is ignored). Footprints come
from the per-event geometry endpoint, are simplified, cached on disk and bounded per run.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from seclayer.facilities.overpass import atomic_write_bytes, sanitise_key
from seclayer.hazards.geometry import simplify_geometry
from seclayer.hazards.http import HttpClient, HttpError
from seclayer.hazards.model import SOURCE_LICENSES, HazardRecord, HazardSource
from seclayer.hazards.normalise import EUROPE_BBOX, build_record, parse_dt, severity_from_gdacs

log = logging.getLogger(__name__)

LIST_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
PAGE_SIZE = 100
_GEOM_CLASSES = ("Poly_Affected", "Poly_area", "Poly_Global")
_SEV_RANK = {"high": 0, "medium": 1, "low": 2}


class GeomCache:
    """data/hazards_raw/<key>.json, atomic write; a corrupt or missing file is a miss. `None` dir = no-op."""

    def __init__(self, directory: Path | None) -> None:
        self.directory = Path(directory) if directory is not None else None

    def _path(self, key: str) -> Path | None:
        return self.directory / f"{sanitise_key(key)}.json" if self.directory is not None else None

    def get(self, key: str) -> dict | None:
        path = self._path(key)
        if path is None:
            return None
        try:
            g = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return g if isinstance(g, dict) and g.get("type") in ("Polygon", "MultiPolygon", "Point") else None

    def put(self, key: str, geometry: dict) -> None:
        path = self._path(key)
        if path is None:
            return
        try:
            atomic_write_bytes(path, json.dumps(geometry, separators=(",", ":")).encode("utf-8"))
        except OSError as exc:
            log.warning("hazards: could not cache %s: %s", key, exc)


def _in_bbox(lon: float, lat: float, bbox) -> bool:
    return bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def _build(feature: dict, *, now: datetime, geometry: dict | None = None) -> HazardRecord | None:
    props = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates")
    etype = str(props.get("eventtype") or "").upper()
    eid = props.get("eventid")
    fromdate = parse_dt(props.get("fromdate"))
    if etype not in ("WF", "FL") or eid is None or fromdate is None or not isinstance(coords, list) or len(coords) < 2:
        return None
    todate = parse_dt(props.get("todate")) or fromdate
    countries = props.get("affectedcountries") or []
    iso2 = (countries[0].get("iso2") if countries and isinstance(countries[0], dict) else None) or None
    sev = props.get("severitydata") or {}
    area = None
    if sev.get("severityunit") == "ha":
        try:
            area = float(sev.get("severity"))
        except (TypeError, ValueError):
            area = None
    urls = props.get("url") if isinstance(props.get("url"), dict) else {}
    source = HazardSource(name="GDACS", license=SOURCE_LICENSES["GDACS"], url=urls.get("report"), retrieved_at=now)
    return build_record(
        id=f"gdacs-{etype.lower()}-{eid}", kind="wildfire" if etype == "WF" else "flood",
        name=(props.get("eventname") or props.get("name") or f"GDACS {etype} {eid}"), geometry=geometry,
        point=(float(coords[0]), float(coords[1])), country=str(iso2).upper() if iso2 else None,
        severity=severity_from_gdacs(props.get("alertlevel")), area_ha=area, observed_at=fromdate,
        updated_at=parse_dt(props.get("datemodified")) or todate, ref_at=todate,
        is_current=str(props.get("iscurrent")).lower() == "true", source=source, now=now)


def parse_gdacs_list(payload: dict, *, now: datetime, bbox=None) -> list[tuple[dict, HazardRecord]]:
    """(feature, record) per usable event of one list page; `bbox` (optional) keeps only events whose list
    point is inside it."""
    out = []
    for feature in (payload or {}).get("features") or []:
        coords = ((feature or {}).get("geometry") or {}).get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        if bbox is not None and not _in_bbox(float(coords[0]), float(coords[1]), bbox):
            continue
        try:
            rec = _build(feature, now=now)
        except Exception as exc:  # noqa: BLE001
            log.debug("gdacs: skipping event: %s", exc)
            continue
        if rec is not None:
            out.append((feature, rec))
    return out


def _pick_footprint(payload) -> dict | None:
    by_class = {}
    for f in (payload or {}).get("features") or []:
        g = (f or {}).get("geometry") or {}
        cls = ((f or {}).get("properties") or {}).get("Class")
        if g.get("type") in ("Polygon", "MultiPolygon") and cls not in by_class:
            by_class[cls] = g
    for cls in _GEOM_CLASSES:
        if cls in by_class:
            return simplify_geometry(by_class[cls])
    return None


def _priority(pair: tuple[dict, HazardRecord]):
    feature, rec = pair
    props = feature["properties"]
    modified = parse_dt(props.get("datemodified"))
    rank = _SEV_RANK.get(rec.hazard.severity or "", 3)
    return (rank > 1, rank, not rec.is_current, -(modified.timestamp() if modified else 0.0))


def fetch_gdacs(http: HttpClient, *, bbox=EUROPE_BBOX, now: datetime, geom_cache: GeomCache, days: int = 30,
                max_pages: int = 12, max_geometries: int = 20) -> list[HazardRecord]:
    params = {"eventlist": "WF;FL", "alertlevel": "Green;Orange;Red",
              "fromdate": (now - timedelta(days=days)).strftime("%Y-%m-%d"), "todate": now.strftime("%Y-%m-%d")}
    best: dict[tuple[str, int], tuple[int, dict, HazardRecord]] = {}
    for page in range(1, max_pages + 1):
        payload = http.get_json(LIST_URL, {**params, "pagenumber": str(page)})
        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            raise HttpError(f"{LIST_URL}: unexpected response (no feature list)")
        for feature, rec in parse_gdacs_list(payload, now=now, bbox=bbox):
            props = feature["properties"]
            key = (str(props.get("eventtype")).upper(), props.get("eventid"))
            ep = int(props.get("episodeid") or 0)
            if key not in best or ep > best[key][0]:
                best[key] = (ep, feature, rec)
        if len(payload["features"]) < PAGE_SIZE:
            break
    else:
        log.info("gdacs: stopped at max_pages=%d with full pages", max_pages)

    pairs = sorted(((f, r) for _, f, r in best.values()), key=_priority)
    fetched = 0
    out: list[HazardRecord] = []
    for feature, rec in pairs:
        props = feature["properties"]
        urls = props.get("url") if isinstance(props.get("url"), dict) else {}
        geom_url = urls.get("geometry")
        key = f"gdacs_{str(props['eventtype']).lower()}_{props['eventid']}_{props.get('episodeid')}_{props.get('datemodified')}"
        geometry = geom_cache.get(key)
        if geometry is None and geom_url and fetched < max_geometries:
            fetched += 1
            try:
                geometry = _pick_footprint(http.get_json(geom_url))
                if geometry is not None:
                    geom_cache.put(key, geometry)
            except Exception as exc:  # noqa: BLE001  (a footprint failure never fails the source)
                log.warning("gdacs: geometry for %s failed: %s", rec.hazard.id, exc)
        if geometry is not None and geometry.get("type") != "Point":
            try:
                rec = _build(feature, now=now, geometry=geometry) or rec
            except Exception as exc:  # noqa: BLE001
                log.debug("gdacs: footprint rebuild failed for %s: %s", rec.hazard.id, exc)
        out.append(rec)
    return out
