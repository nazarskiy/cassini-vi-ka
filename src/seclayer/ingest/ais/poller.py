"""AIS poller: positions (incremental `from`) and vessel metadata from Digitraffic Marine."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import httpx
import polars as pl

from seclayer.ingest.poller import Clock, SystemClock

from .client import AisHttpError, DigitrafficClient, make_client
from .normalize import normalize_locations, normalize_vessels
from .settings import AisSettings
from .status import AisStatus, EndpointStatus, write_status
from .writer import merge_static, read_static, write_positions_atomic, write_static_atomic

log = logging.getLogger(__name__)
EVICT_AFTER_US = 3600 * 1_000_000


@dataclass
class _Endpoint:
    interval_s: float
    failures: int = 0
    next_due: float = 0.0  # monotonic; 0 = due at the first tick
    last_ok_at: object = None
    last_error: str | None = None
    last_error_at: object = None
    ok: int = 0
    failed: int = 0
    rows_new: int = 0


class AisPoller:
    """Single-threaded poll loop; only status() may be called from other threads.

    Only one process may write a given data dir (static.parquet is single-writer, last writer wins).
    An in-flight HTTP request can delay stop by up to request_timeout_s. Reports that reach Digitraffic more than
    from_overlap_s after their own time can be missed when `from` is used.
    """

    def __init__(
        self,
        settings: AisSettings,
        data_dir: Path,
        *,
        client: httpx.Client | None = None,
        clock: Clock | None = None,
        stop: threading.Event | None = None,
    ) -> None:
        self.settings = settings
        self.data_dir = Path(data_dir)
        self.stop = stop or threading.Event()
        self._clock: Clock = clock or SystemClock(self.stop)
        self._owns_client = client is None
        self._http = client or make_client(settings)
        self._client = DigitrafficClient(self._http, settings)
        self._lock = threading.Lock()
        self._pos = _Endpoint(settings.positions_interval_s)
        self._ves = _Endpoint(settings.static_interval_s)
        self._last_t: dict[str, int] = {}
        self._max_t_ms: int | None = None
        self._rows_new_total = 0
        self._static = read_static(self.data_dir)
        self._first_positions = True

    # -- status -------------------------------------------------------------------------------------------------
    def _ep_status(self, e: _Endpoint) -> EndpointStatus:
        return EndpointStatus(
            last_ok_at=e.last_ok_at,
            last_error=e.last_error,
            last_error_at=e.last_error_at,
            ok=e.ok,
            failed=e.failed,
            rows_new=e.rows_new,
        )

    def status(self) -> AisStatus:
        with self._lock:
            return AisStatus(
                updated_at=self._clock.now(),
                locations=self._ep_status(self._pos),
                vessels=self._ep_status(self._ves),
                rows_new_total=self._rows_new_total,
                vessels_known=self._static.height,
            )

    def _persist_status(self) -> None:
        try:
            write_status(self.data_dir, self.status())
        except Exception:
            log.exception("could not write AIS status file")

    def _delay_after_failure(self, e: _Endpoint, exc: Exception) -> float:
        s = self.settings
        delay = max(e.interval_s, min(s.backoff_max_s, e.interval_s * 2 ** (e.failures - 1)))
        ra = exc.retry_after_s if isinstance(exc, AisHttpError) else None
        if ra is not None:
            delay = max(delay, min(ra, s.retry_after_cap_s))
        return delay

    def _fail(self, e: _Endpoint, name: str, exc: Exception) -> None:
        if isinstance(exc, AisHttpError):
            log.warning("AIS %s poll failed: %s", name, exc)
        else:
            log.exception("AIS %s poll failed unexpectedly", name)
        with self._lock:
            e.failures += 1
            e.failed += 1
            e.last_error = str(exc) or type(exc).__name__
            e.last_error_at = self._clock.now()
            e.next_due = self._clock.monotonic() + self._delay_after_failure(e, exc)

    # -- polls --------------------------------------------------------------------------------------------------
    def poll_positions(self) -> int:
        s = self.settings
        rows_new = 0
        try:
            from_ms = None
            if s.use_from and not self._first_positions and self._max_t_ms is not None:
                now_ms = int(self._clock.now().timestamp() * 1000)
                from_ms = int(min(self._max_t_ms, now_ms) - s.from_overlap_s * 1000)
            payload, _ = self._client.fetch_locations(from_ms)
            retrieved_at = self._clock.now()
            df, stats = normalize_locations(payload, retrieved_at)
            if stats.dropped:
                log.info("AIS locations: dropped %d of %d features", stats.dropped, stats.rows_in)
            if not df.is_empty():
                t_us = df["t"].dt.epoch("us").to_list()
                keep = [t > self._last_t.get(m, -1) for m, t in zip(df["mmsi"].to_list(), t_us, strict=True)]
                df = df.filter(pl.Series(keep, dtype=pl.Boolean))
            if not df.is_empty():
                write_positions_atomic(df, self.data_dir, flush_at=retrieved_at)
            rows_new = df.height
            with self._lock:  # commit only after the write succeeded
                for m, t in zip(df["mmsi"].to_list(), df["t"].dt.epoch("us").to_list(), strict=True):
                    self._last_t[m] = t
                if rows_new:
                    newest = max(df["t"].dt.epoch("us").to_list()) // 1000
                    self._max_t_ms = newest if self._max_t_ms is None else max(self._max_t_ms, newest)
                if self._last_t:
                    cutoff = max(self._last_t.values()) - EVICT_AFTER_US
                    self._last_t = {m: t for m, t in self._last_t.items() if t >= cutoff}
                self._first_positions = False
                self._rows_new_total += rows_new
                e = self._pos
                e.rows_new, e.ok, e.failures = rows_new, e.ok + 1, 0
                e.last_ok_at, e.last_error = self._clock.now(), None
                e.next_due = self._clock.monotonic() + e.interval_s
        except Exception as exc:
            self._fail(self._pos, "positions", exc)
            rows_new = 0
        self._persist_status()
        return rows_new

    def poll_static(self) -> int:
        n = 0
        try:
            payload, _ = self._client.fetch_vessels()
            new, stats = normalize_vessels(payload)
            if stats.dropped:
                log.info("AIS vessels: dropped %d of %d entries", stats.dropped, stats.rows_in)
            merged = merge_static(self._static, new)
            write_static_atomic(merged, self.data_dir)
            n = merged.height
            with self._lock:
                self._static = merged
                e = self._ves
                e.rows_new, e.ok, e.failures = n, e.ok + 1, 0
                e.last_ok_at, e.last_error = self._clock.now(), None
                e.next_due = self._clock.monotonic() + e.interval_s
        except Exception as exc:
            self._fail(self._ves, "vessels", exc)
            n = self._static.height
        self._persist_status()
        return n

    # -- loop ---------------------------------------------------------------------------------------------------
    def tick(self) -> None:
        if self._clock.monotonic() >= self._ves.next_due:
            self.poll_static()
        if not self.stop.is_set() and self._clock.monotonic() >= self._pos.next_due:
            self.poll_positions()

    def run(self, *, max_ticks: int | None = None) -> None:
        """Poll until stop is set or max_ticks ticks ran. Does not close the client (call close())."""
        ticks = 0
        try:
            while not self.stop.is_set():
                self.tick()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                delay = max(0.5, min(self._pos.next_due, self._ves.next_due) - self._clock.monotonic())
                self._clock.sleep(delay)
        finally:
            self._persist_status()

    def close(self) -> None:
        if self._owns_client:
            self._http.close()
