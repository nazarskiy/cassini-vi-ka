"""Hazard records (CLAUDE.md section 4.8) and the query model of the HazardStore (T35a).

Sources are public (EFFIS, GDACS, CEMS Rapid Mapping). Burnt areas show what has already burned, GDACS
footprints are approximate, and this is not an official warning service.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from seclayer.facilities.model import to_iso_z  # noqa: F401  (re-exported for the hazards package)
from seclayer.models import UtcDatetime

Kind = Literal["wildfire", "burnt_area", "flood", "other"]
Status = Literal["active", "recent", "past"]
Severity = Literal["low", "medium", "high"]

KINDS: tuple[Kind, ...] = ("wildfire", "burnt_area", "flood", "other")
STATUSES: tuple[Status, ...] = ("active", "recent", "past")

ACTIVE_H, RECENT_D, MAX_AGE_D = 72, 30, 90

# unverified wording: could not be confirmed from the EFFIS / GDACS / CEMS legal pages. Do not claim CC BY.
SOURCE_LICENSES = {
    "EFFIS": "Copernicus EMS, attribution: EFFIS (c) European Union",
    "GDACS": "GDACS (EC JRC, UN OCHA), attribution required",
    "CEMS-RM": "Copernicus EMS Rapid Mapping, attribution required",
}

_GEOMETRY_TYPES = ("Polygon", "MultiPolygon", "Point")


def compute_status(ref_at: datetime, is_current: bool, now: datetime) -> Status:
    """`age = max(0, now - ref_at)`: active if current and age <= 72 h; recent if age <= 30 d; else past."""
    age = max(timedelta(0), now - ref_at)
    if is_current and age <= timedelta(hours=ACTIVE_H):
        return "active"
    if age <= timedelta(days=RECENT_D):
        return "recent"
    return "past"


class HazardSource(BaseModel):
    name: Literal["EFFIS", "GDACS", "CEMS-RM"]
    license: str
    url: str | None = None
    retrieved_at: UtcDatetime


class Hazard(BaseModel):
    """Exactly section 4.8."""

    id: str  # "effis-ba-123456", URL-safe
    kind: Kind
    status: Status
    name: str
    geometry: dict | None = None  # GeoJSON Polygon | MultiPolygon | Point, WGS84 lon/lat
    point: tuple[float, float]  # centroid (lon, lat), 6 decimals
    h3: str  # resolution 7
    bbox: tuple[float, float, float, float]  # minLon, minLat, maxLon, maxLat
    country: str | None = None
    severity: Severity | None = None
    area_ha: float | None = None
    observed_at: UtcDatetime
    updated_at: UtcDatetime
    source: HazardSource

    @field_validator("point")
    @classmethod
    def _round_point(cls, v: tuple[float, float]) -> tuple[float, float]:
        return (round(v[0], 6), round(v[1], 6))

    @field_validator("geometry")
    @classmethod
    def _geometry_type(cls, v: dict | None) -> dict | None:
        if v is not None and v.get("type") not in _GEOMETRY_TYPES:
            raise ValueError("geometry must be a GeoJSON Polygon, MultiPolygon or Point")
        return v


@dataclass(frozen=True)
class HazardRecord:
    """Fetcher output. `ref_at` is the latest activity time; `is_current` means the source says "ongoing"."""

    hazard: Hazard
    ref_at: datetime
    is_current: bool


class HazardHit(BaseModel):
    hazard: Hazard
    distance_km: float | None = None  # 3 decimals; 0.0 inside the geometry


class HazardQuery(BaseModel):
    kinds: list[Kind] | None = None
    statuses: list[Status] | None = None
    country: str | None = None
    bbox: tuple[float, float, float, float] | None = None  # hazard bbox intersects this
    near: tuple[float, float] | None = None  # lon, lat
    radius_km: float = Field(50, gt=0, le=500)
    since: datetime | None = None  # ref_at >= since; must be tz-aware
    limit: int = Field(100, ge=1, le=500)
    cursor: str | None = None

    @model_validator(mode="after")
    def _check(self) -> HazardQuery:
        if self.since is not None and self.since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        if self.bbox is not None:
            min_lon, min_lat, max_lon, max_lat = self.bbox
            if min_lon > max_lon or min_lat > max_lat:
                raise ValueError("bbox must satisfy minLon <= maxLon and minLat <= maxLat")
        return self
