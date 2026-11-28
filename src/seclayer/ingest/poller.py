"""Polling loop: fetch with fallback, normalize, dedupe, buffer, flush."""

from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from collections.abc import Sequence
from typing import Protocol

import httpx
import polars as pl

from seclayer.models import utcnow

from .normalize import normalize_aircraft
from .providers import (
    BadRequest,
    FetchResult,
    Forbidden,
    Point,
    RateLimited,
    ReadsbProvider,
    Unavailable,
    make_client,
)
from .settings import IngestSettings
from .status import IngestStatus, ProviderStatus, write_status
from .writer import write_states_atomic

log = logging.getLogger(__name__)

FORBIDDEN_COOLDOWN_S = 900
MAX_COOLDOWN_S = 21_600  # cap on any Retry-After or quota reset
BUFFER_CAP_ROWS = 500_000


class Clock(Protocol):
    def now(self) -> datetime: ...  # wall clock UTC
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """Real clock; sleep is interruptible when a stop event is given."""

    def __init__(self, stop: threading.Event | None = None) -> None:
        self._stop = stop or threading.Event()

    def now(self) -> datetime:
        return utcnow()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._stop.wait(seconds)


class Deduper:
    """Keeps a row only if it is at least min_dt_ms newer than the last kept row of that aircraft."""

    def __init__(self, min_dt_ms: int = 1000, evict_after_s: int = 3600) -> None:
        self._min_dt_ms = min_dt_ms
        self._evict_ms = evict_after_s * 1000
        self._last_t: dict[str, int] = {}

    def __len__(self) -> int:
        return len(self._last_t)

    def filter(self, df: pl.DataFrame) -> pl.DataFrame:
        """Rows that are new (sorted by icao24, t). Does not mutate the input."""
        if df.is_empty():
            return df
        df = df.sort("icao24", "t")
        icaos = df["icao24"].to_list()
        times = df["t"].dt.epoch("ms").to_list()
        horizon = max(times) - self._evict_ms
        self._last_t = {k: v for k, v in self._last_t.items() if v >= horizon}
        keep: list[bool] = []
        # sequential scan on purpose: each decision depends on the previous kept row
        for icao, t in zip(icaos, times, strict=True):
            last = self._last_t.get(icao)
            ok = last is None or t >= last + self._min_dt_ms
            if ok:
                self._last_t[icao] = t
            keep.append(ok)
        return df.filter(pl.Series(keep, dtype=pl.Boolean))


@dataclass
class PointReport:
    point: str
    provider: str | None  # None if every provider failed or was cooling down
    rows_in: int  # after normalize
    rows_new: int  # after dedupe
    request_started_at: datetime | None = None
    response_at: datetime | None = None


@dataclass
class _ProvState:
    cooldown_until: float = float("-inf")
    consecutive_failures: int = 0
    next_free: float = float("-inf")
    quota_remaining: int | None = None


