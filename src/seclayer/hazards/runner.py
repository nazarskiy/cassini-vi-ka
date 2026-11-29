"""15-minute hazards fetch thread and the layer extension that installs it (T35b)."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from seclayer.hazards.fetch import FetchResult, run_fetch

log = logging.getLogger("seclayer.hazards.runner")

THREAD_NAME = "seclayer-hazards"
ENV_INTERVAL = "SECLAYER_HAZARDS_INTERVAL_S"


class HazardsRunner:
    def __init__(self, data_dir: Path, *, interval_s: float = 900.0, first_delay_s: float = 3.0,
                 fetch: Callable[[Path], FetchResult] = run_fetch, start_thread: bool = True) -> None:
        self.data_dir = Path(data_dir)
        self.interval_s = interval_s
        self.first_delay_s = first_delay_s
        self._fetch = fetch
        self._start_thread = start_thread
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if not self._start_thread or self.alive:
            return
        self._thread = threading.Thread(target=self._loop, name=THREAD_NAME, daemon=True)
        self._thread.start()

    def run_once(self) -> None:
        """One fetch; exceptions are logged, never raised."""
        try:
            res = self._fetch(self.data_dir)
            log.info("hazards fetch: %d records (%s)", res.total,
                     ", ".join(f"{n} {r.status}" for n, r in res.sources.items()))
        except Exception:  # noqa: BLE001
            log.exception("hazards fetch crashed")

    def _loop(self) -> None:
        if self._stop.wait(self.first_delay_s):
            return
        while not self._stop.is_set():
            self.run_once()
            if self._stop.wait(self.interval_s):
                return

    def close(self, timeout: float = 3.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)  # a running HTTP call is not interrupted; the thread is a daemon


def hazards_extension(settings, environ=None):
    """API extension: install a HazardsRunner as `app.state.hazards_runner`; closed on shutdown."""
    env = os.environ if environ is None else environ

    def extension(app) -> None:
        interval = 900.0
        raw = env.get(ENV_INTERVAL)
        if raw:
            try:
                interval = max(1.0, float(raw))
            except ValueError:
                log.warning("ignoring invalid %s=%r", ENV_INTERVAL, raw)
        runner = HazardsRunner(settings.data_dir, interval_s=interval)
        app.state.hazards_runner = runner

        @asynccontextmanager
        async def hook(_application):
            runner.start()
            try:
                yield
            finally:
                import asyncio
                await asyncio.to_thread(runner.close)

        app.state.lifespan_hooks.append(hook)

    return extension
