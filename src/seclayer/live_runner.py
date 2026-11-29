"""Live polling and detector lifecycle: ``python -m seclayer.live_runner``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import threading
import uuid
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import polars as pl
import uvicorn

from seclayer.airfields import MONITORED
from seclayer.api.app import Extension, create_app
from seclayer.config import Settings, get_settings
from seclayer.detectors.airport_disruption import run_window
from seclayer.detectors.tracks import DataInterval
from seclayer.detectors.watchlist_flight import (
    SYNTHETIC_REGISTRATION,
    SYNTHETIC_RUN_PREFIX,
    run_detection,
    synthetic_replay_states,
    synthetic_watchlist,
)
from seclayer.detectors.watchlist_vessel import (
    SYNTHETIC_RUN_PREFIX as VESSEL_RUN_PREFIX,
)
from seclayer.detectors.watchlist_vessel import (
    run_detection as run_vessel_detection,
)
from seclayer.detectors.watchlist_vessel import (
    synthetic_vessel_replay_states,
    synthetic_vessel_static,
)
from seclayer.ingest.ais.settings import AisSettings
from seclayer.ingest.poller import Clock, LivePoller, SystemClock
from seclayer.ingest.providers import Point, ReadsbProvider, build_providers
from seclayer.ingest.settings import IngestSettings
from seclayer.ingest.ais.aisstream import AisStreamIngest, aisstream_enabled, resolve_api_key
from seclayer.live_maritime import MaritimeLoop
from seclayer.sites import (
    AIRFIELD_RADIUS_RANGE,
    SiteExists,
    SiteRegistry,
    SiteRegistryError,
    load_port_catalog,
    lookup_airfield,
)
from seclayer.store import EventStore
from seclayer.watchlist.build import load_watchlist, load_watchlist_meta
from seclayer.watchlist.vessels import synthetic_vessel_watchlist

log = logging.getLogger(__name__)

CHAIN_MARGIN_S = 5.0
_ICAO_RE = re.compile(r"^[A-Z]{4}$")
_LOCODE_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}$")


@dataclass(frozen=True)
class LiveRunnerConfig:
    airfields: tuple[str, ...] = ()  # seeds: ICAOs that must exist in the registry at startup
    radius_nm: float = 40.0  # radius used only for airfields this config adds to the registry
    lookback: timedelta = timedelta(hours=6)
    interval_s: float | None = None
    demo_replay: str | None = None  # registration of the synthetic aircraft (XX-SYN01); None = off
    demo_replay_delay_s: float = 60.0
    demo_replay_every_s: float | None = None  # None = fire once per process start
    ais: bool = False  # run the AIS thread + vessel detection (main() sets it to `not --no-ais`)
    vessel_lookback: timedelta = timedelta(hours=6)
    demo_replay_vessel: str | None = None  # port LOCODE for the synthetic vessel event; None = off


class _DispatchStore:
    """Capture the exact events newly committed during one detector call."""

    def __init__(self, store: EventStore) -> None:
        self.store = store
        self.new: list = []

    def query(self, *args, **kwargs):
        return self.store.query(*args, **kwargs)

    def append(self, events) -> int:
        self.new = self.store.append_new(events)
        return len(self.new)


class LiveRunner:
    def __init__(self, settings: Settings, ingest_settings: IngestSettings, config: LiveRunnerConfig,
                 *, providers: Sequence[ReadsbProvider] | None = None, clock: Clock | None = None,
                 registry: SiteRegistry | None = None, ais_settings: AisSettings | None = None,
                 ais_client: httpx.Client | None = None,
                 aisstream_factory: Callable[..., AisStreamIngest] | None = None) -> None:
        self._registry = registry if registry is not None else SiteRegistry.from_settings(settings)
        fields = tuple(str(x).upper() for x in config.airfields)
        if len(set(fields)) != len(fields):
            raise ValueError("duplicate airfield")
        for icao in fields:
            if not _ICAO_RE.match(icao) or (lookup_airfield(icao) is None and self._registry.get_airfield(icao) is None):
                raise ValueError(f"unknown airfield: {icao}")
        lo, hi = AIRFIELD_RADIUS_RANGE
        if not lo <= config.radius_nm <= hi:
            raise ValueError("radius_nm out of range")
        interval = config.interval_s if config.interval_s is not None else ingest_settings.interval_s
        if interval <= 0:
            raise ValueError("interval_s must be > 0")
        if config.lookback <= timedelta(0):
            raise ValueError("lookback must be positive")
        if config.demo_replay is not None:
            if config.demo_replay.upper() != SYNTHETIC_REGISTRATION:
                raise ValueError(f"demo_replay supports only {SYNTHETIC_REGISTRATION}")
            if config.demo_replay_delay_s < 0 or (config.demo_replay_every_s is not None and config.demo_replay_every_s <= 0):
                raise ValueError("demo replay delay must be >= 0 and repeat interval > 0")
            log.warning("DEMO REPLAY ENABLED: synthetic watchlist_flight event for %s (SYNTHETIC, not a real detection) "
                        "after %.0f s%s", SYNTHETIC_REGISTRATION, config.demo_replay_delay_s,
                        f", repeating every {config.demo_replay_every_s:.0f} s" if config.demo_replay_every_s else ", once")
        if config.vessel_lookback <= timedelta(0):
            raise ValueError("vessel_lookback must be positive")
        self._demo_vessel_port: str | None = None
        if config.demo_replay_vessel is not None:
            loc = config.demo_replay_vessel.strip().upper()
            if not _LOCODE_RE.match(loc) or (self._registry.get_port(loc) is None and loc not in load_port_catalog()):
                raise ValueError(f"unknown port: {loc}")
            if config.demo_replay_delay_s < 0 or (config.demo_replay_every_s is not None and config.demo_replay_every_s <= 0):
                raise ValueError("demo replay delay must be >= 0 and repeat interval > 0")
            self._demo_vessel_port = loc
            log.warning("DEMO REPLAY ENABLED: synthetic watchlist_vessel event for %s (SYNTHETIC, not a real detection) "
                        "after %.0f s%s", loc, config.demo_replay_delay_s,
                        f", repeating every {config.demo_replay_every_s:.0f} s" if config.demo_replay_every_s else ", once")
        self._demo_due: float | None = None
        self._demo_vessel_due: float | None = None
        self._ais_settings = ais_settings
        self._ais_client = ais_client
        self._maritime: MaritimeLoop | None = None
        self._aisstream_factory = aisstream_factory
        self.aisstream: AisStreamIngest | None = None
        self.settings, self.ingest_settings = settings, ingest_settings
        self.config = config
        self.interval_s = interval
        self.providers = list(providers) if providers is not None else build_providers(ingest_settings)
        if not self.providers:
            raise ValueError("at least one provider is required")
        self._stop = threading.Event()
        self.clock = clock or SystemClock(self._stop)
        self.process_run_id = f"live-{uuid.uuid4().hex}"
        self._thread: threading.Thread | None = None
        self._poller: LivePoller | None = None
        self._app = None
        self._chain: dict[str, datetime] = {}
        self._watchlist: pl.DataFrame | None = None
        self._watchlist_meta = None
        self._sites: dict = {}
        self._seen_rev: int | None = None
        self._status: dict[str, dict] = {}
        self._status_lock = threading.Lock()
        self._last_slow_warn = float("-inf")
        self._last_cycle_s = 0.0
        self._seed_registry(fields)

    @property
    def registry(self) -> SiteRegistry:
        return self._registry

    def _seed_registry(self, fields: Sequence[str]) -> None:
        for icao in fields:
            if self._registry.get_airfield(icao) is not None:
                continue
            try:
                self._registry.add_airfield(icao, radius_nm=self.config.radius_nm)
            except SiteExists:
                pass
            except SiteRegistryError as exc:
                log.warning("could not seed airfield %s into the registry: %s", icao, exc)

    def airfield_poll_status(self) -> dict[str, dict]:
        with self._status_lock:
            return {k: dict(v) for k, v in self._status.items()}

    def _sync_points(self) -> None:
        assert self._poller is not None
        rev = self._registry.revision  # read BEFORE listing
        if rev == self._seen_rev:
            return
        sites = self._registry.list_airfields()
        self._seen_rev = rev
        old = set(self._sites)
        self._sites = {s.icao: s for s in sites}
        points: list[Point] = []
        bad: set[str] = set()
        for s in sites:
            try:
                points.append(Point(s.icao, s.lat, s.lon, s.radius_nm))
            except ValueError:
                log.error("airfield %s has an invalid radius %s; skipped", s.icao, s.radius_nm)
                bad.add(s.icao)
        self._poller.set_points(points)
        for k in list(self._chain):
            if k not in self._sites:
                del self._chain[k]
        with self._status_lock:
            new_status: dict[str, dict] = {}
            for s in sites:
                entry = self._status.get(s.icao)
                if entry is None:
                    entry = {"radius_nm": s.radius_nm, "last_poll_at": None, "last_success_at": None,
                             "provider": None, "rows_new": None, "ok": None, "consecutive_failures": 0}
                    if s.icao in bad:
                        entry["ok"] = False
                else:
                    entry = dict(entry, radius_nm=s.radius_nm)
                new_status[s.icao] = entry
            self._status = new_status
        added, removed = sorted(set(self._sites) - old), sorted(old - set(self._sites))
        log.info("monitored airfields changed (revision %d): +%s -%s", rev, ",".join(added), ",".join(removed))
        if not sites:
            log.warning("no monitored airfields; airport_disruption idle")

    def start(self, app) -> None:
        if self._thread is not None:
            return
        self._app = app
        self._poller = LivePoller([], self.providers, self.ingest_settings, self.settings.data_dir, clock=self.clock)
        if getattr(app, "state", None) is not None:
            app.state.live_runner = self
        self._seen_rev = None
        self._sync_points()
        try:
            self._watchlist = load_watchlist(self.settings.data_dir)
            self._watchlist_meta = load_watchlist_meta(self.settings.data_dir)
        except Exception as exc:
            log.error("live watchlist unavailable at %s/watchlist.parquet: %s", self.settings.data_dir, exc)
        self._thread = threading.Thread(target=self._run, name="seclayer-live-runner", daemon=False)
        self._thread.start()
        if self.config.ais:
            try:
                ais_settings = self._ais_settings or AisSettings()
                self._maritime = MaritimeLoop(
                    app=app, registry=self._registry, data_dir=self.settings.data_dir, ais_settings=ais_settings,
                    stop=self._stop, clock=self.clock, run_id=self.process_run_id,
                    lookback=self.config.vessel_lookback, ais_client=self._ais_client)
                self._maritime.start()
            except Exception:
                log.exception("maritime loop failed to start; aircraft runner continues")
                self._maritime = None
            if aisstream_enabled():  # key in the process environment only; off without it
                try:
                    factory = self._aisstream_factory or (
                        lambda **kw: AisStreamIngest(api_key=resolve_api_key() or "", **kw))
                    self.aisstream = factory(registry=self._registry, data_dir=self.settings.data_dir,
                                             stop=self._stop)
                    self.aisstream.start()
                except Exception as exc:  # noqa: BLE001
                    log.error("aisstream failed to start (%s); continuing without it", type(exc).__name__)
                    self.aisstream = None

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(30.0, self.ingest_settings.request_timeout_s * (len(self.providers) + 1) + 5))
            if thread.is_alive():
                log.error("live runner shutdown timed out; worker remains active")
        maritime = self._maritime
        if maritime is not None:
            timeout = max(30.0, (self._ais_settings or AisSettings()).request_timeout_s + 5)
            if not maritime.join(timeout):
                log.error("AIS thread shutdown timed out")
            else:
                self._maritime = None
        aisstream = self.aisstream
        if aisstream is not None:
            if not aisstream.join(10.0):
                log.error("aisstream thread shutdown timed out")
            else:
                self.aisstream = None
        if thread is not None and not thread.is_alive():
            self._thread = None

    def _run(self) -> None:
        assert self._poller is not None and self._app is not None
        poller = self._poller
        try:
            if self.config.demo_replay is not None:
                self._demo_due = poller.clock.monotonic() + self.config.demo_replay_delay_s
            if self._demo_vessel_port is not None:
                self._demo_vessel_due = poller.clock.monotonic() + self.config.demo_replay_delay_s
            while not self._stop.is_set():
                cycle_started = poller.clock.monotonic()
                self._cycle()
                self._maybe_demo_replay()
                self._maybe_demo_vessel_replay()
                cycle_s = poller.clock.monotonic() - cycle_started
                if cycle_s > self.interval_s and poller.clock.monotonic() - self._last_slow_warn >= 60.0:
                    self._last_slow_warn = poller.clock.monotonic()
                    log.warning("live cycle took %.1f s for %d airfields, longer than interval_s=%.1f s; "
                                "cycles run back to back", cycle_s, len(self._sites), self.interval_s)
                if self._stop.is_set():
                    break
                wait = max(0.0, self.interval_s - (poller.clock.monotonic() - cycle_started))
                for due in (self._demo_due, self._demo_vessel_due):  # wake in time for a demo event
                    if due is not None:
                        wait = min(wait, max(0.0, due - poller.clock.monotonic()))
                poller.clock.sleep(wait)
            # Stop requested: flush buffered rows only; skip the final detection so shutdown stays fast.
            poller.flush()
        except Exception:
            log.exception("live runner worker failed")
        finally:
            if poller._own_client:
                poller.client.close()

    def _cycle(self) -> None:
        assert self._poller is not None
        poller = self._poller
        self._sync_points()
        t0 = poller.clock.monotonic()
        reports = poller.poll_once()
        cycle_s = poller.clock.monotonic() - t0
        tolerance_s = max(2 * self.interval_s, 2 * self._last_cycle_s + CHAIN_MARGIN_S)
        self._last_cycle_s = cycle_s
        intervals: dict[str, list[DataInterval]] = {key: [] for key in self._sites}
        for report in reports:
            if report.point not in self._sites:
                continue
            if report.provider is None or report.response_at is None or report.request_started_at is None:
                self._chain.pop(report.point, None)
                self._note_status(report.point, ok=False, at=poller.clock.now())
                log.info("live poll %s failed/cooling down", report.point)
                continue
            prev = self._chain.get(report.point)
            # Treat samples as successful-response observations: continuity runs from the
            # prior completion to this request start, excluding time in flight.
            if prev is not None and report.request_started_at >= prev and (report.request_started_at - prev).total_seconds() <= tolerance_s:
                intervals[report.point].append((prev, report.request_started_at))
            self._chain[report.point] = report.response_at
            self._note_status(report.point, ok=True, at=report.response_at, provider=report.provider, rows=report.rows_new)
            log.info("live poll %s succeeded provider=%s rows=%d", report.point, report.provider, report.rows_new)
        poller.flush()
        if not poller.last_flush_ok or poller.pending_rows:
            log.error("live detector cycle skipped: state flush failed or %d rows remain", poller.pending_rows)
            return
        self._detect(poller.clock.now(), intervals)

    def _note_status(self, icao: str, *, ok: bool, at: datetime, provider: str | None = None, rows: int | None = None) -> None:
        with self._status_lock:
            entry = self._status.get(icao)
            if entry is None:
                return
            entry["last_poll_at"] = at
            entry["ok"] = ok
            if ok:
                entry.update(last_success_at=at, provider=provider, rows_new=rows, consecutive_failures=0)
            else:
                entry["consecutive_failures"] += 1

    def _maybe_demo_replay(self) -> None:
        """Opt-in: emit the labelled synthetic watchlist event through the normal store + dispatch path."""
        if self._demo_due is None or self._poller is None or self._poller.clock.monotonic() < self._demo_due:
            return
        every = self.config.demo_replay_every_s
        self._demo_due = self._poller.clock.monotonic() + every if every else None
        assert self._app is not None
        now = self._poller.clock.now()
        adapter = _DispatchStore(self._app.state.event_store)
        try:
            # Fresh `now` each time gives fresh times; guard bypassed so repeats are not swallowed as continuations.
            report = run_detection(
                synthetic_replay_states(now), synthetic_watchlist(now), adapter,
                run_id=f"{SYNTHETIC_RUN_PREFIX}{now:%Y%m%dT%H%M%S}", evidence=self._app.state.evidence_store,
                detected_at=now, bypass_guard=True)
            self._app.state.dispatcher.dispatch(adapter.new)
            log.warning("demo replay: SYNTHETIC event(s) emitted=%d dispatched=%d", report.inserted, len(adapter.new))
        except Exception:
            log.exception("demo replay failed")

    def _maybe_demo_vessel_replay(self) -> None:
        """Opt-in: emit the labelled synthetic watchlist_vessel event through the normal store + dispatch path."""
        if self._demo_vessel_due is None or self._poller is None or self._poller.clock.monotonic() < self._demo_vessel_due:
            return
        every = self.config.demo_replay_every_s
        self._demo_vessel_due = self._poller.clock.monotonic() + every if every else None
        assert self._app is not None and self._demo_vessel_port is not None
        try:
            loc = self._demo_vessel_port
            port = self._registry.get_port(loc) or load_port_catalog()[loc]
            now = self._poller.clock.now()
            adapter = _DispatchStore(self._app.state.event_store)
            report = run_vessel_detection(
                synthetic_vessel_replay_states(now, port), synthetic_vessel_static(now),
                synthetic_vessel_watchlist(now), [port], adapter,
                run_id=f"{VESSEL_RUN_PREFIX}{now:%Y%m%dT%H%M%S}", evidence=self._app.state.evidence_store,
                detected_at=now, bypass_guard=True)
            self._app.state.dispatcher.dispatch(adapter.new)
            log.warning("demo replay: SYNTHETIC vessel event(s) emitted=%d dispatched=%d port=%s",
                        report.inserted, len(adapter.new), loc)
        except Exception:
            log.exception("demo vessel replay failed")

    def _detect(self, now: datetime, intervals: dict[str, list[DataInterval]] | None = None) -> None:
        assert self._app is not None
        start = now - self.config.lookback
        from seclayer.ingest.writer import scan_states

        states = scan_states(self.settings.data_dir, start, now).collect()
        if not states.is_empty():
            states = states.filter(pl.col("source").is_in([p.name for p in self.providers]))
        adapter = _DispatchStore(self._app.state.event_store)
        try:
            adapter.new.clear()
            report = None
            if self._sites:
                report = run_window(
                    states, now, store=adapter, data_dir=self.settings.data_dir,
                    airfields=list(self._sites), lookback=self.config.lookback,
                    data_intervals=intervals or {}, evidence=self._app.state.evidence_store,
                    persist=True, run_id=self.process_run_id,
                    airfield_objects={i: x.as_airfield() for i, x in self._sites.items()})
            for field, reason in (report.skipped.items() if report is not None else ()):
                log.info("airport disruption skipped %s: %s", field, reason)
            self._app.state.dispatcher.dispatch(adapter.new)
        except Exception:
            log.exception("airport disruption detector failed")
        if self._watchlist is None:
            return
        try:
            adapter.new.clear()
            run_detection(states, self._watchlist, adapter, run_id=self.process_run_id,
                          evidence=self._app.state.evidence_store, detected_at=now,
                          watchlist_meta=self._watchlist_meta)
            self._app.state.dispatcher.dispatch(adapter.new)
        except Exception:
            log.exception("watchlist detector failed")


def live_runner_extension(runner: LiveRunner) -> Extension:
    def extension(app) -> None:
        @asynccontextmanager
        async def hook(application):
            runner.start(application)
            try:
                yield
            finally:
                await asyncio.to_thread(runner.close)
        app.state.lifespan_hooks.append(hook)
    return extension


def _positive_float(text: str) -> float:
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not v > 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return v


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m seclayer.live_runner")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--airfield", action="append", default=[])
    parser.add_argument("--radius-nm", type=float, default=40.0)
    parser.add_argument("--interval-s", type=float)
    parser.add_argument("--demo-replay", metavar="REG", help="demo only: emit the SYNTHETIC XX-SYN01 watchlist event in-process")
    parser.add_argument("--demo-replay-delay-s", type=float, default=60.0)
    parser.add_argument("--demo-replay-every-s", type=float)
    parser.add_argument("--demo-replay-vessel", nargs="?", const="FIHEL", metavar="LOCODE",
                        help="demo only: emit a SYNTHETIC watchlist_vessel event at this port (default FIHEL)")
    parser.add_argument("--no-ais", action="store_true", help="do not run the AIS ingest + vessel detection thread")
    parser.add_argument("--no-hazards", action="store_true", help="do not run the 15-min hazard zones (EFFIS/GDACS/CEMS) fetch thread")
    parser.add_argument("--no-weather", action="store_true", help="do not run the 10-min weather fetch thread (METAR/Open-Meteo)")
    parser.add_argument("--vessel-lookback-h", type=_positive_float, default=6.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    update = {}
    if args.host: update["host"] = args.host
    if args.port: update["port"] = args.port
    if update: settings = settings.model_copy(update=update)
    ingest = IngestSettings()
    config = LiveRunnerConfig(tuple(args.airfield), args.radius_nm, interval_s=args.interval_s,
                               demo_replay=args.demo_replay, demo_replay_delay_s=args.demo_replay_delay_s,
                               demo_replay_every_s=args.demo_replay_every_s, ais=not args.no_ais,
                               vessel_lookback=timedelta(hours=args.vessel_lookback_h),
                               demo_replay_vessel=args.demo_replay_vessel)
    registry = SiteRegistry.from_settings(settings)
    runner = LiveRunner(settings, ingest, config, registry=registry)
    extensions: list[Extension] = []
    try:
        from seclayer.api.mcp_server import mount_mcp
        extensions.append(mount_mcp)
    except ImportError:
        log.info("MCP extension unavailable; starting REST and live runner")
    # Order matters: lifespan hooks enter in order, so A2A (T16b: watch registry loop binding) must come
    # before the runner thread starts, and on exit the runner closes first, then A2A, then dispatcher.close.
    from seclayer.a2a_agent.mount import mount_a2a
    extensions.append(mount_a2a)
    extensions.append(live_runner_extension(runner))
    from seclayer.facilities.ring_fetch import ring_fetch_extension
    extensions.append(ring_fetch_extension(settings))  # T28b; off with SECLAYER_FACILITIES_RING_FETCH=0
    if not args.no_hazards:
        from seclayer.hazards.runner import hazards_extension
        extensions.append(hazards_extension(settings))  # T35b; 15-min fetch thread, off with --no-hazards
    if not args.no_weather:
        from seclayer.weather.runner import weather_extension
        extensions.append(weather_extension(settings))  # T39; 10-min fetch thread, off with --no-weather
    app = create_app(settings, extensions=extensions, site_registry=registry)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
