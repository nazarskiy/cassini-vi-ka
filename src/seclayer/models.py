"""Event model (CLAUDE.md section 4.2) and its nested models."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

import h3
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    field_validator,
    model_validator,
)
from ulid import ULID

H3_RESOLUTION: int = 7  # stored cell resolution (section 4.2)


def utcnow() -> datetime:
    """Timezone-aware current time in UTC, microsecond precision."""
    return datetime.now(UTC)


def _to_utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC)


def _to_iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


UtcDatetime = Annotated[
    AwareDatetime,
    AfterValidator(_to_utc),
    PlainSerializer(_to_iso_z, when_used="json"),
]


class EventType(StrEnum):
    airport_disruption = "airport_disruption"
    watchlist_flight = "watchlist_flight"
    gnss_interference = "gnss_interference"  # reserved, not emitted in MVP
    transponder_gap = "transponder_gap"  # reserved, not emitted in MVP
    watchlist_vessel = "watchlist_vessel"


class SubjectKind(StrEnum):
    aircraft = "aircraft"
    area = "area"
    airfield = "airfield"
    vessel = "vessel"
    port = "port"


class EvidenceKind(StrEnum):
    track = "track"
    image_chip = "image_chip"
    watchlist_hit = "watchlist_hit"
    gnss_quality = "gnss_quality"
    coverage = "coverage"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


EVENT_ID_RE: re.Pattern = re.compile(r"^evt_[0-9A-HJKMNP-TV-Z]{26}$")  # uppercase Crockford base32 only


def is_valid_event_id(value: str) -> bool:
    """True iff the regex matches AND the ULID part parses. Never raises."""
    try:
        if not isinstance(value, str) or not EVENT_ID_RE.match(value):
            return False
        ULID.from_str(value[4:])
        return True
    except (ValueError, TypeError, OverflowError):
        return False


def new_event_id(when: datetime | None = None) -> str:
    """'evt_' + 26-char ULID whose timestamp is `when` (default utcnow())."""
    if when is None:
        when = utcnow()
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("new_event_id needs a timezone-aware datetime")
    return "evt_" + str(ULID.from_datetime(when))


def _check_event_id(value: str) -> str:
    if not is_valid_event_id(value):
        raise ValueError(f"invalid event id: {value!r}")
    return value


class TimeInfo(_Base):
    start: UtcDatetime
    end: UtcDatetime  # point-in-time events: end == start
    detected_at: UtcDatetime

    @model_validator(mode="after")
    def _end_after_start(self) -> TimeInfo:
        if self.end < self.start:
            raise ValueError("time.end must be >= time.start")
        return self


class Location(_Base):
    h3: str
    point: tuple[float, float]  # [lon, lat]
    geometry: dict[str, Any] | None = None

    @field_validator("h3", mode="before")
    @classmethod
    def _norm_h3(cls, v: Any) -> Any:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("h3")
    @classmethod
    def _check_h3(cls, v: str) -> str:
        if not h3.is_valid_cell(v) or h3.get_resolution(v) != H3_RESOLUTION:
            raise ValueError(f"h3 must be a valid cell of resolution {H3_RESOLUTION}: {v!r}")
        return v

    @field_validator("point")
    @classmethod
    def _check_point(cls, v: tuple[float, float]) -> tuple[float, float]:
        lon, lat = v
        if not -180 <= lon <= 180:
            raise ValueError("lon must be in [-180, 180]")
        if not -90 <= lat <= 90:
            raise ValueError("lat must be in [-90, 90]")
        return v

    @field_validator("geometry")
    @classmethod
    def _check_geometry(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is not None and ("type" not in v or "coordinates" not in v):
            raise ValueError('geometry must contain "type" and "coordinates"')
        return v

    @classmethod
    def from_point(cls, lon: float, lat: float, geometry: dict[str, Any] | None = None) -> Location:
        # h3 wants (lat, lon); point is (lon, lat)
        return cls(h3=h3.latlng_to_cell(lat, lon, H3_RESOLUTION), point=(lon, lat), geometry=geometry)


def _opt_str(upper: bool = False, lower: bool = False):
    def fn(v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str):
            return v
        v = v.strip()
        if not v:
            return None
        if upper:
            v = v.upper()
        if lower:
            v = v.lower()
        return v

    return fn


_ICAO24_RE = re.compile(r"^[0-9a-f]{6}$")
_AIRFIELD_RE = re.compile(r"^[A-Z0-9]{4}$")
_MMSI_RE = re.compile(r"^\d{9}$")
_IMO_RE = re.compile(r"^\d{7}$")
_FLAG_RE = re.compile(r"^[A-Z]{2}$")
_LOCODE_RE = re.compile(r"^[A-Z0-9]{5}$")
_IMO_PREFIX_RE = re.compile(r"^IMO\s*", re.IGNORECASE)


def normalize_imo(value: Any) -> Any:
    """str: strip, drop a leading 'IMO' (case-insensitive) and following whitespace, '' -> None.
    Non-str / None returned unchanged. Does NOT check the digits."""
    if not isinstance(value, str):
        return value
    v = _IMO_PREFIX_RE.sub("", value.strip()).strip()
    return v or None


class Subject(_Base):
    kind: SubjectKind
    icao24: str | None = None
    registration: str | None = None
    callsign: str | None = None
    type_code: str | None = None
    operator: str | None = None
    airfield: str | None = None
    mmsi: str | None = None
    imo: str | None = None
    name: str | None = None
    flag: str | None = None
    port: str | None = None

    @field_validator("icao24", mode="before")
    @classmethod
    def _n_icao24(cls, v: Any) -> Any:
        return _opt_str(lower=True)(v)

    @field_validator("registration", "callsign", "type_code", "airfield", "flag", "port", mode="before")
    @classmethod
    def _n_upper(cls, v: Any) -> Any:
        return _opt_str(upper=True)(v)

    @field_validator("mmsi", mode="before")
    @classmethod
    def _n_mmsi(cls, v: Any) -> Any:
        return _opt_str()(v)

    @field_validator("imo", mode="before")
    @classmethod
    def _n_imo(cls, v: Any) -> Any:
        out = normalize_imo(v)
        if out is None and isinstance(v, str) and _IMO_PREFIX_RE.sub("", v.strip()).strip() == "" and v.strip():
            raise ValueError("imo must be 7 digits")  # a bare "IMO" is not an empty value
        return out

    @field_validator("operator", "name", mode="before")
    @classmethod
    def _n_plain(cls, v: Any) -> Any:
        return _opt_str()(v)

    @field_validator("icao24")
    @classmethod
    def _check_icao24(cls, v: str | None) -> str | None:
        if v is not None and not _ICAO24_RE.match(v):
            raise ValueError("icao24 must be 6 lowercase hex chars")
        return v

    @field_validator("airfield")
    @classmethod
    def _check_airfield(cls, v: str | None) -> str | None:
        if v is not None and not _AIRFIELD_RE.match(v):
            raise ValueError("airfield must be a 4-char ICAO code")
        return v


    @field_validator("mmsi")
    @classmethod
    def _check_mmsi(cls, v: str | None) -> str | None:
        if v is not None and not _MMSI_RE.match(v):
            raise ValueError("mmsi must be 9 digits")
        return v

    @field_validator("imo")
    @classmethod
    def _check_imo(cls, v: str | None) -> str | None:
        if v is not None and not _IMO_RE.match(v):
            raise ValueError("imo must be 7 digits")
        return v

    @field_validator("flag")
    @classmethod
    def _check_flag(cls, v: str | None) -> str | None:
        if v is not None and not _FLAG_RE.match(v):
            raise ValueError("flag must be ISO 3166-1 alpha-2")
        return v

    @field_validator("port")
    @classmethod
    def _check_port(cls, v: str | None) -> str | None:
        if v is not None and not _LOCODE_RE.match(v):
            raise ValueError("port must be a 5-char UN/LOCODE")
        return v


class Baseline(_Base):
    metric: Annotated[str, Field(min_length=1)]
    observed: Annotated[float, Field(ge=0)]
    expected: Annotated[float, Field(ge=0)]
    ratio: Annotated[float, Field(ge=0)] | None = None
    window_days: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _ratio_rule(self) -> Baseline:
        if (self.ratio is None) != (self.expected == 0):
            raise ValueError("ratio must be None if and only if expected == 0")
        return self


class Evidence(_Base):
    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
    kind: EvidenceKind
    uri: Annotated[str, Field(min_length=1)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source: Annotated[str, Field(min_length=1)]
    captured_at: UtcDatetime


class Source(_Base):
    name: str
    license: str
    retrieved_at: UtcDatetime


class Provenance(_Base):
    detector: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*@\d+(\.\d+){0,2}$")]
    run_id: Annotated[str, Field(min_length=1)]
    sources: list[Source] = Field(default_factory=list)


class Event(_Base):
    id: str
    type: EventType
    domain: Literal["air", "maritime"] = "air"
    time: TimeInfo
    location: Location
    subject: Subject
    score: Annotated[float, Field(ge=0, le=1)]
    confidence: Annotated[float, Field(ge=0, le=1)]
    baseline: Baseline | None = None
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    evidence: list[Evidence] = Field(default_factory=list)
    provenance: Provenance
    related: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _v_id(cls, v: str) -> str:
        return _check_event_id(v)

    @field_validator("related")
    @classmethod
    def _v_related(cls, v: list[str]) -> list[str]:
        for item in v:
            _check_event_id(item)
        return v

    @model_validator(mode="after")
    def _cross_checks(self) -> Event:
        ids = [e.id for e in self.evidence]
        if len(ids) != len(set(ids)):
            raise ValueError("evidence ids must be unique within the event")
        if self.id in self.related:
            raise ValueError("related must not contain the event's own id")
        if self.type == EventType.airport_disruption and self.baseline is None:
            raise ValueError("baseline is required for airport_disruption")
        if self.type == EventType.watchlist_vessel and self.domain != "maritime":
            raise ValueError("watchlist_vessel requires domain maritime")
        if self.type in (EventType.airport_disruption, EventType.watchlist_flight) and self.domain != "air":
            raise ValueError(f"{self.type.value} requires domain air")
        kind = self.subject.kind
        is_sea_kind = kind in (SubjectKind.vessel, SubjectKind.port)
        if self.domain == "maritime" and not is_sea_kind:
            raise ValueError("maritime events need subject.kind vessel or port")
        if is_sea_kind and self.domain != "maritime":
            raise ValueError("subject.kind vessel/port requires domain maritime")
        return self

    @property
    def ulid_time(self) -> datetime:
        return ULID.from_str(self.id[4:]).datetime

    @property
    def partition_date(self) -> date:
        return self.ulid_time.date()
