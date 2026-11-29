"""Fetch orchestration and CLI for weather (T39): `python -m seclayer.weather fetch|backfill|stats`.

Each source fails soft: a failing source is marked `failed` in the meta and never blocks the others. The
Parquet and the meta file are written atomically. The layer never calls the sources on a request path.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from seclayer.config import get_settings
from seclayer.facilities.overpass import atomic_write_bytes
from seclayer.hazards.http import HttpClient
from seclayer.models import utcnow
from seclayer.sites import SiteRegistry
from seclayer.store import MAX_LIMIT, EventStore
from seclayer.weather.metar import fetch_metars
from seclayer.weather.model import WeatherRecord, to_iso_z
from seclayer.weather.openmeteo import fetch_archive, fetch_current
from seclayer.weather.store import META_NAME, PARQUET_NAME, WeatherStore, read_records, write_records

log = logging.getLogger("seclayer.weather.fetch")

SOURCES = ("metar", "openmeteo", "era5")
SitesFn = Callable[[], tuple[list, list]]
ERA5_LAG = timedelta(days=5)
EVENT_PAD = timedelta(hours=3)
CHUNK_DAYS = 31


@dataclass
class SourceResult:
    name: str
    status: Literal["ok", "failed", "skipped"]
    records: list[WeatherRecord] = field(default_factory=list)
    error: str | None = None


@dataclass
class FetchResult:
    total: int
    sources: dict[str, SourceResult]


def _iso(dt: datetime) -> str:
    return to_iso_z(dt.replace(microsecond=0))


def _read_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _point(site) -> tuple[float, float]:
    p = getattr(site, "point", None)
    return (float(p[0]), float(p[1])) if p is not None else (float(site.lon), float(site.lat))


def _write_meta(data_dir: Path, stamp: datetime, results: dict[str, SourceResult]) -> int:
    """Update weather_meta.json for the sources in `results`; others are carried over. Returns rows in file."""
    meta_path = data_dir / META_NAME
    old = _read_meta(meta_path)
    old_sources = old.get("sources") if isinstance(old.get("sources"), dict) else {}
    total = len(read_records(data_dir / PARQUET_NAME))
    sources: dict[str, dict] = {}
    for name in SOURCES:
        prev = old_sources.get(name) if isinstance(old_sources.get(name), dict) else None
        res = results.get(name)
        if res is None:
            sources[name] = prev or {"status": "skipped", "last_ok_at": None, "records": 0, "error": None}
            continue
        last_ok = _iso(stamp) if res.status == "ok" else (prev or {}).get("last_ok_at")
        sources[name] = {"status": res.status, "last_ok_at": last_ok,
                         "records": len(res.records) if res.status == "ok" else 0, "error": res.error}
    meta = {"schema": 1, "fetched_at": _iso(stamp), "records_total": total, "sources": sources}
    atomic_write_bytes(meta_path, (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return total


def run_fetch(data_dir: Path, sites: SitesFn, *, http: HttpClient | None = None,
              now: Callable[[], datetime] = utcnow) -> FetchResult:
    data_dir = Path(data_dir)
    http = http or HttpClient()
    started = now()
    airfields, ports = sites()
    results: dict[str, SourceResult] = {"metar": SourceResult("metar", "skipped"),
                                        "openmeteo": SourceResult("openmeteo", "skipped")}
    if not airfields and not ports:
        total = _write_meta(data_dir, started, results)
        return FetchResult(total=total, sources=results)

    af_points = {a.icao.upper(): _point(a) for a in airfields}
    got: dict[str, WeatherRecord] = {}
    if af_points:
        try:
            got = fetch_metars(http, list(af_points), started, points=af_points)
            results["metar"] = SourceResult("metar", "ok", list(got.values()))
        except Exception as exc:  # noqa: BLE001
            log.warning("weather: METAR failed: %s", exc)
            results["metar"] = SourceResult("metar", "failed", error=str(exc)[:300])
    missing = [(k, "airfield", p) for k, p in af_points.items() if k not in got]
    om_sites = missing + [(p.locode.upper(), "port", _point(p)) for p in ports]
    if om_sites:
        try:
            recs = fetch_current(http, om_sites, started)
            if recs:
                results["openmeteo"] = SourceResult("openmeteo", "ok", list(recs.values()))
            else:
                results["openmeteo"] = SourceResult("openmeteo", "failed", error="no site could be parsed")
        except Exception as exc:  # noqa: BLE001
            log.warning("weather: Open-Meteo failed: %s", exc)
            results["openmeteo"] = SourceResult("openmeteo", "failed", error=str(exc)[:300])

    fresh = [r for res in results.values() if res.status == "ok" for r in res.records]
    if fresh:
        write_records(data_dir / PARQUET_NAME, fresh, now=now)
    total = _write_meta(data_dir, started, results)
    return FetchResult(total=total, sources=results)


def _all_events(events: EventStore) -> list:
    out, cursor = [], None
    while True:
        page = events.query(None, MAX_LIMIT, cursor)
        out.extend(page.items)
        if not page.next_cursor:
            return out
        cursor = page.next_cursor


def run_backfill(data_dir: Path, sites: SitesFn, *, http: HttpClient | None = None,
                 now: Callable[[], datetime] = utcnow, events: EventStore | None = None) -> FetchResult:
    """ERA5 hourly rows for the window of every stored event (± 3 h) at its airfield or port."""
    data_dir = Path(data_dir)
    http = http or HttpClient()
    started = now()
    events = events if events is not None else EventStore(data_dir / "events")
    airfields, ports = sites()
    known = {a.icao.upper(): ("airfield", _point(a)) for a in airfields}
    known.update({p.locode.upper(): ("port", _point(p)) for p in ports})

    windows: dict[str, list[tuple[datetime, datetime]]] = {}
    n_events = 0
    for ev in _all_events(events):
        site = ev.subject.airfield or ev.subject.port
        if not site:
            continue
        n_events += 1
        windows.setdefault(site.upper(), []).append((ev.time.start - EVENT_PAD, ev.time.end + EVENT_PAD))
    print(f"{n_events} events", file=sys.stderr)

    last_day = (started - ERA5_LAG).date()
    records: list[WeatherRecord] = []
    errors: list[str] = []
    attempted = 0
    for site, wins in sorted(windows.items()):
        if site not in known:
            log.info("weather backfill: %s is not in the site registry, skipped", site)
            continue
        kind, point = known[site]
        start_day, end_day = min(w[0] for w in wins).date(), min(max(w[1] for w in wins).date(), last_day)
        day = start_day
        while day <= end_day:
            chunk_end = min(day + timedelta(days=CHUNK_DAYS - 1), end_day)
            attempted += 1
            try:
                rows = fetch_archive(http, site, kind, point, day, chunk_end, started)
                records.extend(r for r in rows if any(a <= r.observed_at <= b for a, b in wins))
            except Exception as exc:  # noqa: BLE001
                log.warning("weather backfill: ERA5 %s failed: %s", site, exc)
                errors.append(f"{site}: {exc}"[:200])
            day = chunk_end + timedelta(days=1)

    if not attempted:
        res = SourceResult("era5", "skipped")
    elif errors and len(errors) == attempted:
        res = SourceResult("era5", "failed", error="; ".join(errors)[:300])
    else:
        res = SourceResult("era5", "ok", records, error="; ".join(errors)[:300] or None)
    if records:
        write_records(data_dir / PARQUET_NAME, records, now=now)
    total = _write_meta(data_dir, started, {"era5": res})
    return FetchResult(total=total, sources={"era5": res})


def _registry_sites(data_dir: Path) -> SitesFn:
    """Sites from the registry, read-only: an existing sites.json is only read (never rewritten); a missing one
    is seeded in a throwaway directory so the CLI never creates data/sites.json."""
    path = data_dir / "sites.json"
    if path.exists():
        reg = SiteRegistry(path)
    else:
        reg = SiteRegistry(Path(tempfile.mkdtemp(prefix="seclayer-sites-")) / "sites.json")
    return lambda: (reg.list_airfields(), reg.list_ports())


def stats(data_dir: Path) -> int:
    path = Path(data_dir) / PARQUET_NAME
    store = WeatherStore(path)
    recs = read_records(path)
    by = Counter((r.site, r.kind) for r in recs)
    out = {"records": len(recs),
           "by_site_kind": {f"{s}/{k}": n for (s, k), n in sorted(by.items())},
           "newest_observed_at": _iso(max(r.observed_at for r in recs)) if recs else None,
           "oldest_observed_at": _iso(min(r.observed_at for r in recs)) if recs else None,
           "meta": store.meta()}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _print_result(res: FetchResult) -> None:
    for name, r in res.sources.items():
        print(f"{name} {r.status} {len(r.records) if r.status == 'ok' else 0}" + (f" ({r.error})" if r.error else ""))
    print(f"total {res.total}")


def _exit_code(res: FetchResult) -> int:
    ran = [r for r in res.sources.values() if r.status != "skipped"]
    return 1 if ran and all(r.status == "failed" for r in ran) else 0


def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m seclayer.weather", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("fetch", "fetch METAR and Open-Meteo current weather for all monitored sites"),
                       ("backfill", "fetch ERA5 hourly rows for every stored event's airfield or port"),
                       ("stats", "print counts and meta of the stored weather")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--data-dir", type=Path, default=None)
        p.add_argument("--log-level", default="INFO")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    data_dir = args.data_dir or get_settings().data_dir
    if args.cmd == "stats":
        return stats(data_dir)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sites = _registry_sites(data_dir)
    run = run_fetch if args.cmd == "fetch" else run_backfill
    res = run(data_dir, sites, http=http)
    _print_result(res)
    return _exit_code(res)
