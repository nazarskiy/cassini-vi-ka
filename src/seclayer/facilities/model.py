"""Facility records (CLAUDE.md section 4.6) and the query model of the FacilityStore (T28).

Data comes from OpenStreetMap (ODbL): attribution is required downstream, OSM completeness
varies by country, and facilities outside Czechia without ``addr:country`` have ``country`` null.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from seclayer.models import UtcDatetime

Kind = Literal["hospital", "police", "fire_station"]
KINDS: tuple[Kind, ...] = ("hospital", "police", "fire_station")


def to_iso_z(dt: datetime) -> str:
    """UTC ISO 8601 with a trailing Z (public wrapper for the project's UTC serialisation)."""
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


class Address(BaseModel):
    street: str | None = None
    housenumber: str | None = None
    postcode: str | None = None
    city: str | None = None


class FacilitySource(BaseModel):
    name: str = "OpenStreetMap"
    license: str = "ODbL"
    osm_id: str  # "way/123", "node/5", "relation/9"
    retrieved_at: UtcDatetime


class Facility(BaseModel):
    """Exactly section 4.6. Hospital-only fields are None for other kinds."""

    id: str  # "osm-way-123"
    kind: Kind
    name: str
    name_en: str | None = None
    point: tuple[float, float]  # (lon, lat), 6 decimals
    h3: str  # resolution 7
    country: str | None = None  # ISO alpha-2, upper case
    address: Address = Field(default_factory=Address)
    operator: str | None = None
    operator_type: str | None = None
    phone: str | None = None
    website: str | None = None
    email: str | None = None
    opening_hours: str | None = None
    wikidata: str | None = None
    subtype: str
    specialities: list[str] | None = None
    speciality_source: Literal["osm", "inferred_from_name"] | None = None
    emergency: bool | None = None
    beds: int | None = None
    helipad: bool | None = None
    description: str
    source: FacilitySource

    @field_validator("name")
    @classmethod
    def _name_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name must not be empty")
        return v

    @field_validator("point")
    @classmethod
    def _round_point(cls, v: tuple[float, float]) -> tuple[float, float]:
        return (round(v[0], 6), round(v[1], 6))


class FacilityHit(BaseModel):
    facility: Facility
    distance_km: float | None = None  # rounded to 3 decimals


class FacilityQuery(BaseModel):
    kinds: list[Kind] | None = None
    country: str | None = None
    bbox: tuple[float, float, float, float] | None = None  # minLon,minLat,maxLon,maxLat
    near: tuple[float, float] | None = None  # lon, lat
    radius_km: float = Field(25, gt=0, le=100)
    specialities: list[str] | None = None
    emergency: bool | None = None
    q: str | None = None
    limit: int = Field(100, ge=1, le=500)
    cursor: str | None = None

    @model_validator(mode="after")
    def _check_bbox(self) -> FacilityQuery:
        if self.bbox is not None:
            min_lon, min_lat, max_lon, max_lat = self.bbox
            if min_lon >= max_lon or min_lat >= max_lat:
                raise ValueError("bbox must satisfy minLon < maxLon and minLat < maxLat")
        return self
