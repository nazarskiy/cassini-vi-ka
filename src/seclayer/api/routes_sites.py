"""REST routes for monitored sites (T19): airfields and ports, runtime-editable."""

import logging

from fastapi import Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from seclayer.api.params import err, strict_query
from seclayer.api.routes import json_response, protected
from seclayer.api.schemas import (
    AirfieldCatalogOut,
    AirfieldCreate,
    AirfieldOut,
    PortCatalogOut,
    PortCreate,
    PortOut,
)
from seclayer.sites import (
    AirfieldSite,
    CapReached,
    PortSite,
    SiteExists,
    SiteNotFound,
    SitesFileCorrupt,
    search_airfields,
    search_ports,
)

log = logging.getLogger("seclayer.api.sites")
_NONE = Depends(strict_query(frozenset()))
_CATALOG = Depends(strict_query(frozenset({"q", "country", "limit"})))


def _airfield_out(a: AirfieldSite) -> AirfieldOut:
    return AirfieldOut(icao=a.icao, name=a.name, point=(a.lon, a.lat), h3=a.h3,
                       radius_nm=a.radius_nm, added_at=a.added_at, source=a.source)


def _port_out(p: PortSite) -> PortOut:
    return PortOut(locode=p.locode, name=p.name, point=(p.lon, p.lat), h3=p.h3,
                   radius_nm=p.radius_nm, added_at=p.added_at, source=p.source)


def _add(request: Request, kind: str, call):
    """Run a registry add and map its errors to the REST error contract."""
    try:
        return call()
    except SiteExists as exc:
        raise err(409, f"{kind}_exists", f"{kind} {exc} is already monitored") from None
    except SiteNotFound:
        raise err(404, f"{kind}_not_in_catalog",
                  f"{kind} not in the catalog; pass name and point to add a custom one") from None
    except CapReached as exc:
        raise err(422, "site_cap_reached", str(exc)) from None
    except ValueError as exc:
        code, _, message = str(exc).partition(": ")
        raise err(422, code, message or code) from None
    except SitesFileCorrupt as exc:
        raise err(503, "sites_file_corrupt", str(exc)) from None


def _schedule_ring(request: Request, code: str, site) -> None:
    """Ask the optional runtime ring fetcher (T28b) for facilities around a new site; never raises."""
    try:
        fetcher = getattr(request.app.state, "ring_fetcher", None)
        if fetcher:
            fetcher.schedule(code=code, lat=site.lat, lon=site.lon)
    except Exception:  # noqa: BLE001
        log.exception("ring fetch scheduling failed for %s", code)


def _remove(kind: str, call, ident: str) -> Response:
    try:
        call(ident)
    except SiteNotFound:
        raise err(404, f"{kind}_not_found", f"unknown {kind}: {ident}") from None
    except SitesFileCorrupt as exc:
        raise err(503, "sites_file_corrupt", str(exc)) from None
    return Response(status_code=204)


# --- airfields ---------------------------------------------------------------------------------


@protected.get("/airfields", response_model=list[AirfieldOut], dependencies=[_NONE])
def list_airfields(request: Request) -> JSONResponse:
    return json_response([_airfield_out(a) for a in request.app.state.site_registry.list_airfields()])


@protected.get("/airfields/catalog", response_model=list[AirfieldCatalogOut], dependencies=[_CATALOG])
def airfield_catalog(
    q: str | None = None, country: str | None = None, limit: int = Query(20, ge=1, le=100)
) -> JSONResponse:
    return json_response([AirfieldCatalogOut(icao=c.icao, name=c.name, country=c.country, point=(c.lon, c.lat))
                          for c in search_airfields(q, country, limit)])


@protected.get("/airfields/{icao}", response_model=AirfieldOut, responses={404: {"description": "airfield_not_found"}})
def get_airfield(request: Request, icao: str) -> JSONResponse:
    site = request.app.state.site_registry.get_airfield(icao)
    if site is None:
        raise err(404, "airfield_not_found", f"unknown airfield: {icao.strip().upper()}")
    return json_response(_airfield_out(site))


@protected.post(
    "/airfields", response_model=AirfieldOut, status_code=201,
    responses={404: {"description": "airfield_not_in_catalog"}, 409: {"description": "airfield_exists"},
               422: {"description": "site_cap_reached, invalid_radius, name_required"},
               503: {"description": "sites_file_corrupt"}},
)
def add_airfield(request: Request, body: AirfieldCreate) -> JSONResponse:
    reg = request.app.state.site_registry
    site = _add(request, "airfield", lambda: reg.add_airfield(
        body.icao, name=body.name, point=body.point, radius_nm=body.radius_nm))
    _schedule_ring(request, site.icao, site)
    return json_response(_airfield_out(site), 201, {"Location": f"/v1/airfields/{site.icao}"})


@protected.delete("/airfields/{icao}", status_code=204, responses={404: {"description": "airfield_not_found"}})
def delete_airfield(request: Request, icao: str) -> Response:
    return _remove("airfield", request.app.state.site_registry.remove_airfield, icao.strip().upper())


# --- ports -------------------------------------------------------------------------------------


@protected.get("/ports", response_model=list[PortOut], dependencies=[_NONE])
def list_ports(request: Request) -> JSONResponse:
    return json_response([_port_out(p) for p in request.app.state.site_registry.list_ports()])


@protected.get("/ports/catalog", response_model=list[PortCatalogOut], dependencies=[_CATALOG])
def port_catalog(
    q: str | None = None, country: str | None = None, limit: int = Query(20, ge=1, le=100)
) -> JSONResponse:
    return json_response([PortCatalogOut(locode=c.locode, name=c.name, country=c.country, point=(c.lon, c.lat))
                          for c in search_ports(q, country, limit)])


@protected.get("/ports/{locode}", response_model=PortOut, responses={404: {"description": "port_not_found"}})
def get_port(request: Request, locode: str) -> JSONResponse:
    site = request.app.state.site_registry.get_port(locode)
    if site is None:
        raise err(404, "port_not_found", f"unknown port: {locode.strip().upper()}")
    return json_response(_port_out(site))


@protected.post(
    "/ports", response_model=PortOut, status_code=201,
    responses={404: {"description": "port_not_in_catalog"}, 409: {"description": "port_exists"},
               422: {"description": "site_cap_reached, invalid_radius, name_required"},
               503: {"description": "sites_file_corrupt"}},
)
def add_port(request: Request, body: PortCreate) -> JSONResponse:
    reg = request.app.state.site_registry
    site = _add(request, "port", lambda: reg.add_port(
        body.locode, name=body.name, point=body.point, radius_nm=body.radius_nm))
    _schedule_ring(request, site.locode, site)
    return json_response(_port_out(site), 201, {"Location": f"/v1/ports/{site.locode}"})


@protected.delete("/ports/{locode}", status_code=204, responses={404: {"description": "port_not_found"}})
def delete_port(request: Request, locode: str) -> Response:
    return _remove("port", request.app.state.site_registry.remove_port, locode.strip().upper())
