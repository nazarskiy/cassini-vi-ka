"""Fetch orchestration and CLI for hazard zones (T35b): `python -m seclayer.hazards fetch|stats`.

Each source fails soft: a failed source keeps its previous rows, the others are replaced; the Parquet and the
meta file are written atomically. The layer never calls the sources on a request path.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from seclayer.config import get_settings
from seclayer.facilities.overpass import atomic_write_bytes
from seclayer.hazards.cems import fetch_cems
from seclayer.hazards.effis import fetch_effis
from seclayer.hazards.gdacs import GeomCache, fetch_gdacs
from seclayer.hazards.http import HttpClient
from seclayer.hazards.model import MAX_AGE_D, HazardRecord, compute_status, to_iso_z
from seclayer.hazards.normalise import EUROPE_BBOX
from seclayer.hazards.store import META_NAME, HazardStore, read_records, write_records
from seclayer.models import utcnow

log = logging.getLogger("seclayer.hazards.fetch")

PARQUET_NAME = "hazards.parquet"
RAW_DIR = "hazards_raw"
ALL_SOURCES = ("effis", "gdacs", "cems")
OPTIONAL_SOURCES = ("cems",)
SOURCE_NAMES = {"effis": "EFFIS", "gdacs": "GDACS", "cems": "CEMS-RM"}
ATTRIBUTION = ["EFFIS © European Union (Copernicus EMS)", "GDACS (EC JRC / UN OCHA)",
               "Copernicus EMS Rapid Mapping"]


@dataclass
class SourceResult:
    name: str
    status: Literal["ok", "failed", "disabled"]
    records: list[HazardRecord] = field(default_factory=list)
    error: str | None = None
    duration_s: float = 0.0


@dataclass
class FetchResult:
    sources: dict[str, SourceResult]
    total: int
    counts: dict


def _now() -> datetime:
    return utcnow()


def _read_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _iso(dt: datetime) -> str:
    return to_iso_z(dt.replace(microsecond=0))


def run_fetch(data_dir: Path, *, sources: Sequence[str] = ALL_SOURCES, bbox=EUROPE_BBOX,
              http: HttpClient | None = None, now: Callable[[], datetime] = utcnow,
              max_age_days: int = MAX_AGE_D) -> FetchResult:
    data_dir = Path(data_dir)
    path, meta_path = data_dir / PARQUET_NAME, data_dir / META_NAME
    http = http or HttpClient()
    started = now()
    cache = GeomCache(data_dir / RAW_DIR)
    fetchers = {
        "effis": lambda: fetch_effis(http, bbox=bbox, now=started),
        "gdacs": lambda: fetch_gdacs(http, bbox=bbox, now=started, geom_cache=cache),
        "cems": lambda: fetch_cems(http, bbox=bbox, now=started, geom_cache=cache, max_age_days=max_age_days),
    }
    results: dict[str, SourceResult] = {}
    for name in ALL_SOURCES:
        if name not in sources:
            results[name] = SourceResult(name=name, status="disabled")
            continue
        t0 = time.monotonic()
        try:
            records = fetchers[name]()
            results[name] = SourceResult(name=name, status="ok", records=records,
                                         duration_s=round(time.monotonic() - t0, 2))
        except Exception as exc:  # noqa: BLE001  (a failing source never blocks the others)
            log.warning("hazards: source %s failed: %s", name, exc)
            results[name] = SourceResult(name=name, status="failed", error=str(exc)[:300],
                                         duration_s=round(time.monotonic() - t0, 2))

    requested = [r for r in results.values() if r.status != "disabled"]
    any_ok = any(r.status == "ok" for r in requested)
    old_meta = _read_meta(meta_path)

    # merge: rows of ok sources are replaced, the others kept untouched
    replaced = {SOURCE_NAMES[n] for n, r in results.items() if r.status == "ok"}
    kept = [r for r in read_records(path, started) if r.hazard.source.name not in replaced]
    fresh = [rec for r in results.values() if r.status == "ok" for rec in r.records]
    cutoff = started - timedelta(days=max_age_days)
    merged: dict[str, HazardRecord] = {}
    for rec in [*kept, *fresh]:
        if rec.ref_at < cutoff:
            continue
        cur = merged.get(rec.hazard.id)
        if cur is None or rec.hazard.updated_at >= cur.hazard.updated_at:
            merged[rec.hazard.id] = rec
    final = sorted(merged.values(), key=lambda r: r.hazard.id)

    if any_ok or path.exists():  # nothing to write when every source failed and no file exists yet
        write_records(path, final)

    by_kind = Counter(r.hazard.kind for r in final)
    by_status = Counter(compute_status(r.ref_at, r.is_current, started) for r in final)
    by_source = Counter(r.hazard.source.name for r in final)
    counts = {"by_kind": dict(by_kind), "by_status": dict(by_status), "by_source": dict(by_source)}

    stamp = _iso(started)
    old_sources = old_meta.get("sources") if isinstance(old_meta.get("sources"), dict) else {}
    meta_sources: dict[str, dict] = {}
    for name, res in results.items():
        prev = old_sources.get(name) if isinstance(old_sources.get(name), dict) else None
        if res.status == "disabled":
            if prev is not None:
                meta_sources[name] = prev
            continue
        meta_sources[name] = {
            "status": res.status, "fetched_at": stamp,
            "last_ok_at": stamp if res.status == "ok" else (prev or {}).get("last_ok_at"),
            "count": by_source.get(SOURCE_NAMES[name], 0), "error": res.error, "duration_s": res.duration_s,
        }
    meta = {"schema": 1, "fetched_at": stamp, "bbox": list(bbox), "max_age_days": max_age_days,
            "total": len(final), "sources": meta_sources,
            "counts": {"by_kind": counts["by_kind"], "by_status": counts["by_status"]},
            "attribution": ATTRIBUTION}
    atomic_write_bytes(meta_path, (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return FetchResult(sources=results, total=len(final), counts=counts)


def _parse_bbox(text: str) -> tuple[float, float, float, float]:
    parts = [float(p) for p in text.split(",")]
    if len(parts) != 4 or parts[0] >= parts[2] or parts[1] >= parts[3]:
        raise ValueError("bbox must be minLon,minLat,maxLon,maxLat with min < max")
    return (parts[0], parts[1], parts[2], parts[3])


def stats(data_dir: Path) -> int:
    path = Path(data_dir) / PARQUET_NAME
    if not path.exists():
        print(f"no hazards file at {path}", file=sys.stderr)
        return 1
    cov = HazardStore(path).coverage()
    print(json.dumps({"meta": HazardStore(path).meta(), "coverage": cov}, indent=2, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m seclayer.hazards", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="fetch EFFIS, GDACS and CEMS hazard zones into data/hazards.parquet")
    f.add_argument("--data-dir", type=Path, default=None)
    f.add_argument("--source", action="append", choices=ALL_SOURCES, default=None,
                   help="limit to these sources (repeatable; default all)")
    f.add_argument("--no-cems", action="store_true", help="skip the optional CEMS Rapid Mapping source")
    f.add_argument("--bbox", default=None, help="minLon,minLat,maxLon,maxLat (default Europe)")
    f.add_argument("--log-level", default="INFO")
    s = sub.add_parser("stats", help="print meta and counts of the stored hazards")
    s.add_argument("--data-dir", type=Path, default=None)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    data_dir = args.data_dir or get_settings().data_dir
    if args.cmd == "stats":
        return stats(data_dir)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise
    try:
        bbox = _parse_bbox(args.bbox) if args.bbox else EUROPE_BBOX
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sources = [s for s in (args.source or ALL_SOURCES) if not (args.no_cems and s == "cems")]
    res = run_fetch(data_dir, sources=sources, bbox=bbox, http=http, now=_now)
    for name, r in res.sources.items():
        if r.status == "disabled":
            continue
        line = f"{name} {r.status} {len(r.records) if r.status == 'ok' else 0} {r.duration_s}s"
        print(line + (f" ({r.error})" if r.error else ""))
    print(f"total {res.total} " + json.dumps(res.counts["by_status"], sort_keys=True))
    failed = [n for n, r in res.sources.items() if r.status == "failed" and n not in OPTIONAL_SOURCES]
    return 2 if failed else 0
