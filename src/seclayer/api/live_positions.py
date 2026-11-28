"""Latest position per aircraft / vessel from the live Parquet files (T31, Contract section 4.7)."""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from pydantic import BaseModel

from seclayer.detectors.watchlist_vessel import EARTH_RADIUS_NM
from seclayer.filters import BBox
from seclayer.ingest.ais.writer import read_static, scan_vessel_states
from seclayer.ingest.writer import scan_states
from seclayer.models import UtcDatetime, utcnow
from seclayer.watchlist.build import load_watchlist, watchlist_hexes, watchlist_path
from seclayer.watchlist.vessels import (
    VesselIndex,
    build_vessel_index,
    load_vessel_watchlist,
    match_vessel,
    normalize_imo,
    vessel_watchlist_path,
)

log = logging.getLogger(__name__)

LIVE_CACHE_TTL_S = 5.0
LIVE_MAX_ITEMS = 2000
AIRCRAFT_MAX_AGE_DEFAULT, VESSEL_MAX_AGE_DEFAULT, MAX_AGE_CAP = 120, 600, 3600
_CACHE_MAX_ENTRIES = 64


class LiveAircraftOut(BaseModel):
    icao24: str
    callsign: str | None
    registration: str | None
    type_code: str | None
    point: tuple[float, float]  # [lon, lat]
    alt_ft: int | None
    gs_kt: float | None
    track_deg: float | None
    vrate_fpm: int | None
    on_ground: bool
    squawk: str | None
    seen_at: UtcDatetime
    airfield: str | None
    watchlisted: bool
    source: str


class LiveVesselOut(BaseModel):
    mmsi: str
    imo: str | None
    name: str | None
    point: tuple[float, float]
    sog_kn: float | None
    cog_deg: float | None
    heading: float | None
    nav_status: str | None
    ship_type: str | None
    destination: str | None
    seen_at: UtcDatetime
    port: str | None
    watchlisted: bool
    risk: Literal["sanction", "shadow_fleet"] | None
    source: str


class LiveAircraftPage(BaseModel):
    generated_at: UtcDatetime
    items: list[LiveAircraftOut]


class LiveVesselPage(BaseModel):
    generated_at: UtcDatetime
    items: list[LiveVesselOut]


_NAV = {0: "under_way_engine", 1: "at_anchor", 2: "not_under_command", 3: "restricted_maneuverability",
        4: "constrained_by_draught", 5: "moored", 6: "aground", 7: "fishing", 8: "under_way_sailing",
        9: "reserved", 10: "reserved", 11: "towing_astern", 12: "pushing_or_towing_alongside",
        13: "reserved", 14: "ais_sart"}
_SHIP_EXACT = {30: "fishing", 31: "towing", 32: "towing", 33: "dredging", 34: "diving", 35: "military",
               36: "sailing", 37: "pleasure", 50: "pilot", 51: "search_rescue", 52: "tug", 53: "port_tender",
               55: "law_enforcement", 58: "medical", 59: "other"}
_SHIP_RANGES = ((20, 29, "wing_in_ground"), (40, 49, "high_speed"), (60, 69, "passenger"),
                (70, 79, "cargo"), (80, 89, "tanker"), (90, 99, "other"))


def nav_status_label(code) -> str | None:
    return None if code is None else _NAV.get(int(code))


def ship_type_category(code) -> str | None:
    if code is None:
        return None
    c = int(code)
    if c in _SHIP_EXACT:
        return _SHIP_EXACT[c]
    for lo, hi, label in _SHIP_RANGES:
        if lo <= c <= hi:
            return label
    return None


def _haversine_nm(lat0: float, lon0: float, lat: float, lon: float) -> float:
    r = math.pi / 180.0
    dlat, dlon = (lat - lat0) * r, (lon - lon0) * r
    a = math.sin(dlat / 2) ** 2 + math.cos(lat0 * r) * math.cos(lat * r) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_NM * math.asin(math.sqrt(min(1.0, max(0.0, a))))


