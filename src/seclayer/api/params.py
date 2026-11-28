"""Shared request-parameter helpers: error builder, strict query check, EventFilter dependency."""

from collections.abc import Callable

from fastapi import HTTPException, Query, Request
from pydantic import ValidationError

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
