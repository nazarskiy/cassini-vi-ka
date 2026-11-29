"""Helpers for tests of T35/T36/T37: fixture hazards and a Parquet writer (the one the fetch side uses)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import h3

from seclayer.hazards.geometry import geom_bbox, geom_centroid
from seclayer.hazards.model import (
    SOURCE_LICENSES,
    Hazard,
    HazardRecord,
    HazardSource,
    compute_status,
)
from seclayer.hazards.store import write_records

FIXED_NOW = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)
FARO = (-7.93, 37.02)  # lon, lat


def square_polygon(lon: float, lat: float, half_deg: float = 0.05) -> dict:
    """A closed square Polygon centred on (lon, lat)."""
    w, e, s, n = lon - half_deg, lon + half_deg, lat - half_deg, lat + half_deg
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def write_hazards_parquet(path: Path, records: Sequence[HazardRecord]) -> None:
    """Atomically write `records` in the store's schema (same writer as the fetch side)."""
    write_records(path, records)


def make_hazard(**overrides: Any) -> HazardRecord:
    """A valid HazardRecord (default: GDACS wildfire `gdacs-wf-1`, polygon around Faro, severity medium,
    active at FIXED_NOW). `overrides` take every Hazard field (a nested `source` may be a dict or a
    HazardSource) plus `ref_at` and `is_current`. `point`, `bbox` and `h3` derive from the geometry unless
    given; `status` is computed at FIXED_NOW unless given."""
    ref_at = overrides.pop("ref_at", FIXED_NOW - timedelta(hours=1))
    is_current = overrides.pop("is_current", True)
    geometry = overrides["geometry"] if "geometry" in overrides else square_polygon(*FARO)
    point = overrides.get("point") or (geom_centroid(geometry) if geometry else FARO)
    point = (round(point[0], 6), round(point[1], 6))
    bbox = overrides.get("bbox") or (geom_bbox(geometry) if geometry else (point[0], point[1], point[0], point[1]))
    src = overrides.get("source")
    if isinstance(src, HazardSource):
        source = src
    else:
        s = {"name": "GDACS", "url": "https://www.gdacs.org/report.aspx?eventid=1&episodeid=1&eventtype=WF",
             "retrieved_at": FIXED_NOW - timedelta(minutes=10), **(src or {})}
        s.setdefault("license", SOURCE_LICENSES[s["name"]])
        source = HazardSource(**s)
    data: dict[str, Any] = {
        "id": "gdacs-wf-1", "kind": "wildfire", "name": "Wildfire near Faro",
        "country": "PT", "severity": "medium", "area_ha": 250.0,
        "observed_at": FIXED_NOW - timedelta(days=2), "updated_at": FIXED_NOW - timedelta(hours=1),
    }
    data.update({k: v for k, v in overrides.items() if k not in ("source", "point", "bbox", "geometry")})
    data.update(geometry=geometry, point=point, bbox=bbox, source=source)
    data.setdefault("h3", h3.latlng_to_cell(point[1], point[0], 7))
    data.setdefault("status", compute_status(ref_at, is_current, FIXED_NOW))
    return HazardRecord(hazard=Hazard.model_validate(data), ref_at=ref_at, is_current=is_current)
