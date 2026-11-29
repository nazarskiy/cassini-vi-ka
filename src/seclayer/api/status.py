"""Live status snapshot of monitored airfields and ports (REST, MCP and A2A share it)."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from pydantic import BaseModel

from seclayer.api.baseline_source import default_baseline_source
from seclayer.detectors.port_status import NOW_WINDOW, port_status
from seclayer.detectors.watchlist_vessel import haversine_nm_expr
from seclayer.filters import EventFilter
from seclayer.ingest.ais import aisstream as aisstream_status
from seclayer.ingest.ais import status as ais_status
from seclayer.ingest.ais.writer import read_static, scan_vessel_states
from seclayer.ingest.status import read_status as read_adsb_status
from seclayer.ingest.writer import scan_states
from seclayer.models import UtcDatetime, utcnow
from seclayer.watchlist.vessels import VESSEL_WATCHLIST_SCHEMA, load_vessel_watchlist

log = logging.getLogger(__name__)

STATUS_TTL_S = 10.0
_AIRCRAFT_WINDOW = timedelta(seconds=120)
_AIS_STALE = timedelta(minutes=5)
_AISSTREAM_STALE = timedelta(minutes=5)
_HAZARDS_STALE = timedelta(minutes=45)
_WEATHER_STALE = timedelta(minutes=30)


class FeedOut(BaseModel):
    name: str
    domain: Literal["air", "maritime", "hazard", "weather"]
    last_ok_at: UtcDatetime | None
    last_error: str | None


class SiteWeatherOut(BaseModel):
    assessment: Literal["benign", "marginal", "severe"]
    flight_category: str | None
    wind_kt: float | None
    visibility_m: float | None
    observed_at: UtcDatetime


class AirfieldStatusOut(BaseModel):
    icao: str
    name: str
    last_poll_at: UtcDatetime | None
    aircraft_now: int | None
    movements_last_hour: float | None
    expected_movements: float | None
    ratio: float | None
    baseline_status: Literal["ok", "no_baseline"]
    events_24h: int
    weather: SiteWeatherOut | None = None


class WatchedVesselOut(BaseModel):
    mmsi: str
    name: str | None
    risk: str | None


class PortStatusOut(BaseModel):
    locode: str
    name: str
    last_poll_at: UtcDatetime | None
    vessels_now: int
    underway: int
    at_anchor: int
    moored: int
    watchlisted_now: list[WatchedVesselOut]
    events_24h: int
    weather: SiteWeatherOut | None = None


class StatusOut(BaseModel):
    generated_at: UtcDatetime
    feeds: list[FeedOut]
    airfields: list[AirfieldStatusOut]
    ports: list[PortStatusOut]


def _adsb_feed(data_dir) -> FeedOut:
    st = read_adsb_status(data_dir)
    if st is None:
        return FeedOut(name="adsb", domain="air", last_ok_at=None, last_error="no status yet")
    err = "all providers in cooldown" if st.providers and all(p.state == "cooldown" for p in st.providers) else None
    return FeedOut(name="adsb", domain="air", last_ok_at=st.last_ingest_at, last_error=err)


def _ais_feed(data_dir, runner, now: datetime) -> FeedOut:
    st = ais_status.read_status(data_dir)
    if runner is not None and not getattr(getattr(runner, "config", None), "ais", True):
        ok = st.locations.last_ok_at if st else None
        stale = ok is None or now - ok > _AIS_STALE
        return FeedOut(name="digitraffic", domain="maritime", last_ok_at=ok,
                       last_error="ais ingest not running" if stale else None)
    if st is None:
        return FeedOut(name="digitraffic", domain="maritime", last_ok_at=None, last_error="no status yet")
    return FeedOut(name="digitraffic", domain="maritime", last_ok_at=st.locations.last_ok_at, last_error=st.last_error)


def _aisstream_feed(data_dir, runner, now: datetime) -> FeedOut | None:
    """Entry iff the runner has an AisStreamIngest; without a runner iff the status file exists."""
    st = aisstream_status.read_status(data_dir)
    if runner is not None:
        if getattr(runner, "aisstream", None) is None:
            return None
        if st is None:
            return FeedOut(name="aisstream", domain="maritime", last_ok_at=None, last_error="no status yet")
        stale = now - st.updated_at > _AISSTREAM_STALE
        return FeedOut(name="aisstream", domain="maritime", last_ok_at=st.last_ok_at,
                       last_error="aisstream not running" if stale else st.last_error)
    if st is None:
        return None
    return FeedOut(name="aisstream", domain="maritime", last_ok_at=st.last_ok_at, last_error=st.last_error)


def _hazards_feed(data_dir, state, now: datetime) -> FeedOut | None:
    """Feed row from data/hazards_meta.json; never raises. None when there is no meta and no runner."""
    runner = getattr(state, "hazards_runner", None)
    meta: dict = {}
    try:
        data = json.loads((Path(data_dir) / "hazards_meta.json").read_text("utf-8"))
        meta = data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        meta = {}
    sources = meta.get("sources") if isinstance(meta.get("sources"), dict) else {}
    if not meta:
        if runner is None:
            return None
        return FeedOut(name="hazards", domain="hazard", last_ok_at=None, last_error="no status yet")

    def parse(ts) -> datetime | None:
        try:
            return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            return None

    oks = [t for t in (parse(s.get("last_ok_at")) for s in sources.values() if isinstance(s, dict)) if t]
    errors = [f"{n}: {s.get('error') or 'failed'}" for n, s in sources.items()
              if isinstance(s, dict) and s.get("status") == "failed"]
    last_error = "; ".join(errors) or None
    fetched = parse(meta.get("fetched_at"))
    alive = bool(getattr(runner, "alive", False)) if runner is not None else False
    if (fetched is None or now - fetched > _HAZARDS_STALE) and not alive:
        last_error = "hazards fetch not running"
    return FeedOut(name="hazards", domain="hazard", last_ok_at=max(oks) if oks else None, last_error=last_error)


def _weather_feed(data_dir, state, now: datetime) -> FeedOut | None:
    """Feed row from data/weather_meta.json; never raises. None when there is no meta and no runner."""
    runner = getattr(state, "weather_runner", None)
    meta: dict = {}
    try:
        data = json.loads((Path(data_dir) / "weather_meta.json").read_text("utf-8"))
        meta = data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        meta = {}
    sources = meta.get("sources") if isinstance(meta.get("sources"), dict) else {}
    if not meta:
        if runner is None:
            return None
        return FeedOut(name="weather", domain="weather", last_ok_at=None, last_error="no status yet")

    def parse(ts) -> datetime | None:
        try:
            return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            return None

    oks = [t for t in (parse(s.get("last_ok_at")) for s in sources.values() if isinstance(s, dict)) if t]
    errors = [f"{n}: {s.get('error') or 'failed'}" for n, s in sources.items()
              if isinstance(s, dict) and s.get("status") == "failed"]
    last_error = "; ".join(errors) or None
    fetched = parse(meta.get("fetched_at"))
    alive = bool(getattr(runner, "alive", False)) if runner is not None else False
    if (fetched is None or now - fetched > _WEATHER_STALE) and not alive:
        last_error = "weather fetch not running"
    return FeedOut(name="weather", domain="weather", last_ok_at=max(oks) if oks else None, last_error=last_error)


def _site_weather(state) -> dict[str, SiteWeatherOut]:
    """Latest observation per site as SiteWeatherOut; {} when there is no store or data. Never raises."""
    try:
        store = getattr(state, "weather_store", None)
        if store is None:
            return {}
        store.reload_if_changed()
        return {r.site: SiteWeatherOut(assessment=r.assessment, flight_category=r.flight_category,
                                       wind_kt=r.wind_kt, visibility_m=r.visibility_m, observed_at=r.observed_at)
                for r in store.latest()}
    except Exception:  # noqa: BLE001
        log.debug("status: weather read failed", exc_info=True)
        return {}


def _aircraft_counts(data_dir, airfields, now: datetime) -> dict[str, int | None]:
    if not airfields:
        return {}
    try:
        df = (scan_states(data_dir, now - _AIRCRAFT_WINDOW, now + timedelta(seconds=1))
              .select("icao24", "lat", "lon").drop_nulls(["lat", "lon"]).collect())
        out: dict[str, int | None] = {}
        for a in airfields:
            z = df.filter(haversine_nm_expr(a.lat, a.lon) <= a.radius_nm)
            out[a.icao] = int(z["icao24"].n_unique()) if not z.is_empty() else 0
        return out
    except Exception:
        log.warning("status: aircraft scan failed", exc_info=True)
        return {a.icao: None for a in airfields}


def _baseline(state, icao: str, now: datetime) -> tuple[float | None, float | None, float | None, str]:
    none = (None, None, None, "no_baseline")
    try:
        source = state.baselines or default_baseline_source(state.settings.data_dir)
        if source is None:
            return none
        df = source.read(icao, "movements_per_hour", now - timedelta(hours=6), now)
        best = None
        for row in df.iter_rows(named=True):
            t = row["t"]
            t = t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)
            if t <= now and (best is None or t > best[0]):
                best = (t, row)
        if best is None:
            return none
        row = best[1]
        exp, ratio = row["expected"], row["ratio"]
        ok_ratio = not (exp is None or exp == 0 or ratio is None or math.isnan(ratio))
        return (round(float(row["observed"]), 1), round(float(exp), 1),
                round(float(ratio), 2) if ok_ratio else None, "ok")
    except Exception:
        log.debug("status: baseline read failed for %s", icao, exc_info=True)
        return none


def _port_rows(data_dir, ports, now: datetime):
    if not ports:
        return {}
    try:
        states = scan_vessel_states(data_dir, now - NOW_WINDOW - timedelta(minutes=1),
                                    now + timedelta(seconds=1)).collect()
        static = read_static(data_dir)
        try:
            watchlist = load_vessel_watchlist(data_dir)
        except Exception:
            watchlist = pl.DataFrame(schema=VESSEL_WATCHLIST_SCHEMA)
        return {p.locode: p.as_dict() for p in port_status(states, static, watchlist, ports, now)}
    except Exception:
        log.warning("status: vessel scan failed", exc_info=True)
        return {}


def build_status(state, now: datetime | None = None) -> StatusOut:
    """Snapshot of feeds, airfields and ports; never raises for missing or corrupt data files."""
    now = now or utcnow()
    data_dir = state.settings.data_dir
    registry = state.site_registry
    runner = getattr(state, "live_runner", None)
    airfields, ports = registry.list_airfields(), registry.list_ports()
    feeds = [_adsb_feed(data_dir), _ais_feed(data_dir, runner, now)]
    aisstream_feed = _aisstream_feed(data_dir, runner, now)
    if aisstream_feed is not None:
        feeds.append(aisstream_feed)
    hazards_feed = _hazards_feed(data_dir, state, now)
    if hazards_feed is not None:
        feeds.append(hazards_feed)
    weather_feed = _weather_feed(data_dir, state, now)
    if weather_feed is not None:
        feeds.append(weather_feed)
    weather = _site_weather(state)

    polls: dict = {}
    poll_fn = getattr(runner, "airfield_poll_status", None)
    if callable(poll_fn):
        try:
            polls = poll_fn() or {}
        except Exception:
            log.warning("status: airfield_poll_status failed", exc_info=True)
    counts = _aircraft_counts(data_dir, airfields, now)

    flt = EventFilter(since=now - timedelta(hours=24))
    store = state.event_store
    try:
        air_ev, sea_ev = store.count_by("subject_airfield", flt), store.count_by("subject_port", flt)
    except Exception:
        log.warning("status: event counts failed", exc_info=True)
        air_ev, sea_ev = {}, {}

    air_out = []
    for a in airfields:
        obs, exp, ratio, bstat = _baseline(state, a.icao, now)
        air_out.append(AirfieldStatusOut(
            icao=a.icao, name=a.name, last_poll_at=(polls.get(a.icao) or {}).get("last_poll_at"),
            aircraft_now=counts.get(a.icao), movements_last_hour=obs, expected_movements=exp, ratio=ratio,
            baseline_status=bstat, events_24h=air_ev.get(a.icao, 0), weather=weather.get(a.icao)))

    ais = ais_status.read_status(data_dir)
    ais_poll = ais.locations.last_ok_at if ais else None
    rows = _port_rows(data_dir, ports, now)
    port_out = []
    for p in ports:
        r = rows.get(p.locode, {})
        port_out.append(PortStatusOut(
            locode=p.locode, name=p.name, last_poll_at=ais_poll,
            vessels_now=r.get("vessels_now", 0), underway=r.get("underway", 0),
            at_anchor=r.get("at_anchor", 0), moored=r.get("moored", 0),
            watchlisted_now=[WatchedVesselOut(**w) for w in r.get("watchlisted_now", [])],
            events_24h=sea_ev.get(p.locode, 0), weather=weather.get(p.locode)))
    return StatusOut(generated_at=now, feeds=feeds, airfields=air_out, ports=port_out)


class StatusCache:
    """Single-flight TTL cache; a site registry change invalidates it immediately."""

    def __init__(self, ttl_s: float = STATUS_TTL_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl, self._clock = ttl_s, clock
        self._lock = threading.Lock()
        self._value: StatusOut | None = None
        self._at = 0.0
        self._rev: int | None = None

    def get(self, state) -> StatusOut:
        with self._lock:
            rev = state.site_registry.revision
            if (self._value is not None and self._rev == rev and self._clock() - self._at < self._ttl):
                return self._value
            value = build_status(state)
            self._value, self._at, self._rev = value, self._clock(), rev
            return value


_CACHE_LOCK = threading.Lock()


def get_status_cached(state) -> StatusOut:
    cache = getattr(state, "status_cache", None)
    if cache is None:
        with _CACHE_LOCK:
            cache = getattr(state, "status_cache", None)
            if cache is None:
                cache = state.status_cache = StatusCache()
    return cache.get(state)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _feed_text(f: FeedOut) -> str:
    last = _iso(f.last_ok_at) if f.last_ok_at else "never"
    if f.last_error:
        return f"{f.name} error: {f.last_error} (last ok {last})"
    if f.last_ok_at:
        return f"{f.name} ok (last {last})"
    return f"{f.name} no data"


def status_text(status: StatusOut) -> str:
    lines = [f"Status at {_iso(status.generated_at)}.",
             "Feeds: " + "; ".join(_feed_text(f) for f in status.feeds) + ".", "Airfields:"]
    for a in status.airfields:
        now_s = "aircraft count unavailable" if a.aircraft_now is None else f"{a.aircraft_now} aircraft now"
        if a.baseline_status == "ok":
            ratio = f" (x{a.ratio:g})" if a.ratio is not None else ""
            base = f"{a.movements_last_hour:g} movements last hour vs {a.expected_movements:g} expected{ratio}"
        else:
            base = "no baseline yet"
        lines.append(f"- {a.icao} {a.name or a.icao}: {now_s}, {base}, {a.events_24h} events in 24 h.")
    if not status.airfields:
        lines.append("- none monitored")
    lines.append("Ports:")
    for p in status.ports:
        w = ", ".join(f"{v.name or v.mmsi} (MMSI {v.mmsi}, {v.risk or 'unknown'})" for v in p.watchlisted_now) or "none"
        lines.append(f"- {p.locode} {p.name or p.locode}: {p.vessels_now} vessels now ({p.underway} underway, "
                     f"{p.at_anchor} at anchor, {p.moored} moored), watchlisted now: {w}, {p.events_24h} events in 24 h.")
    if not status.ports:
        lines.append("- none monitored")
    return "\n".join(lines)