def _nearest_site(sites, key: str, lat: float, lon: float) -> str | None:
    best: tuple[float, str] | None = None
    for s in sites:
        d = _haversine_nm(s.lat, s.lon, lat, lon)
        if d <= s.radius_nm and (best is None or d < best[0]):
            best = (d, getattr(s, key))
    return best[1] if best else None


# -- mtime-keyed file caches --
_FILE_LOCK = threading.Lock()
_FILE_CACHE: dict[tuple[str, str], tuple[int, object]] = {}


def _cached_file(kind: str, path: Path, loader, empty):
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return empty
    key = (kind, str(path))
    with _FILE_LOCK:
        hit = _FILE_CACHE.get(key)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    try:
        value = loader()
    except Exception:
        log.debug("live: %s unreadable", path, exc_info=True)
        value = empty
    with _FILE_LOCK:
        _FILE_CACHE[key] = (mtime, value)
    return value


def _aircraft_watch_hexes(data_dir) -> frozenset[str]:
    p = watchlist_path(data_dir)
    return _cached_file("hexes", p, lambda: frozenset(watchlist_hexes(load_watchlist(data_dir))), frozenset())


def _vessel_index(data_dir) -> VesselIndex:
    p = vessel_watchlist_path(data_dir)
    return _cached_file("vindex", p, lambda: build_vessel_index(load_vessel_watchlist(data_dir)),
                        build_vessel_index(pl.DataFrame(schema={"mmsi": pl.String, "imo": pl.String})))


def _static_lookup(data_dir) -> dict[str, dict]:
    from seclayer.ingest.ais.writer import static_path

    def load():
        df = read_static(data_dir)
        df = df.sort("updated_at", nulls_last=False).unique(subset="mmsi", keep="last", maintain_order=True)
        return {r["mmsi"]: r for r in df.iter_rows(named=True)}

    return _cached_file("static", static_path(data_dir), load, {})


def _bbox_filter(df: pl.LazyFrame, bbox: BBox | None) -> pl.LazyFrame:
    if bbox is None:
        return df
    return df.filter(pl.col("lon").is_between(bbox.min_lon, bbox.max_lon)
                     & pl.col("lat").is_between(bbox.min_lat, bbox.max_lat))


def _r1(x) -> float | None:
    return None if x is None else round(float(x), 1)


def _i(x) -> int | None:
    return None if x is None else int(x)


def live_aircraft(state, *, airfield: str | None, bbox: BBox | None, max_age_s: int,
                  now: datetime | None = None) -> LiveAircraftPage:
    now = now or utcnow()
    data_dir = state.settings.data_dir
    cols = ["icao24", "t", "lat", "lon", "alt_baro_ft", "alt_geom_ft", "gs_kt", "track_deg", "baro_rate_fpm",
            "callsign", "registration", "type_code", "squawk", "on_ground", "source"]
    try:
        lf = scan_states(data_dir, now - timedelta(seconds=max_age_s), now + timedelta(seconds=1))
        df = (_bbox_filter(lf.select(cols).drop_nulls(["lat", "lon"]), bbox).collect()
              .unique(subset="icao24", keep="last", maintain_order=True))
    except Exception:
        log.warning("live: aircraft scan failed", exc_info=True)
        return LiveAircraftPage(generated_at=now, items=[])
    airfields = state.site_registry.list_airfields()
    watch = _aircraft_watch_hexes(data_dir)
    items: list[LiveAircraftOut] = []
    for r in df.iter_rows(named=True):
        site = _nearest_site(airfields, "icao", r["lat"], r["lon"])
        if airfield is not None and site != airfield:
            continue
        on_ground = bool(r["on_ground"])
        alt = r["alt_baro_ft"] if r["alt_baro_ft"] is not None else r["alt_geom_ft"]
        items.append(LiveAircraftOut(
            icao24=r["icao24"], callsign=(r["callsign"] or "").strip() or None,
            registration=r["registration"], type_code=r["type_code"],
            point=(r["lon"], r["lat"]), alt_ft=None if on_ground else _i(alt),
            gs_kt=_r1(r["gs_kt"]), track_deg=_r1(r["track_deg"]), vrate_fpm=_i(r["baro_rate_fpm"]),
            on_ground=on_ground, squawk=r["squawk"], seen_at=r["t"], airfield=site,
            watchlisted=r["icao24"] in watch, source=r["source"] or "adsb.fi"))
    items.sort(key=lambda i: i.icao24)
    items.sort(key=lambda i: i.seen_at, reverse=True)
    return LiveAircraftPage(generated_at=now, items=items[:LIVE_MAX_ITEMS])


