"""Shared request-parameter helpers: error builder, strict query check, EventFilter dependency."""

import math
from collections.abc import Callable

from fastapi import HTTPException, Query, Request
from pydantic import ValidationError

from seclayer.facilities.model import FacilityQuery
from seclayer.filters import EventFilter

API_DEFAULT_LIMIT: int = 50
API_MAX_LIMIT: int = 100  # below EventStore.MAX_LIMIT (500) on purpose
EVENT_QUERY_PARAMS: frozenset[str] = frozenset(
    {"type", "airfield", "icao24", "domain", "port", "mmsi", "imo", "h3", "bbox", "since", "until",
     "min_score", "min_confidence", "limit", "cursor"}
)
BASELINE_QUERY_PARAMS: frozenset[str] = frozenset({"airfield", "metric", "since", "until"})


def err(status_code: int, code: str, message: str) -> HTTPException:
    """HTTPException with detail={"code", "message"}. Raise it."""
    return HTTPException(status_code, detail={"code": code, "message": message})


def strict_query(allowed: frozenset[str]) -> Callable[[Request], None]:
    """Dependency factory: an unknown query parameter is a 422, never silently ignored.

    Without it a typo such as `airfeild=EKCH` would return ALL events.
    """

    def _check(request: Request) -> None:
        unknown = sorted({k for k in request.query_params.keys() if k not in allowed})
        if unknown:
            raise err(422, "unknown_parameter", f"unknown query parameter: {', '.join(unknown)}")

    return _check


def _join(values: list[str] | None) -> str | None:
    # EventFilter's _to_list splits only a plain string on commas, so repeated and
    # comma-separated values are passed as ONE comma-joined string.
    return None if not values else ",".join(values)


def get_event_filter(
    type_: list[str] | None = Query(None, alias="type"),
    airfield: list[str] | None = Query(None),
    icao24: list[str] | None = Query(None),
    domain: list[str] | None = Query(None),
    port: list[str] | None = Query(None),
    mmsi: list[str] | None = Query(None),
    imo: list[str] | None = Query(None),
    h3_: list[str] | None = Query(None, alias="h3"),
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    since: str | None = Query(
        None,
        description="ISO 8601 UTC, e.g. 2026-11-28T13:00:00Z; events whose [time.start, time.end] "
        "overlap [since, until]. Encode '+' as %2B.",
    ),
    until: str | None = Query(None, description="as since"),
    min_score: float | None = Query(None),
    min_confidence: float | None = Query(None),
) -> EventFilter:
    raw = {
        "type": _join(type_),
        "airfield": _join(airfield),
        "icao24": _join(icao24),
        "domain": _join(domain),
        "port": _join(port),
        "mmsi": _join(mmsi),
        "imo": _join(imo),
        "h3": _join(h3_),
        "bbox": bbox,
        "since": since,
        "until": until,
        "min_score": min_score,
        "min_confidence": min_confidence,
    }
    try:
        return EventFilter(**{k: v for k, v in raw.items() if v is not None})
    except ValidationError as exc:
        first = exc.errors()[0]  # never echo `input`
        field = ".".join(str(p) for p in first["loc"])
        message = f"{field}: {first['msg']}" if field else first["msg"]
        raise err(422, "invalid_filter", message) from None

FACILITY_QUERY_PARAMS: frozenset[str] = frozenset(
    {"kind", "country", "bbox", "near", "radius_km", "speciality", "emergency", "q", "limit", "cursor"}
)
CONTEXT_QUERY_PARAMS: frozenset[str] = frozenset({"radius_km"})
FACILITY_DEFAULT_LIMIT = 100
FACILITY_MAX_LIMIT = 500
FACILITY_MAX_RADIUS_KM = 100.0
_FACILITY_KINDS = ("hospital", "police", "fire_station")


def parse_lonlat(value: str) -> tuple[float, float]:
    from seclayer.api.shared_views import parse_lonlat as _p

    return _p(value)


def _split(values: list[str] | None, lower: bool = True) -> list[str] | None:
    out = [p.strip().lower() if lower else p.strip() for v in values or [] for p in v.split(",") if p.strip()]
    return out or None


def build_facility_query(*, kind, country, bbox, near, radius_km, speciality, emergency, q, limit, cursor) -> FacilityQuery:
    """Raises ValueError (incl. pydantic ValidationError) on bad input; callers map it to 422 invalid_parameter."""
    kinds = _split(kind)
    if kinds and any(k not in _FACILITY_KINDS for k in kinds):
        raise ValueError("kind must be one of hospital, police, fire_station")
    box = None
    if bbox is not None:
        try:
            box = tuple(float(p) for p in bbox.split(","))
        except ValueError:
            raise ValueError("bbox must be minLon,minLat,maxLon,maxLat") from None
        if (len(box) != 4 or not all(math.isfinite(x) for x in box) or box[0] >= box[2] or box[1] >= box[3]
                or not (-180 <= box[0] and box[2] <= 180 and -90 <= box[1] and box[3] <= 90)):
            raise ValueError("bbox must be minLon,minLat,maxLon,maxLat with min < max in range")
    return FacilityQuery(
        kinds=kinds, country=country.strip().upper() if country else None, bbox=box,
        near=parse_lonlat(near) if near is not None else None, radius_km=radius_km,
        specialities=_split(speciality), emergency=emergency, q=q or None, limit=limit, cursor=cursor)
