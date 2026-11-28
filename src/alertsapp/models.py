"""Pydantic models owned by the standalone alerts service."""

from datetime import UTC, datetime
import re
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
)
from ulid import ULID


def to_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC."""
    return value.astimezone(UTC)


def iso_z(value: datetime) -> str:
    """Serialize an aware datetime with the canonical UTC ``Z`` suffix."""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


UtcDatetime = Annotated[
    AwareDatetime,
    AfterValidator(to_utc),
    PlainSerializer(iso_z, when_used="json"),
]


def _validate_prefixed_ulid(value: str, prefix: str, name: str) -> str:
    """Validate a service-owned identifier without importing layer types."""
    if not re.fullmatch(rf"{re.escape(prefix)}[0-9A-HJKMNP-TV-Z]{{26}}", value):
        raise ValueError(f"{name} must be {prefix} followed by a ULID")
    try:
        ULID.from_str(value[len(prefix) :])
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name} contains an invalid ULID") from exc
    return value


class _LayerIn(BaseModel):
    """Layer event subset; tolerate schema additions from the upstream service."""

    model_config = ConfigDict(extra="ignore")


class LayerTime(_LayerIn):
    start: UtcDatetime
    end: UtcDatetime
    detected_at: UtcDatetime


class LayerLocation(_LayerIn):
    h3: str
    point: tuple[float, float]


class LayerSubject(_LayerIn):
    kind: str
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


class LayerEvidence(_LayerIn):
    id: str
    kind: str
    sha256: str | None = None
    source: str | None = None


class LayerBaseline(_LayerIn):
    metric: str
    observed: float
    expected: float
    ratio: float | None = None
    window_days: int


class LayerEvent(_LayerIn):
    id: str
    type: str
    domain: str = "air"
    time: LayerTime
    location: LayerLocation
    subject: LayerSubject
    score: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    baseline: LayerBaseline | None = None
    summary: str
    evidence: list[LayerEvidence] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def validate_event_id(cls, value: str) -> str:
        """Require the layer's event prefix and a parseable Crockford ULID."""
        return _validate_prefixed_ulid(value, "evt_", "event id")


TargetKind = Literal["airfield", "aircraft", "operator", "area", "port", "vessel"]
Channel = Literal["feed", "slack"]


class Target(BaseModel):
    """Normalized rule target; unknown fields are rejected at the API boundary."""

    model_config = ConfigDict(extra="forbid")

    kind: TargetKind
    value: str

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: str, info: Any) -> str:
        value = value.strip()
        kind = info.data.get("kind")
        if not value:
            raise ValueError("target value is required")
        if kind == "airfield":
            value = value.upper()
            if len(value) != 4 or not value.isalnum() or not value.isascii():
                raise ValueError("airfield must be a four-character code")
        elif kind == "aircraft":
            from .matching import normalize_registration

            normalized = normalize_registration(value)
            if not normalized or len(normalized) > 12:
                raise ValueError("aircraft target must have a registration of at most 12 characters")
        elif kind == "operator":
            from .matching import normalize_operator

            value = normalize_operator(value)
            if len(value) < 3:
                raise ValueError("operator must contain at least three characters")
        elif kind == "port":
            value = value.upper()
            if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}", value):
                raise ValueError("port must be a five-character UN/LOCODE")
        elif kind == "vessel":
            from .matching import normalize_vessel_id

            normalized_vessel = normalize_vessel_id(value)
            if normalized_vessel is None:
                raise ValueError("vessel must be a 9-digit MMSI or a 7-digit IMO number")
            value = normalized_vessel
        elif kind == "area":
            from .matching import parse_area

            area = parse_area(value)
            if hasattr(area, "cell"):
                value = area.cell
            else:
                value = ",".join(_format_coordinate(n) for n in area)
        return value


def _format_coordinate(value: float) -> str:
    """Keep normalized bbox targets compact and deterministic."""
    return format(value, ".15g")


class RuleCreate(BaseModel):
    """Create or replace body for a rule."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    target: Target | None = None
    event_types: list[str] = Field(default_factory=list)
    min_score: float = Field(0.0, ge=0, le=1)
    min_confidence: float = Field(0.0, ge=0, le=1)
    channels: list[Channel] = Field(default_factory=lambda: ["feed"])
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name is required")
        return value

    @field_validator("event_types")
    @classmethod
    def clean_event_types(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            value = value.strip().lower()
            if not value or len(value) > 64:
                raise ValueError("event types must contain 1 to 64 characters")
            if value not in cleaned:
                cleaned.append(value)
        return cleaned

    @field_validator("channels")
    @classmethod
    def clean_channels(cls, values: list[Channel]) -> list[Channel]:
        cleaned = list(dict.fromkeys(values))
        if "feed" not in cleaned:
            cleaned.insert(0, "feed")
        return cleaned


class Rule(RuleCreate):
    """Persisted rule with stable identity and timestamps."""

    id: str
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("id")
    @classmethod
    def validate_rule_id(cls, value: str) -> str:
        return _validate_prefixed_ulid(value, "rul_", "rule id")


class Alert(BaseModel):
    """Persisted alert with immutable event and rule-name snapshots."""

    id: str
    rule_id: str
    rule_name: str
    event_id: str
    created_at: UtcDatetime
    status: Literal["new", "ack"] = "new"
    acked_at: UtcDatetime | None = None
    event: dict[str, Any]

    @field_validator("id")
    @classmethod
    def validate_alert_id(cls, value: str) -> str:
        return _validate_prefixed_ulid(value, "alr_", "alert id")


class AlertsPage(BaseModel):
    items: list[Alert]
    next_cursor: str | None
    new_total: int


class StatusOut(BaseModel):
    layer_url: str
    layer_connected: bool
    subscription_id: str | None
    last_webhook_at: UtcDatetime | None
    last_backfill_at: UtcDatetime | None
    last_error: str | None
    rules_total: int
    alerts_new: int
    slack_configured: bool
