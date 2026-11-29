"""Response and request models of the REST API."""

import math
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from seclayer.facilities.model import Facility
from seclayer.filters import EventFilter
from seclayer.hazards import Hazard
from seclayer.weather.model import WeatherRecord
from seclayer.models import Event, UtcDatetime


class EventsPage(BaseModel):
    items: list[Event]
    next_cursor: str | None


class BaselinePoint(BaseModel):
    t: UtcDatetime  # hour start
    observed: float
    expected: float
    ratio: float | None  # null iff expected == 0


class BaselineSeries(BaseModel):
    metric: str
    window_days: int
    series: list[BaselinePoint]  # ascending t


SiteSource = Literal["seed", "catalog", "custom"]


class AirfieldOut(BaseModel):
    icao: str
    name: str
    point: tuple[float, float]  # [lon, lat]
    h3: str
    radius_nm: float
    added_at: UtcDatetime
    source: SiteSource


class PortOut(BaseModel):
    locode: str
    name: str
    point: tuple[float, float]  # [lon, lat]
    h3: str
    radius_nm: float
    added_at: UtcDatetime
    source: SiteSource


class AirfieldCatalogOut(BaseModel):
    icao: str
    name: str
    country: str
    point: tuple[float, float]


class PortCatalogOut(BaseModel):
    locode: str
    name: str
    country: str
    point: tuple[float, float]


def _check_site_name(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not 1 <= len(v) <= 100:
        raise ValueError("name must be 1..100 characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in v):
        raise ValueError("name must not contain control characters")
    return v


def _check_site_point(v: tuple[float, float] | None) -> tuple[float, float] | None:
    if v is None:
        return None
    lon, lat = v
    if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("point must be [lon, lat] within [-180,180] x [-90,90]")
    return v


class _SiteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    point: tuple[float, float] | None = None
    radius_nm: float | None = None  # range is checked once, in the registry

    _name = field_validator("name")(_check_site_name)
    _point = field_validator("point")(_check_site_point)


class AirfieldCreate(_SiteCreate):
    icao: str = Field(pattern=r"^[A-Za-z]{4}$")


class PortCreate(_SiteCreate):
    locode: str = Field(pattern=r"^[A-Za-z]{2}[A-Za-z0-9]{3}$")


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    last_ingest_at: UtcDatetime | None
    events_total: int


MAX_URL_LENGTH = 2048


class SubscriptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    filter: EventFilter = Field(default_factory=EventFilter)
    secret: str = Field(min_length=16, max_length=256)

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        if len(v) > MAX_URL_LENGTH:
            raise ValueError(f"url longer than {MAX_URL_LENGTH} characters")
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("url must not contain whitespace or control characters")
        try:
            parts = urlsplit(v)
            _ = parts.port  # raises ValueError for a bad port
        except ValueError as exc:
            raise ValueError(f"invalid url: {exc}") from None
        if parts.scheme not in ("http", "https"):
            raise ValueError("url scheme must be http or https")
        if not parts.hostname:
            raise ValueError("url must have a host")
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise ValueError("url must not contain credentials")
        return v


class SubscriptionCreated(BaseModel):
    id: str
    created_at: UtcDatetime


class SubscriptionOut(BaseModel):  # never contains the secret
    id: str
    url: str
    filter: EventFilter
    created_at: UtcDatetime


class FacilityItem(Facility):
    distance_km: float | None = None


class FacilitiesPage(BaseModel):
    items: list[FacilityItem]
    next_cursor: str | None


class HazardItem(Hazard):
    geometry: dict | None = None
    distance_km: float | None = None


class HazardsPage(BaseModel):
    items: list[HazardItem]
    next_cursor: str | None


class WeatherItem(WeatherRecord):
    distance_km: float | None = None


class WeatherPage(BaseModel):
    items: list[WeatherItem]


class EventContext(BaseModel):
    event_id: str
    point: tuple[float, float]
    radius_km: float
    responders: dict[str, list[FacilityItem]]
    hazards: list[HazardItem] = []
    weather: WeatherItem | None = None


class FacilityCoverage(BaseModel):
    retrieved_at: str | None
    regions: list
    counts: dict[str, dict[str, int]]
    total: int
