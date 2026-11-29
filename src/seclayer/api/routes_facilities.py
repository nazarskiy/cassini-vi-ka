"""REST routes for facilities (hospitals, police, fire stations) and per-event responder context."""

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse

from seclayer.api.params import (
    CONTEXT_QUERY_PARAMS,
    FACILITY_DEFAULT_LIMIT,
    FACILITY_MAX_LIMIT,
    FACILITY_MAX_RADIUS_KM,
    FACILITY_QUERY_PARAMS,
    build_facility_query,
    err,
    strict_query,
)
from seclayer.api.routes import _event_or_404, json_response, protected
from seclayer.api.schemas import EventContext, FacilitiesPage, FacilityCoverage, FacilityItem
from seclayer.api.shared_views import DEFAULT_RADIUS_KM, event_context, facility_row, get_facility_store, get_hazard_store, get_weather_store

# Registration order is the contract: /facilities/coverage before /facilities/{facility_id}.


@protected.get("/facilities/coverage", response_model=FacilityCoverage,
               dependencies=[Depends(strict_query(frozenset()))])
def facilities_coverage(request: Request) -> JSONResponse:
    return json_response(FacilityCoverage(**get_facility_store(request.app.state).coverage()))


@protected.get(
    "/facilities",
    response_model=FacilitiesPage,
    dependencies=[Depends(strict_query(FACILITY_QUERY_PARAMS))],
    responses={400: {"description": "invalid_cursor"}, 422: {"description": "invalid_parameter, unknown_parameter"}},
)
def list_facilities(
    request: Request,
    kind: list[str] | None = Query(None, description="hospital, police, fire_station; repeatable or comma-separated"),
    country: str | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    near: str | None = Query(None, description="lon,lat"),
    radius_km: float = Query(DEFAULT_RADIUS_KM, gt=0, le=FACILITY_MAX_RADIUS_KM),
    speciality: list[str] | None = Query(None),
    emergency: bool | None = None,
    q: str | None = None,
    limit: int = Query(FACILITY_DEFAULT_LIMIT, ge=1, le=FACILITY_MAX_LIMIT),
    cursor: str | None = None,
) -> JSONResponse:
    try:
        fq = build_facility_query(kind=kind, country=country, bbox=bbox, near=near, radius_km=radius_km,
                                  speciality=speciality, emergency=emergency, q=q, limit=limit, cursor=cursor)
    except ValueError as exc:  # includes pydantic ValidationError
        msg = str(exc).splitlines()[0]
        if msg.startswith("invalid_near: "):
            msg = msg[len("invalid_near: "):]
            msg = "near: " + msg
        elif "validation error" in msg:
            msg = "invalid facility query parameter"
        raise err(422, "invalid_parameter", msg) from None
    store = get_facility_store(request.app.state)
    try:
        hits, nxt = store.query(fq)
    except ValueError:
        raise err(400, "invalid_cursor", "malformed cursor") from None
    return json_response(FacilitiesPage(items=[FacilityItem.model_validate(facility_row(h)) for h in hits],
                                        next_cursor=nxt))


@protected.get("/facilities/{facility_id}", response_model=FacilityItem,
               dependencies=[Depends(strict_query(frozenset()))],
               responses={404: {"description": "facility_not_found"}})
def get_facility(request: Request, facility_id: str) -> JSONResponse:
    f = get_facility_store(request.app.state).get(facility_id)
    if f is None:
        raise err(404, "facility_not_found", "facility not found")
    return json_response(FacilityItem.model_validate({**f.model_dump(mode="json"), "distance_km": None}))


@protected.get("/events/{event_id}/context", response_model=EventContext,
               dependencies=[Depends(strict_query(CONTEXT_QUERY_PARAMS))],
               responses={404: {"description": "event_not_found"}})
def get_event_context(request: Request, event_id: str,
                      radius_km: float = Query(DEFAULT_RADIUS_KM, gt=0, le=FACILITY_MAX_RADIUS_KM)) -> JSONResponse:
    event = _event_or_404(request, event_id)
    store = get_facility_store(request.app.state)
    return json_response(EventContext(**event_context(store, event, radius_km,
                                                        hazard_store=get_hazard_store(request.app.state),
                                                        weather_store=get_weather_store(request.app.state))))
