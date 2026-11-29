"""REST routes for hazard zones (fires, floods; EFFIS, GDACS, CEMS-RM). Read-only, from the HazardStore file."""

from datetime import datetime

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse

from seclayer.api.params import (
    GEOJSON_QUERY_PARAMS,
    HAZARD_QUERY_PARAMS,
    build_hazard_query,
    err,
    strict_query,
)
from seclayer.api.routes import json_response, protected
from seclayer.api.schemas import HazardItem, HazardsPage
from seclayer.api.shared_views import (
    HAZARD_DEFAULT_RADIUS_KM,
    HAZARD_MAX_RADIUS_KM,
    get_hazard_store,
    hazard_row,
)

_KIND_DESC = "wildfire, burnt_area, flood, other; repeatable or comma-separated"
_STATUS_DESC = "active, recent, past; repeatable or comma-separated"
_SINCE_DESC = ("ISO 8601; latest activity time (ref_at), so a still-active hazard matches a recent `since`. "
               "Encode '+' as %2B.")
_ERRORS = {400: {"description": "invalid_cursor"}, 422: {"description": "invalid_parameter, unknown_parameter"}}

# Registration order is the contract: /hazards/geojson, /hazards, then /hazards/{hazard_id}.


def _build(*, kind, status, country, bbox, near, radius_km, since, limit, cursor):
    try:
        return build_hazard_query(kind=kind, status=status, country=country, bbox=bbox, near=near,
                                  radius_km=radius_km, since=since, limit=limit, cursor=cursor)
    except ValueError as exc:  # includes pydantic ValidationError
        msg = str(exc).splitlines()[0]
        if msg.startswith("invalid_near: "):
            msg = "near: " + msg[len("invalid_near: "):]
        elif "validation error" in msg:
            msg = "invalid hazard query parameter"
        raise err(422, "invalid_parameter", msg) from None


def _page(request: Request, q, include_geometry: bool):
    store = get_hazard_store(request.app.state)
    try:
        return store.query(q, include_geometry=include_geometry)
    except ValueError:
        raise err(400, "invalid_cursor", "malformed cursor") from None


@protected.get("/hazards/geojson", dependencies=[Depends(strict_query(GEOJSON_QUERY_PARAMS))], responses=_ERRORS)
def hazards_geojson(
    request: Request,
    kind: list[str] | None = Query(None, description=_KIND_DESC),
    status: list[str] | None = Query(None, description=_STATUS_DESC),
    country: str | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    near: str | None = Query(None, description="lon,lat"),
    radius_km: float = Query(HAZARD_DEFAULT_RADIUS_KM, gt=0, le=HAZARD_MAX_RADIUS_KM),
    since: datetime | None = Query(None, description=_SINCE_DESC),
    limit: int = Query(500, ge=1, le=500),
) -> JSONResponse:
    q = _build(kind=kind, status=status, country=country, bbox=bbox, near=near, radius_km=radius_km,
               since=since, limit=limit, cursor=None)
    hits, nxt = _page(request, q, True)
    features = []
    for h in hits:
        row = hazard_row(h)
        geometry = row.pop("geometry")
        features.append({"type": "Feature", "id": row["id"], "geometry": geometry, "properties": row})
    return JSONResponse({"type": "FeatureCollection", "truncated": nxt is not None, "features": features})


@protected.get("/hazards", response_model=HazardsPage, dependencies=[Depends(strict_query(HAZARD_QUERY_PARAMS))],
               responses=_ERRORS)
def list_hazards(
    request: Request,
    kind: list[str] | None = Query(None, description=_KIND_DESC),
    status: list[str] | None = Query(None, description=_STATUS_DESC),
    country: str | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    near: str | None = Query(None, description="lon,lat"),
    radius_km: float = Query(HAZARD_DEFAULT_RADIUS_KM, gt=0, le=HAZARD_MAX_RADIUS_KM),
    since: datetime | None = Query(None, description=_SINCE_DESC),
    geometry: bool = False,
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = None,
) -> JSONResponse:
    q = _build(kind=kind, status=status, country=country, bbox=bbox, near=near, radius_km=radius_km,
               since=since, limit=limit, cursor=cursor)
    hits, nxt = _page(request, q, geometry)
    return json_response(HazardsPage(items=[HazardItem.model_validate(hazard_row(h)) for h in hits],
                                     next_cursor=nxt))


@protected.get("/hazards/{hazard_id}", response_model=HazardItem, dependencies=[Depends(strict_query(frozenset()))],
               responses={404: {"description": "hazard_not_found"}})
def get_hazard(request: Request, hazard_id: str) -> JSONResponse:
    h = get_hazard_store(request.app.state).get(hazard_id)
    if h is None:
        raise err(404, "hazard_not_found", "hazard not found")
    return json_response(HazardItem.model_validate({**h.model_dump(mode="json"), "distance_km": None}))
