"""REST route for weather at monitored sites (METAR, Open-Meteo, ERA5). Read-only, from the WeatherStore file."""

from datetime import datetime

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse

from seclayer.api.params import err, parse_lonlat, strict_query
from seclayer.api.routes import json_response, protected
from seclayer.api.schemas import WeatherItem, WeatherPage
from seclayer.api.shared_views import (
    WEATHER_DEFAULT_RADIUS_KM,
    WEATHER_MAX_RADIUS_KM,
    WEATHER_WINDOW_H,
    get_weather_store,
    weather_row,
)
from seclayer.weather.store import WeatherStore, _haversine_km

WEATHER_QUERY_PARAMS = frozenset({"airfield", "port", "near", "radius_km", "at", "limit"})
_SITE_DESC = "site code (ICAO or UN/LOCODE); repeatable or comma-separated"


def _codes(values: list[str] | None) -> list[str]:
    return [p.strip().upper() for v in values or [] for p in v.split(",") if p.strip()]


def select_weather(store: WeatherStore, *, sites: list[str] | None = None, near: tuple[float, float] | None = None,
                   radius_km: float = WEATHER_DEFAULT_RADIUS_KM, at: datetime | None = None,
                   limit: int = 50) -> list[dict]:
    """Shared by REST and MCP. `sites` and `near` are exclusive. Without `at`: latest observation per site;
    with `at`: record nearest `at` within 3 h. Sorted by distance with `near`, else by site."""
    distances: dict[str, float] = {}
    if near is not None:
        for site in store.sites():
            rec = store.at(site, at, WEATHER_WINDOW_H) if at is not None else (store.latest(site) or [None])[0]
            if rec is None:
                continue
            d = _haversine_km(near, rec.point)
            if d <= radius_km:
                distances[site] = d
        chosen = sorted(distances, key=lambda s: (distances[s], s))
    elif sites:
        chosen = sorted(dict.fromkeys(sites))
    else:
        chosen = store.sites()
    rows: list[dict] = []
    for site in chosen:
        if at is not None:
            rec = store.at(site, at, WEATHER_WINDOW_H)
        else:
            latest = store.latest(site)
            rec = latest[0] if latest else None
        if rec is not None:
            rows.append(weather_row(rec, distances.get(site) if near is not None else None))
    return rows[:limit]


@protected.get("/weather", response_model=WeatherPage, dependencies=[Depends(strict_query(WEATHER_QUERY_PARAMS))],
               responses={422: {"description": "invalid_parameter, unknown_parameter"}})
def get_weather(
    request: Request,
    airfield: list[str] | None = Query(None, description=_SITE_DESC),
    port: list[str] | None = Query(None, description=_SITE_DESC),
    near: str | None = Query(None, description="lon,lat"),
    radius_km: float = Query(WEATHER_DEFAULT_RADIUS_KM, gt=0, le=WEATHER_MAX_RADIUS_KM),
    at: datetime | None = Query(None, description="ISO 8601 with Z or offset (encode '+' as %2B); nearest record "
                                                  "within 3 h per site. Without it: the latest record per site."),
    limit: int = Query(50, ge=1, le=200),
) -> JSONResponse:
    sites = _codes(airfield) + _codes(port)
    if sites and near is not None:
        raise err(422, "invalid_parameter", "use a site filter or near, not both")
    if at is not None and at.tzinfo is None:
        raise err(422, "invalid_parameter", "at must include a timezone (Z or an offset)")
    point = None
    if near is not None:
        try:
            point = parse_lonlat(near)
        except ValueError as exc:
            msg = str(exc)
            raise err(422, "invalid_parameter", "near: " + msg.split(": ", 1)[-1]) from None
    rows = select_weather(get_weather_store(request.app.state), sites=sites, near=point, radius_km=radius_km,
                          at=at, limit=limit)
    return json_response(WeatherPage(items=[WeatherItem.model_validate(r) for r in rows]))
