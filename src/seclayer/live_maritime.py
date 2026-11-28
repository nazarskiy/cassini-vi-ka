"""Maritime loop inside the layer process: AIS ingest + `watchlist_vessel` detection (T24a)."""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl

from seclayer.detectors.watchlist_vessel import NM_PER_DEG, run_detection
from seclayer.ingest.ais.normalize import POSITION_SCHEMA, empty_positions
from seclayer.ingest.ais.poller import AisPoller
from seclayer.ingest.ais.settings import AisSettings
from seclayer.ingest.ais.writer import _hour_dir, read_static
from seclayer.ingest.poller import Clock
from seclayer.sites import SiteRegistry
from seclayer.watchlist.vessels import load_vessel_watchlist, load_vessel_watchlist_meta, vessel_watchlist_path

log = logging.getLogger(__name__)

SLOW_DETECT_S = 20.0
Box = tuple[float, float, float, float]  # lat_lo, lat_hi, lon_lo, lon_hi


def port_boxes(ports) -> list[Box]:
    """Padded bounding box per port (radius plus 5 percent plus 0.01 degree); a coarse pre-filter only."""
    out: list[Box] = []
    for p in ports:
        dlat = 1.05 * p.radius_nm / NM_PER_DEG + 0.01
        dlon = dlat / max(math.cos(math.radians(p.lat)), 0.05)
        out.append((p.lat - dlat, p.lat + dlat, p.lon - dlon, p.lon + dlon))
    return out


def _scan_candidates(data_dir: Path, start: datetime, end: datetime, mmsis: list[str],
                     boxes: list[Box]) -> pl.LazyFrame:
    """Same rows as `scan_vessel_states` restricted to candidate MMSIs inside any port box.

    The row filter is applied BEFORE unique/sort, so the dedupe and sort only touch a handful of rows.
    """
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    files: list[Path] = []
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour < end:
        d = _hour_dir(data_dir, hour)
        if d.is_dir():
            files.extend(p for p in sorted(d.glob("*.parquet")) if not p.name.startswith("."))
        hour += timedelta(hours=1)
    if not files or not mmsis or not boxes:
        return empty_positions().lazy()
    in_box = pl.any_horizontal(
        [(pl.col("lat") >= a) & (pl.col("lat") <= b) & (pl.col("lon") >= c) & (pl.col("lon") <= d)
         for a, b, c, d in boxes])
    return (
        pl.scan_parquet(files, schema=POSITION_SCHEMA)
        .filter((pl.col("t") >= start) & (pl.col("t") < end) & pl.col("mmsi").is_in(mmsis) & in_box)
        .unique(subset=["mmsi", "t"], keep="first", maintain_order=True)
        .sort("mmsi", "t")
    )


def candidate_mmsis(watchlist: pl.DataFrame, static: pl.DataFrame) -> list[str]:
    out = set(watchlist["mmsi"].drop_nulls().to_list())
    imos = watchlist["imo"].drop_nulls().to_list()
    if imos and not static.is_empty():
        out |= set(static.filter(pl.col("imo").is_in(imos))["mmsi"].to_list())
    return sorted(out)


