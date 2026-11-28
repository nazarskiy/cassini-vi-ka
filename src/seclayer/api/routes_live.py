"""REST routes for live positions (T31): /v1/live/aircraft and /v1/live/vessels."""

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse

from seclayer.api.live_positions import (
    AIRCRAFT_MAX_AGE_DEFAULT,
    MAX_AGE_CAP,
    VESSEL_MAX_AGE_DEFAULT,
    LiveAircraftPage,
    LiveVesselPage,
    live_aircraft_cached,
    live_vessels_cached,
)
from seclayer.api.params import err, strict_query
from seclayer.api.routes import json_response, protected
from seclayer.filters import EventFilter


def _bbox(raw: str | None):
    if raw is None:
        return None
    try:
        return EventFilter(bbox=raw).bbox
    except ValueError:  # pydantic ValidationError is a ValueError
        raise err(422, "invalid_parameter", "bbox must be minLon,minLat,maxLon,maxLat") from None


@protected.get(
    "/live/aircraft",
    response_model=LiveAircraftPage,
    dependencies=[Depends(strict_query(frozenset({"airfield", "bbox", "max_age_s"})))],
    responses={404: {"description": "airfield_not_found"}, 422: {"description": "invalid_parameter, unknown_parameter"}},
    description="Latest known position per aircraft from the live ADS-B poll (cached up to 5 s, at most 2000 items).",
)
def live_aircraft_route(
    request: Request,
    airfield: str | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    max_age_s: int = Query(AIRCRAFT_MAX_AGE_DEFAULT, ge=1, le=MAX_AGE_CAP),
) -> JSONResponse:
    state = request.app.state
    code = None
    if airfield is not None:
        site = state.site_registry.get_airfield(airfield)
        if site is None:
            raise err(404, "airfield_not_found", "airfield is not monitored")
        code = site.icao
    box = _bbox(bbox)
    return json_response(live_aircraft_cached(state, airfield=code, bbox=box, max_age_s=max_age_s))


@protected.get(
    "/live/vessels",
    response_model=LiveVesselPage,
    dependencies=[Depends(strict_query(frozenset({"port", "bbox", "max_age_s"})))],
    responses={404: {"description": "port_not_found"}, 422: {"description": "invalid_parameter, unknown_parameter"}},
    description="Latest known position per vessel from the live AIS files (cached up to 5 s, at most 2000 items).",
)
def live_vessels_route(
    request: Request,
    port: str | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    max_age_s: int = Query(VESSEL_MAX_AGE_DEFAULT, ge=1, le=MAX_AGE_CAP),
) -> JSONResponse:
    state = request.app.state
    code = None
    if port is not None:
        site = state.site_registry.get_port(port)
        if site is None:
            raise err(404, "port_not_found", "port is not monitored")
        code = site.locode
    box = _bbox(bbox)
    return json_response(live_vessels_cached(state, port=code, bbox=box, max_age_s=max_age_s))
