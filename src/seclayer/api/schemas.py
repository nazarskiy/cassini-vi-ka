"""Response and request models of the REST API."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


class SubscriptionCreate(BaseModel):  # T11b: url validation is added with the routes
    model_config = ConfigDict(extra="forbid")

    url: str
    filter: EventFilter = Field(default_factory=EventFilter)
    secret: str = Field(min_length=16, max_length=256)


class SubscriptionCreated(BaseModel):
    id: str
    created_at: UtcDatetime


class SubscriptionOut(BaseModel):  # never contains the secret
    id: str
    url: str
    filter: EventFilter
    created_at: UtcDatetime
