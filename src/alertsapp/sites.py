"""Pure helpers and request models for the monitored-sites proxy."""

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SiteKind = Literal["airfields", "ports"]
AIRFIELD_ID = re.compile(r"^[A-Z]{4}$")
LOCODE_ID = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}$")


class _SiteAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=100)
    point: tuple[float, float] | None = None
    radius_nm: float | None = Field(None, gt=0, le=250)

    @field_validator("point")
    @classmethod
    def validate_point(cls, value: tuple[float, float] | None) -> tuple[float, float] | None:
        if value is not None and not (-180 <= value[0] <= 180 and -90 <= value[1] <= 90):
            raise ValueError("point must be (lon, lat) within -180..180 and -90..90")
        return value

    @model_validator(mode="after")
    def name_and_point_together(self) -> "_SiteAdd":
        if (self.name is None) != (self.point is None):
            raise ValueError("name and point go together")
        return self


class AirfieldAdd(_SiteAdd):
    icao: str

    @field_validator("icao")
    @classmethod
    def validate_icao(cls, value: str) -> str:
        value = value.strip().upper()
        if not AIRFIELD_ID.fullmatch(value):
            raise ValueError("icao must be four letters")
        return value


class PortAdd(_SiteAdd):
    locode: str

    @field_validator("locode")
    @classmethod
    def validate_locode(cls, value: str) -> str:
        value = value.strip().upper()
        if not LOCODE_ID.fullmatch(value):
            raise ValueError("locode must be a five-character UN/LOCODE")
        return value


def to_layer_body(model: AirfieldAdd | PortAdd) -> dict[str, Any]:
    """Return the layer request body, dropping unset optional fields."""
    body: dict[str, Any] = {}
    if isinstance(model, AirfieldAdd):
        body["icao"] = model.icao
    else:
        body["locode"] = model.locode
    if model.name is not None:
        body["name"] = model.name
    if model.point is not None:
        body["point"] = [model.point[0], model.point[1]]
    if model.radius_nm is not None:
        body["radius_nm"] = model.radius_nm
    return body


def _join(sites: list[dict], statuses: list[dict], key: str) -> list[dict]:
    by_id = {str(item.get(key, "")).upper(): item for item in statuses if isinstance(item, dict)}
    merged = [{**site, "status": by_id.get(str(site.get(key, "")).upper())} for site in sites]
    return sorted(merged, key=lambda site: str(site.get(key, "")).upper())


def merge_overview(
    airfields: list[dict], ports: list[dict], status: dict | None, status_error: str | None
) -> dict[str, Any]:
    """Join registry sites with live status entries; sites without status get ``None``."""
    status = status if isinstance(status, dict) else None
    generated = status.get("generated_at") if status else None
    if not generated:
        generated = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    feeds = []
    for feed in (status.get("feeds") if status else None) or []:
        if isinstance(feed, dict):
            feeds.append({"name": feed.get("name"), "domain": feed.get("domain"),
                          "last_ok_at": feed.get("last_ok_at"), "last_error": feed.get("last_error")})
    return {
        "generated_at": generated,
        "status_error": status_error if status is None else None,
        "feeds": feeds,
        "airfields": _join(airfields, (status or {}).get("airfields") or [], "icao"),
        "ports": _join(ports, (status or {}).get("ports") or [], "locode"),
    }
