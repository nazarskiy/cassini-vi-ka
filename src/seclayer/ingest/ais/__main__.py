"""python -m seclayer.ingest.ais [--once] [--interval-s N] [--static-interval-s N] [--data-dir PATH] [--no-from]"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx

from seclayer.config import get_settings

from .poller import AisPoller
from .settings import AisSettings

# Test hook: when set, called with the settings and returns the httpx client the poller uses.
_client_factory: Callable[[AisSettings], httpx.Client] | None = None


def _positive(text: str) -> float:
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not v > 0 or v == float("inf"):
        raise argparse.ArgumentTypeError("must be positive")
    return v


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m seclayer.ingest.ais", description="Digitraffic AIS ingest")
    p.add_argument("--once", action="store_true", help="one static poll and one positions poll, then exit")
    p.add_argument("--interval-s", type=_positive, help="positions poll interval (default 60)")
    p.add_argument("--static-interval-s", type=_positive, help="vessel metadata poll interval (default 600)")
    p.add_argument("--data-dir", type=Path, help="default: SECLAYER_DATA_DIR")
    p.add_argument("--no-from", action="store_true", help="do not use the incremental `from` query")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)  # SystemExit(2) on bad arguments
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = AisSettings()
    if args.interval_s is not None:
        settings.positions_interval_s = args.interval_s
    if args.static_interval_s is not None:
        settings.static_interval_s = args.static_interval_s
    if args.no_from:
        settings.use_from = False
    data_dir = args.data_dir or get_settings().data_dir
    client = _client_factory(settings) if _client_factory else None
    poller = AisPoller(settings, Path(data_dir), client=client)
    old: dict[int, object] = {}
    try:
        if args.once:
            vessels = poller.poll_static()
            new = poller.poll_positions()
            st = poller.status()
            print(f"positions_new={new} vessels={vessels}")
            return 1 if (st.locations.failed or st.vessels.failed) else 0
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                old[sig] = signal.signal(sig, lambda *_: poller.stop.set())
        poller.run()
        return 0
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        poller.close()


if __name__ == "__main__":
    sys.exit(main())