class MaritimeLoop:
    def __init__(self, *, app, registry: SiteRegistry, data_dir: Path, ais_settings: AisSettings,
                 stop: threading.Event, clock: Clock, run_id: str,
                 lookback: timedelta = timedelta(hours=6), ais_client: httpx.Client | None = None,
                 tick_sleep_s: float = 1.0) -> None:
        if lookback <= timedelta(0):
            raise ValueError("lookback must be positive")
        self.app, self.registry, self.data_dir = app, registry, Path(data_dir)
        self.stop, self.clock, self.run_id = stop, clock, run_id
        self.lookback, self.tick_sleep_s = lookback, tick_sleep_s
        self.poller = AisPoller(ais_settings, self.data_dir, client=ais_client, clock=clock, stop=stop)
        self._thread: threading.Thread | None = None
        self._watchlist: pl.DataFrame | None = None
        self._watchlist_meta = None
        self._watchlist_mtime: int | None = None
        self._missing_logged = False
        self._bad_mtime: int | None = None
        self._ports_empty: bool | None = None

    @property
    def watchlist_loaded(self) -> bool:
        return self._watchlist is not None

    # -- thread -----------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="seclayer-ais", daemon=False)
        self._thread.start()

    def join(self, timeout: float) -> bool:
        t = self._thread
        if t is None:
            return True
        t.join(timeout)
        return not t.is_alive()

    def _run(self) -> None:
        try:
            while not self.stop.is_set():
                try:
                    self.step()
                except Exception:
                    log.exception("maritime loop step failed")
                    self.clock.sleep(5.0)
                else:
                    self.clock.sleep(self.tick_sleep_s)
        finally:
            self.poller.close()

    # -- one iteration ------------------------------------------------------------------------------------------
    def step(self) -> bool:
        before = self.poller.status().locations.ok
        self.poller.tick()
        if self.stop.is_set():
            return False
        if self.poller.status().locations.ok == before:
            return False
        self._detect()
        return True

    def _refresh_watchlist(self) -> bool:
        """True when a watchlist is available. Reloads when the file's mtime changed."""
        path = vessel_watchlist_path(self.data_dir)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            self._watchlist, self._watchlist_mtime = None, None
            if not self._missing_logged:
                log.error("vessel watchlist missing at %s; vessel detection off (AIS ingest continues)", path)
                self._missing_logged = True
            return False
        self._missing_logged = False
        if self._watchlist is not None and mtime == self._watchlist_mtime:
            return True
        if mtime == self._bad_mtime:
            return self._watchlist is not None
        try:
            wl = load_vessel_watchlist(self.data_dir)
            meta = load_vessel_watchlist_meta(self.data_dir)
        except Exception as exc:
            self._bad_mtime = mtime
            log.error("vessel watchlist at %s unreadable (%s); %s", path, exc,
                      "keeping the previous list" if self._watchlist is not None else "detection off")
            return self._watchlist is not None
        self._watchlist, self._watchlist_meta, self._watchlist_mtime, self._bad_mtime = wl, meta, mtime, None
        log.info("vessel watchlist reloaded: %d rows", wl.height)
        return True

    def _detect(self) -> None:
        try:
            self._detect_inner()
        except Exception:
            log.exception("vessel detector failed")

    def _detect_inner(self) -> None:
        t0 = time.monotonic()
        now = self.clock.now()
        ports = self.registry.list_ports()
        empty = not ports
        if empty != self._ports_empty:
            self._ports_empty = empty
            if empty:
                log.info("no monitored ports; vessel detection idle")
        if empty:
            return
        if not self._refresh_watchlist():
            return
        watchlist = self._watchlist
        assert watchlist is not None
        static = read_static(self.data_dir)
        mmsis = candidate_mmsis(watchlist, static)
        if not mmsis:
            return
        states = _scan_candidates(self.data_dir, now - self.lookback, now + timedelta(seconds=1), mmsis,
                                  port_boxes(ports)).collect()
        from seclayer.live_runner import _DispatchStore

        adapter = _DispatchStore(self.app.state.event_store)
        report = run_detection(states, static, watchlist, ports, adapter, run_id=self.run_id,
                               evidence=self.app.state.evidence_store, detected_at=now,
                               watchlist_meta=self._watchlist_meta)
        self.app.state.dispatcher.dispatch(adapter.new)
        dur = time.monotonic() - t0
        log.info("vessel detection: ports=%d candidates=%d inserted=%d suppressed=%d in %.1f s",
                 len(ports), report.candidates, report.inserted, report.suppressed_by_guard, dur)
        if dur > SLOW_DETECT_S:
            log.warning("vessel detection took %.1f s (lookback scan too heavy)", dur)
