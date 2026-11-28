"""Background fetch of the facilities ring around a site added at runtime (T28b).

`RingFetcher.schedule(...)` only enqueues; one daemon worker thread fetches the ring (Overpass, shared
cache in data/facilities_raw/), merges it into data/facilities.parquet and updates facilities_meta.json.
Off unless installed (see `ring_fetch_extension`, wired by live_runner.main). Limit: do not run the
`build` CLI while the layer is adding sites (no cross-process lock).
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from collections import Counter
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Protocol

from seclayer.facilities import build as bld
from seclayer.facilities import overpass as op
from seclayer.facilities.model import KINDS, to_iso_z
from seclayer.facilities.normalise import haversine_m
from seclayer.facilities.store import META_NAME
from seclayer.models import utcnow

log = logging.getLogger("seclayer.facilities.ring")

ENV_SWITCH = "SECLAYER_FACILITIES_RING_FETCH"
THREAD_NAME = "seclayer-facilities-ring"


class RingFetcherLike(Protocol):
    def schedule(self, *, code: str, lat: float, lon: float) -> bool: ...

    def close(self, timeout: float = 3.0) -> None: ...


class RingFetcher:
    def __init__(
        self,
        data_dir: Path,
        *,
        ring_km: int = 50,
        client_factory: Callable[[], op.OverpassClient] | None = None,
        start_thread: bool = True,
        retry_delay_s: float = 600.0,
        queue_max: int = 25,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.ring_km = ring_km
        self._factory = client_factory
        self._start_thread = start_thread
        self.retry_delay_s = retry_delay_s
        self._now = now
        self._q: queue.Queue[tuple[str, float, float, int]] = queue.Queue(maxsize=queue_max)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pending: list[str] = []  # queued or running, in order
        self._timers: list[threading.Timer] = []
        self._thread: threading.Thread | None = None
        self._client: op.OverpassClient | None = None

    # ------------------------------------------------------------------ public

    @property
    def pending(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    def schedule(self, *, code: str, lat: float, lon: float) -> bool:
        return self._enqueue(code, lat, lon, 0)

    def run_pending(self) -> int:
        """Process every queued job synchronously (tests, start_thread=False). Returns jobs run."""
        n = 0
        while True:
            try:
                job = self._q.get_nowait()
            except queue.Empty:
                return n
            self._run_job(*job)
            n += 1

    def close(self, timeout: float = 3.0) -> None:
        self._stop.set()
        with self._lock:
            timers, self._timers = self._timers, []
        for t in timers:
            t.cancel()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    # ------------------------------------------------------------------ internals

    @property
    def parquet(self) -> Path:
        return self.data_dir / bld.PARQUET_NAME

    @property
    def meta_path(self) -> Path:
        return self.data_dir / META_NAME

    def _enqueue(self, code: str, lat: float, lon: float, attempt: int) -> bool:
        if self._stop.is_set():
            return False
        with self._lock:
            if code in self._pending:
                return True
            try:
                self._q.put_nowait((code, lat, lon, attempt))
            except queue.Full:
                log.warning("ring fetch queue full; %s not scheduled", code)
                return False
            self._pending.append(code)
            if self._start_thread and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._worker, name=THREAD_NAME, daemon=True)
                self._thread.start()
        return True

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            self._run_job(*job)

    def _make_client(self) -> op.OverpassClient:
        if self._factory is not None:
            return self._factory()
        if self._client is None:
            self._client = op.OverpassClient(cache_dir=self.data_dir / bld.RAW_DIR, sleep=self._stop.wait)
        return self._client

    def _run_job(self, code: str, lat: float, lon: float, attempt: int) -> None:
        region_id = f"ring:{code}:{self.ring_km}"
        try:
            try:
                self._fetch_and_merge(code, region_id, lat, lon)
            except Exception as exc:  # noqa: BLE001
                log.warning("ring fetch for %s failed: %s", code, exc)
                self._record_failure(region_id, code, lat, lon, str(exc))
                if attempt == 0 and not self._stop.is_set():
                    self._retry_later(code, lat, lon)
        finally:
            with self._lock:
                if code in self._pending:
                    self._pending.remove(code)

    def _retry_later(self, code: str, lat: float, lon: float) -> None:
        timer = threading.Timer(self.retry_delay_s, self._retry_fire, args=(code, lat, lon))
        timer.daemon = True
        with self._lock:
            self._timers.append(timer)
        timer.start()

    def _retry_fire(self, code: str, lat: float, lon: float) -> None:
        self._enqueue(code, lat, lon, 1)

    def _covered(self, meta: dict, lat: float, lon: float) -> bool:
        for r in meta.get("regions") or []:
            if r.get("kind") != "ring" or r.get("status") != "ok" or not r.get("centre"):
                continue
            try:
                clon, clat = r["centre"][0], r["centre"][1]
                rkm = float(r.get("radius_km") or self.ring_km)
            except (TypeError, ValueError, IndexError):
                continue
            if haversine_m(lon, lat, clon, clat) <= 0.5 * rkm * 1000:
                return True
        return False

    def _fetch_and_merge(self, code: str, region_id: str, lat: float, lon: float) -> None:
        if self._covered(bld._read_meta(self.meta_path), lat, lon):
            log.info("ring for %s already covered; skipped", code)
            return
        region = bld.Region(id=region_id, kind="ring", sites=[code], centre=(lon, lat), radius_km=self.ring_km)
        parts = bld.fetch_parts(self._make_client(), region, now=self._now)
        bad = [p for p in parts.values() if p.status != "ok"]
        if bad:
            raise op.OverpassError(f"ring {region_id}: {bad[0].kind}: {bad[0].error}")
        built_at = self._now()
        facilities = bld.normalise_parts(parts, built_at)
        fetched = [p.fetched_at for p in parts.values() if p.fetched_at]
        with bld._WRITE_LOCK:
            bld.merge_into(self.parquet, facilities, region_id, built_at)
            self._update_meta(region_id, code, lat, lon, fetched, built_at)

    def _entry(self, region_id: str, code: str, lat: float, lon: float) -> dict:
        return {"id": region_id, "kind": "ring", "sites": [code], "centre": [lon, lat], "radius_km": self.ring_km}

    def _update_meta(self, region_id: str, code: str, lat: float, lon: float,
                     fetched: list[datetime], at: datetime) -> None:
        meta = bld._read_meta(self.meta_path)
        rows = bld.read_rows(self.parquet)
        counts: dict[str, dict[str, int]] = {k: {} for k in KINDS}
        per_region: dict[str, Counter] = {}
        for f, regs in rows:
            c = f.country or "??"
            counts[f.kind][c] = counts[f.kind].get(c, 0) + 1
            for r in regs:
                per_region.setdefault(r, Counter())[f.kind] += 1
        entry = self._entry(region_id, code, lat, lon)
        entry.update(status="ok", fetched_at=to_iso_z(max(fetched)) if fetched else None, error=None,
                     counts={k: per_region.get(region_id, Counter()).get(k, 0) for k in KINDS})
        regions = [r for r in meta.get("regions") or [] if r.get("id") != region_id]
        for r in regions:
            if r.get("id") in per_region:
                r["counts"] = {k: per_region[r["id"]].get(k, 0) for k in KINDS}
        regions.append(entry)
        retrieved = max((f.source.retrieved_at for f, _ in rows), default=None)
        meta.update(schema=meta.get("schema", 1), regions=regions, counts=counts, total=len(rows),
                    retrieved_at=to_iso_z(retrieved) if retrieved else meta.get("retrieved_at"),
                    ring_km=meta.get("ring_km", self.ring_km))
        meta.setdefault("sources", bld.SOURCES)
        meta.setdefault("errors", [])
        bld.write_meta(self.meta_path, meta)

    def _record_failure(self, region_id: str, code: str, lat: float, lon: float, msg: str) -> None:
        msg = msg[:300]
        stamp = to_iso_z(self._now())
        try:
            with bld._WRITE_LOCK:
                meta = bld._read_meta(self.meta_path)
                regions = list(meta.get("regions") or [])
                old = next((r for r in regions if r.get("id") == region_id), None)
                if old is None or old.get("status") != "ok":
                    entry = self._entry(region_id, code, lat, lon)
                    entry.update(status="failed", fetched_at=None, error=msg, counts={k: 0 for k in KINDS})
                    regions = [r for r in regions if r.get("id") != region_id] + [entry]
                    meta["regions"] = regions
                err = {"region": region_id, "error": msg, "at": stamp}
                meta["last_error"] = err
                meta.setdefault("schema", 1)
                meta.setdefault("sources", bld.SOURCES)
                meta["errors"] = [*(meta.get("errors") or []), {"part": region_id, "error": msg, "at": stamp}][-50:]
                bld.write_meta(self.meta_path, meta)
        except Exception:  # noqa: BLE001
            log.exception("could not record ring fetch failure for %s", code)


def ring_fetch_extension(settings, environ=None):
    """API extension: install a RingFetcher on app.state unless SECLAYER_FACILITIES_RING_FETCH=0."""
    env = os.environ if environ is None else environ

    def extension(app) -> None:
        if env.get(ENV_SWITCH) == "0":
            log.info("runtime facilities ring fetch disabled by %s=0", ENV_SWITCH)
            app.state.ring_fetcher = None
            return
        fetcher = RingFetcher(settings.data_dir)
        app.state.ring_fetcher = fetcher

        @asynccontextmanager
        async def hook(_application):
            try:
                yield
            finally:
                import asyncio
                await asyncio.to_thread(fetcher.close)

        app.state.lifespan_hooks.append(hook)

    return extension
