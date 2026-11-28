"""EventFilter: one filter model shared by REST, MCP, webhooks and the alerts app."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Annotated, Any, Literal, NamedTuple

import h3
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import H3_RESOLUTION, Event, EventType, UtcDatetime, normalize_imo


class BBox(NamedTuple):
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float


_ICAO24_RE = re.compile(r"^[0-9a-f]{6}$")
_MMSI_RE = re.compile(r"^\d{9}$")
_IMO_RE = re.compile(r"^\d{7}$")
_LOCODE_RE = re.compile(r"^[A-Z0-9]{5}$")


def _to_list(v: Any) -> list[str] | None:
    """Accept a list, a single string, or a comma-separated string; strip, drop empties."""
    if v is None:
        return None
    if isinstance(v, str):
        items: Iterable[Any] = v.split(",")
    elif isinstance(v, Iterable):
        items = v
    else:
        items = [v]
    out: list[Any] = []
    for item in items:
        if isinstance(item, str) and not isinstance(item, EventType):
            item = item.strip()
            if not item:
                continue
        out.append(item)
    return out or None


Score = Annotated[float, Field(ge=0, le=1)]


class EventFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    type: list[EventType] | None = None
    airfield: list[str] | None = None
    icao24: list[str] | None = None
    domain: list[Literal["air", "maritime"]] | None = None
    port: list[str] | None = None  # UN/LOCODE, 5 chars, upper-cased
    mmsi: list[str] | None = None  # 9 digits
    imo: list[str] | None = None  # 7 digits, leading "IMO" stripped
    h3: list[str] | None = None
    bbox: BBox | None = None
    since: UtcDatetime | None = None
    until: UtcDatetime | None = None
    min_score: Score | None = None
    min_confidence: Score | None = None

    @field_validator("type", "airfield", "icao24", "h3", "port", "mmsi", "imo", mode="before")
    @classmethod
    def _listify(cls, v: Any) -> Any:
        return _to_list(v)

    @field_validator("domain", mode="before")
    @classmethod
    def _listify_domain(cls, v: Any) -> Any:
        items = _to_list(v)
        if items is None:
            return None
        return [x.lower() if isinstance(x, str) else x for x in items]

    @field_validator("port")
    @classmethod
    def _check_port(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        v = [x.upper() for x in v]
        for x in v:
            if not _LOCODE_RE.match(x):
                raise ValueError(f"port must be a 5-char UN/LOCODE: {x!r}")
        return v

    @field_validator("mmsi")
    @classmethod
    def _check_mmsi(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        for x in v:
            if not _MMSI_RE.match(x):
                raise ValueError(f"mmsi must be 9 digits: {x!r}")
        return v

    @field_validator("imo")
    @classmethod
    def _check_imo(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        out = []
        for x in v:
            n = normalize_imo(x)
            if n is None or not _IMO_RE.match(n):
                raise ValueError(f"imo must be 7 digits: {x!r}")
            out.append(n)
        return out

    @field_validator("airfield")
    @classmethod
    def _upper_airfield(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else [x.upper() for x in v]

    @field_validator("icao24")
    @classmethod
    def _check_icao24(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        v = [x.lower() for x in v]
        for x in v:
            if not _ICAO24_RE.match(x):
                raise ValueError(f"icao24 must be 6 hex chars: {x!r}")
        return v

    @field_validator("h3")
    @classmethod
    def _check_h3(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        v = [x.lower() for x in v]
        for x in v:
            if not h3.is_valid_cell(x):
                raise ValueError(f"invalid h3 cell: {x!r}")
            if h3.get_resolution(x) > H3_RESOLUTION:
                raise ValueError(f"h3 cell finer than resolution {H3_RESOLUTION}: {x!r}")
        return v

    @field_validator("bbox", mode="before")
    @classmethod
    def _parse_bbox(cls, v: Any) -> Any:
        if v is None or isinstance(v, BBox):
            return v
        if isinstance(v, str):
            parts = [p.strip() for p in v.split(",")]
            try:
                return BBox(*(float(p) for p in parts))
            except (TypeError, ValueError) as exc:
                raise ValueError('bbox must be "minLon,minLat,maxLon,maxLat"') from exc
        if isinstance(v, (list, tuple)):
            if len(v) != 4:
                raise ValueError("bbox must have 4 numbers")
            return BBox(*v)
        return v

    @field_validator("bbox")
    @classmethod
    def _check_bbox(cls, v: BBox | None) -> BBox | None:
        if v is None:
            return None
        if not (-180 <= v.min_lon <= 180 and -180 <= v.max_lon <= 180):
            raise ValueError("bbox lon must be in [-180, 180]")
        if not (-90 <= v.min_lat <= 90 and -90 <= v.max_lat <= 90):
            raise ValueError("bbox lat must be in [-90, 90]")
        if v.min_lon > v.max_lon or v.min_lat > v.max_lat:
            raise ValueError("bbox min must be <= max (antimeridian crossing is not supported)")
        return v

    @model_validator(mode="after")
    def _since_until(self) -> EventFilter:
        if self.since is not None and self.until is not None and self.since > self.until:
            raise ValueError("since must be <= until")
        return self

    def matches(self, event: Event) -> bool:
        """Pure-Python evaluation; must agree with EventStore.query/count."""
        if self.type is not None and event.type not in self.type:
            return False
        if self.airfield is not None and event.subject.airfield not in self.airfield:
            return False
        if self.icao24 is not None and event.subject.icao24 not in self.icao24:
            return False
        if self.domain is not None and event.domain not in self.domain:
            return False
        if self.port is not None and event.subject.port not in self.port:
            return False
        if self.mmsi is not None and event.subject.mmsi not in self.mmsi:
            return False
        if self.imo is not None and event.subject.imo not in self.imo:
            return False
        if self.h3 is not None:
            cell = event.location.h3
            if not any(h3.cell_to_parent(cell, h3.get_resolution(c)) == c for c in self.h3):
                return False
        if self.bbox is not None:
            lon, lat = event.location.point
            b = self.bbox
            if not (b.min_lon <= lon <= b.max_lon and b.min_lat <= lat <= b.max_lat):
                return False
        if self.since is not None and event.time.end < self.since:
            return False
        if self.until is not None and event.time.start > self.until:
            return False
        if self.min_score is not None and event.score < self.min_score:
            return False
        if self.min_confidence is not None and event.confidence < self.min_confidence:
            return False
        return True
