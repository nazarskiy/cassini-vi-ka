"""Live polling and detector lifecycle: ``python -m seclayer.live_runner``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import threading
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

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
from seclayer.ingest.live import build_points
from seclayer.ingest.poller import Clock, LivePoller, SystemClock
from seclayer.ingest.providers import ReadsbProvider, build_providers
from seclayer.ingest.settings import IngestSettings
from seclayer.store import EventStore
from seclayer.watchlist.build import load_watchlist, load_watchlist_meta

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LiveRunnerConfig:
    airfields: tuple[str, ...] = tuple(MONITORED)
    radius_nm: float = 40.0
    lookback: timedelta = timedelta(hours=6)
    interval_s: float | None = None
    demo_replay: str | None = None  # registration of the synthetic aircraft (XX-SYN01); None = off
    demo_replay_delay_s: float = 60.0
    demo_replay_every_s: float | None = None  # None = fire once per process start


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
                 *, providers: Sequence[ReadsbProvider] | None = None, clock: Clock | None = None) -> None:
        fields = tuple(str(x).upper() for x in config.airfields)
        if not fields or len(set(fields)) != len(fields) or any(x not in MONITORED for x in fields):
            raise ValueError("airfields must be a non-empty unique subset of MONITORED ICAOs")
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
        self._demo_due: float | None = None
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

    def start(self, app) -> None:
        if self._thread is not None:
            return
        self._app = app
        points = build_points(self.config.airfields, (), self.config.radius_nm)
        self._poller = LivePoller(points, self.providers, self.ingest_settings, self.settings.data_dir, clock=self.clock)
        try:
            self._watchlist = load_watchlist(self.settings.data_dir)
            self._watchlist_meta = load_watchlist_meta(self.settings.data_dir)
        except Exception as exc:
            log.error("live watchlist unavailable at %s/watchlist.parquet: %s", self.settings.data_dir, exc)
        self._thread = threading.Thread(target=self._run, name="seclayer-live-runner", daemon=False)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(30.0, self.ingest_settings.request_timeout_s * (len(self.providers) + 1) + 5))
            if thread.is_alive():
                log.error("live runner shutdown timed out; worker remains active")
                return
        self._thread = None

    def _run(self) -> None:
        assert self._poller is not None and self._app is not None
        poller = self._poller
        try:
            if self.config.demo_replay is not None:
                self._demo_due = poller.clock.monotonic() + self.config.demo_replay_delay_s
            while not self._stop.is_set():
                cycle_started = poller.clock.monotonic()
                self._cycle()
                self._maybe_demo_replay()
                if self._stop.is_set():
                    break
                wait = max(0.0, self.interval_s - (poller.clock.monotonic() - cycle_started))
                if self._demo_due is not None:  # wake in time for the demo event
                    wait = min(wait, max(0.0, self._demo_due - poller.clock.monotonic()))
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
        reports = poller.poll_once()
        intervals: dict[str, list[DataInterval]] = {key: [] for key in self.config.airfields}
        for report in reports:
            if report.provider is None or report.response_at is None or report.request_started_at is None:
                self._chain.pop(report.point, None)
                log.info("live poll %s failed/cooling down", report.point)
                continue
            prev = self._chain.get(report.point)
            # Treat samples as successful-response observations: continuity runs from the
            # prior completion to this request start, excluding time in flight.
            if prev is not None and report.request_started_at >= prev and (report.request_started_at - prev).total_seconds() <= 2 * self.interval_s:
                intervals[report.point].append((prev, report.request_started_at))
            self._chain[report.point] = report.response_at
            log.info("live poll %s succeeded provider=%s rows=%d", report.point, report.provider, report.rows_new)
        poller.flush()
        if not poller.last_flush_ok or poller.pending_rows:
            log.error("live detector cycle skipped: state flush failed or %d rows remain", poller.pending_rows)
            return
        self._detect(poller.clock.now(), intervals)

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
            report = run_window(states, now, store=adapter, data_dir=self.settings.data_dir,
                                airfields=self.config.airfields, lookback=self.config.lookback,
                                data_intervals=intervals or {}, evidence=self._app.state.evidence_store,
                                persist=True, run_id=self.process_run_id)
            for field, reason in report.skipped.items():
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m seclayer.live_runner")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--airfield", action="append", default=[])
    parser.add_argument("--radius-nm", type=float, default=40.0)
    parser.add_argument("--interval-s", type=float)
    parser.add_argument("--demo-replay", metavar="REG", help="demo only: emit the SYNTHETIC XX-SYN01 watchlist event in-process")
    parser.add_argument("--demo-replay-delay-s", type=float, default=60.0)
    parser.add_argument("--demo-replay-every-s", type=float)
    args = parser.parse_args(argv)
    settings = get_settings()
    update = {}
    if args.host: update["host"] = args.host
    if args.port: update["port"] = args.port
    if update: settings = settings.model_copy(update=update)
    ingest = IngestSettings()
    config = LiveRunnerConfig(tuple(args.airfield) if args.airfield else tuple(MONITORED), args.radius_nm, interval_s=args.interval_s,
                               demo_replay=args.demo_replay, demo_replay_delay_s=args.demo_replay_delay_s,
                               demo_replay_every_s=args.demo_replay_every_s)
    runner = LiveRunner(settings, ingest, config)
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
    app = create_app(settings, extensions=extensions)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
