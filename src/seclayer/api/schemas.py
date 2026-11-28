"""Response and request models of the REST API."""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from seclayer.filters import EventFilter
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


class AirfieldOut(BaseModel):
    icao: str
    name: str
    point: tuple[float, float]  # [lon, lat]
    h3: str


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