class LivePoller:
    def __init__(
        self,
        points: list[Point] | tuple[Point, ...],
        providers: list[ReadsbProvider] | tuple[ReadsbProvider, ...],
        settings: IngestSettings,
        data_dir: Path,
        *,
        client: httpx.Client | None = None,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if not providers:
            raise ValueError("at least one provider is required")
        self.points = list(points)
        self.providers = list(providers)
        self.settings = settings
        self.data_dir = data_dir
        self.client = client or make_client(settings)
        self._own_client = client is None
        self.clock: Clock = clock or SystemClock()
        self.rng = rng or random.Random()
        self.deduper = Deduper(settings.dedupe_min_dt_ms)
        self._state = {p.name: _ProvState() for p in self.providers}
        self._buffer: list[pl.DataFrame] = []
        self._buffer_rows = 0
        self.polls_ok = 0
        self.polls_failed = 0
        self.last_ingest_at: datetime | None = None
        self.last_provider: str | None = None
        self.last_flush_ok = True
        self.pending_rows = 0
        self._serving: str | None = None
        self._last_burn_log = float("-inf")
        self._warn_if_slow()

    def set_points(self, points: Sequence[Point]) -> None:
        """Replace the polled points. Keeps provider cooldowns, deduper and buffer. Call only from the thread that calls poll_once."""
        self.points = list(points)
        self._warn_if_slow()

    def _warn_if_slow(self) -> None:
        if len(self.points) * self.providers[0].min_gap_s > self.settings.interval_s:
            log.warning(
                "%d points x %.1fs min gap exceeds interval_s=%.1f; cycles will run back to back",
                len(self.points), self.providers[0].min_gap_s, self.settings.interval_s,
            )

    # ---- cycle -------------------------------------------------------------
    def poll_once(self) -> list[PointReport]:
        reports: list[PointReport] = []
        for point in list(self.points):
            request_started_at = self.clock.now()
            result = self._fetch_with_fallback(point)
            if result is None:
                self.polls_failed += 1
                reports.append(PointReport(point.name, None, 0, 0, request_started_at, None))
                continue
            response_at = self.clock.now()
            df = normalize_aircraft(
                result.aircraft,
                now_ms=result.now_ms,
                source=result.provider,
                max_seen_pos_s=self.settings.max_seen_pos_s,
            )
            new = self.deduper.filter(df)
            if not new.is_empty():
                self._append(new)
            self.polls_ok += 1
            self.last_ingest_at = self.clock.now()
            self.last_provider = result.provider
            reports.append(PointReport(point.name, result.provider, df.height, new.height, request_started_at, response_at))
        return reports

    def _append(self, df: pl.DataFrame) -> None:
        self._buffer.append(df)
        self._buffer_rows += df.height
        if self._buffer_rows > BUFFER_CAP_ROWS:
            all_rows = pl.concat(self._buffer).sort("t").tail(BUFFER_CAP_ROWS)
            log.error("write buffer over %d rows, dropping the oldest", BUFFER_CAP_ROWS)
            self._buffer, self._buffer_rows = [all_rows], all_rows.height

    def flush(self) -> list[Path]:
        """Write the buffer, clear it on success, and always write the status file."""
        paths: list[Path] = []
        self.last_flush_ok = False
        if self._buffer:
            try:
                paths = write_states_atomic(pl.concat(self._buffer), self.data_dir, flush_at=self.clock.now())
                self._buffer, self._buffer_rows = [], 0
                self.last_flush_ok = True
            except Exception:
                log.exception("writing states failed; keeping %d rows for the next cycle", self._buffer_rows)
        else:
            self.last_flush_ok = True
        self.pending_rows = self._buffer_rows
        try:
            write_status(self.data_dir, self.status())
        except OSError:
            log.exception("writing status failed")
        return paths

    def status(self) -> IngestStatus:
        mono = self.clock.monotonic()
        return IngestStatus(
            updated_at=self.clock.now(),
            last_ingest_at=self.last_ingest_at,
            last_provider=self.last_provider,
            polls_ok=self.polls_ok,
            polls_failed=self.polls_failed,
            providers=[
                ProviderStatus(
                    name=p.name,
                    state="cooldown" if mono < self._state[p.name].cooldown_until else "ok",
                    quota_remaining=self._state[p.name].quota_remaining,
                )
                for p in self.providers
            ],
        )

    def run(self, *, max_polls: int | None = None, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        n = 0
        try:
            while not stop.is_set():
                t0 = self.clock.monotonic()
                self.poll_once()
                self.flush()
                n += 1
                if max_polls is not None and n >= max_polls:
                    break
                self.clock.sleep(max(0.0, self.settings.interval_s - (self.clock.monotonic() - t0)))
        finally:
            self.close()

    def close(self) -> None:
        self.flush()
        if self._own_client:
            self.client.close()

    # ---- provider selection ------------------------------------------------
    def _fetch_with_fallback(self, point: Point) -> FetchResult | None:
        s = self.settings
        last_failure: str | None = None
        for idx, prov in enumerate(self.providers):
            st = self._state[prov.name]
            if self.clock.monotonic() < st.cooldown_until:
                continue
            wait = st.next_free - self.clock.monotonic()
            if wait > 0:
                self.clock.sleep(wait)  # wait, never skip
            try:
                result = prov.fetch_point(point, self.client)
            except RateLimited as e:
                st.cooldown_until = self.clock.monotonic() + min(max(e.retry_after_s, 5), MAX_COOLDOWN_S)
                log.warning("%s rate limited, cooling down for %.0fs", prov.name, st.cooldown_until - self.clock.monotonic())
                last_failure = "RateLimited"
            except Forbidden as e:
                st.cooldown_until = self.clock.monotonic() + FORBIDDEN_COOLDOWN_S
                log.error("%s", e)
                last_failure = "Forbidden"
            except BadRequest as e:
                log.error("%s", e)
                last_failure = "BadRequest"
            except Unavailable as e:
                st.consecutive_failures += 1
                backoff = min(s.backoff_max_s, 2**st.consecutive_failures) * self.rng.uniform(0.8, 1.2)
                st.cooldown_until = self.clock.monotonic() + backoff
                log.warning("%s unavailable (%s), backing off %.1fs", prov.name, e, backoff)
                last_failure = "Unavailable"
            else:
                st.consecutive_failures = 0
                st.quota_remaining = result.quota.remaining if result.quota else None
                q = result.quota
                if q and q.remaining is not None and q.reset_s is not None and q.remaining <= s.quota_reserve:
                    st.cooldown_until = self.clock.monotonic() + min(q.reset_s, MAX_COOLDOWN_S)
                    log.warning("%s quota at %d, cooling down until reset", prov.name, q.remaining)
                self._note_served(prov.name, idx, last_failure)
                return result
            finally:
                st.next_free = self.clock.monotonic() + prov.min_gap_s
        return None

    def _note_served(self, name: str, idx: int, last_failure: str | None) -> None:
        if self._serving is not None and self._serving != name:
            if idx == 0:
                log.info("primary %s is serving again", name)
            else:
                log.info("fallback: %s %s, serving from %s", self.providers[0].name, last_failure or "unavailable", name)
        self._serving = name
        if idx > 0:
            mono = self.clock.monotonic()
            if mono - self._last_burn_log >= 60:
                self._last_burn_log = mono
                n = len(self.points)
                level = logging.WARNING if name == "adsb.lol" else logging.INFO
                log.log(
                    level,
                    "%s serving %d points: about %.1f requests/min, quota remaining %s",
                    name, n, n * 60 / self.settings.interval_s, self._state[name].quota_remaining,
                )