def live_vessels(state, *, port: str | None, bbox: BBox | None, max_age_s: int,
                 now: datetime | None = None) -> LiveVesselPage:
    now = now or utcnow()
    data_dir = state.settings.data_dir
    try:
        lf = scan_vessel_states(data_dir, now - timedelta(seconds=max_age_s), now + timedelta(seconds=1))
        df = (_bbox_filter(lf.drop_nulls(["lat", "lon"]), bbox).collect()
              .unique(subset="mmsi", keep="last", maintain_order=True))
    except Exception:
        log.warning("live: vessel scan failed", exc_info=True)
        return LiveVesselPage(generated_at=now, items=[])
    ports = state.site_registry.list_ports()
    static = _static_lookup(data_dir)
    index = _vessel_index(data_dir)
    items: list[LiveVesselOut] = []
    for r in df.iter_rows(named=True):
        site = _nearest_site(ports, "locode", r["lat"], r["lon"])
        if port is not None and site != port:
            continue
        s = static.get(r["mmsi"]) or {}
        imo = normalize_imo(s.get("imo"))
        matches = match_vessel(index, r["mmsi"], imo)
        risk = None
        if matches:
            risk = "sanction" if any(m.risk_class == "sanction" for m in matches) else "shadow_fleet"
        items.append(LiveVesselOut(
            mmsi=r["mmsi"], imo=imo, name=s.get("name"), point=(r["lon"], r["lat"]),
            sog_kn=r["sog"], cog_deg=r["cog"], heading=r["heading"],
            nav_status=nav_status_label(r["nav_status"]), ship_type=ship_type_category(s.get("ship_type")),
            destination=s.get("destination"), seen_at=r["t"], port=site, watchlisted=bool(matches), risk=risk,
            source=r["source"] or "digitraffic"))
    items.sort(key=lambda i: i.mmsi)
    items.sort(key=lambda i: i.seen_at, reverse=True)
    return LiveVesselPage(generated_at=now, items=items[:LIVE_MAX_ITEMS])


# -- response cache --
_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple, tuple[float, BaseModel]] = {}


def clear_live_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _cached(kind: str, state, site: str | None, bbox: BBox | None, max_age_s: int, compute):
    key = (kind, str(state.settings.data_dir), state.site_registry.revision, site, bbox, max_age_s)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < LIVE_CACHE_TTL_S:
            return hit[1]
    page = compute()
    with _CACHE_LOCK:
        _CACHE.pop(key, None)
        while len(_CACHE) >= _CACHE_MAX_ENTRIES:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = (time.monotonic(), page)
    return page


def live_aircraft_cached(state, *, airfield: str | None, bbox: BBox | None, max_age_s: int) -> LiveAircraftPage:
    return _cached("aircraft", state, airfield, bbox, max_age_s,
                   lambda: live_aircraft(state, airfield=airfield, bbox=bbox, max_age_s=max_age_s))


def live_vessels_cached(state, *, port: str | None, bbox: BBox | None, max_age_s: int) -> LiveVesselPage:
    return _cached("vessels", state, port, bbox, max_age_s,
                   lambda: live_vessels(state, port=port, bbox=bbox, max_age_s=max_age_s))
