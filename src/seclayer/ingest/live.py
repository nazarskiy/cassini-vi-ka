"""CLI: python -m seclayer.ingest.live --airfield LKPR --radius-nm 40"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Sequence

from pydantic import ValidationError

from seclayer.airfields import MONITORED
from seclayer.config import get_settings

from .poller import LivePoller, SystemClock
from .providers import Point, build_providers, make_client
from .settings import IngestSettings

log = logging.getLogger("seclayer.ingest.live")


def build_points(airfields: Sequence[str], custom: Sequence[str], radius_nm: float) -> list[Point]:
    """Resolve --airfield and --point values to Points, de-duplicated by name. Raises ValueError."""
    points: dict[str, Point] = {}
    for icao in airfields:
        a = MONITORED.get(icao.upper())
        if a is None:
            raise ValueError(f"unknown airfield {icao!r}; known: {sorted(MONITORED)}")
        points.setdefault(a.icao, Point(a.icao, a.lat, a.lon, radius_nm))
    for spec in custom:
        parts = spec.split(":")
        if len(parts) != 3 or not parts[0]:
            raise ValueError(f"--point must look like NAME:LAT:LON, got {spec!r}")
        try:
            lat, lon = float(parts[1]), float(parts[2])
        except ValueError as e:
            raise ValueError(f"--point {spec!r}: lat and lon must be numbers") from e
        if abs(lat) > 90 or abs(lon) > 180:
            raise ValueError(f"--point {spec!r}: lat/lon out of range")
        points.setdefault(parts[0], Point(parts[0], lat, lon, radius_nm))
    if not points:
        raise ValueError("give at least one --airfield or --point")
    return list(points.values())


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m seclayer.ingest.live", description="Live ADS-B ingest")
    p.add_argument("--airfield", action="append", default=[], metavar="ICAO")
    p.add_argument("--point", action="append", default=[], metavar="NAME:LAT:LON")
    p.add_argument("--radius-nm", type=float, default=40.0)
    p.add_argument("--interval-s", type=float, default=None)
    p.add_argument("--once", action="store_true", help="one cycle, flush, exit")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2
    logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = IngestSettings()
        if args.interval_s is not None:
            settings = settings.model_copy(update={"interval_s": args.interval_s})
        if settings.interval_s <= 0:
            raise ValueError("interval_s must be > 0")
        points = build_points(args.airfield, args.point, args.radius_nm)
        providers = build_providers(settings)
    except (ValueError, ValidationError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    log.info(
        "providers: %s; adsb.lol key %s; points: %s",
        ",".join(p.name for p in providers),
        "set" if settings.adsblol_api_key else "not set",
        ",".join(p.name for p in points),
    )
    stop = threading.Event()
    poller = LivePoller(
        points, providers, settings, get_settings().data_dir,
        client=make_client(settings), clock=SystemClock(stop),
    )
    old: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            old[sig] = signal.signal(sig, lambda *_: stop.set())
    try:
        poller.run(max_polls=1 if args.once else None, stop=stop)
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)
        poller.client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
