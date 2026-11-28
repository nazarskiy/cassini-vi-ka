"""Build data/facilities.parquet + facilities_meta.json from Overpass (OpenStreetMap, ODbL).

`python -m seclayer.facilities build [--data-dir PATH] [--country CZ] [--rings/--no-rings]
[--ring-km 50] [--refresh]` and `... stats`. Exit codes: 0 ok, 1 usage/fatal, 2 some parts skipped.
Limits: OSM completeness varies; facilities outside Czechia without addr:country have country null;
do not run `build` while the layer is adding sites (no cross-process lock).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from seclayer.config import Settings, get_settings
from seclayer.facilities import overpass as op
from seclayer.facilities.model import KINDS, Facility, to_iso_z
from seclayer.facilities.normalise import HelipadIndex, dedupe_groups, haversine_m, normalise_element
from seclayer.facilities.store import META_NAME, row_to_facility, write_parquet
from seclayer.models import utcnow
from seclayer.sites import SiteRegistry

log = logging.getLogger("seclayer.facilities")

PARQUET_NAME = "facilities.parquet"
RAW_DIR = "facilities_raw"
SHARED_RING_M = 1000.0
PART_KINDS: tuple[str, ...] = (*KINDS, "helipad")
SOURCES = [{"name": "OpenStreetMap", "license": "ODbL", "url": "https://www.openstreetmap.org/copyright"}]

RawElement = dict[str, Any]
_WRITE_LOCK = threading.RLock()  # process-wide guard for parquet/meta read-modify-write (also used by T28b)


@dataclass
class Region:
    id: str
    kind: str  # "area" | "ring"
    country: str | None = None
    sites: list[str] = field(default_factory=list)
    centre: tuple[float, float] | None = None  # (lon, lat)
    radius_km: int | None = None


@dataclass
class PartResult:
    kind: str  # kinds + "helipad"
    status: str  # ok | partial | failed
    elements: list[RawElement] = field(default_factory=list)
    fetched_at: datetime | None = None
    error: str | None = None


@dataclass
class BuildResult:
    total: int = 0
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    regions: list[dict] = field(default_factory=list)
    skipped_parts: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------- planning

def plan_regions(country: str, rings: bool, ring_km: int, registry: SiteRegistry | None) -> list[Region]:
    country = country.upper()
    regions = [Region(id=f"area:{country}", kind="area", country=country)]
    if not rings or registry is None:
        return regions
    sites = [(a.icao, a.lat, a.lon) for a in registry.list_airfields()] + [
        (p.locode, p.lat, p.lon) for p in registry.list_ports()
    ]
    rings_: list[Region] = []
    for code, lat, lon in sites:
        for r in rings_:
            if r.centre and haversine_m(lon, lat, r.centre[0], r.centre[1]) <= SHARED_RING_M:
                r.sites.append(code)
                break
        else:
            rings_.append(Region(id=f"ring:{code}:{ring_km}", kind="ring", sites=[code], centre=(lon, lat), radius_km=ring_km))
    return regions + rings_


def _query(region: Region, kind: str) -> str:
    if region.kind == "area":
        assert region.country
        return op.helipad_query_area(region.country) if kind == "helipad" else op.kind_query_area(region.country, kind)  # type: ignore[arg-type]
    assert region.centre and region.radius_km
    lon, lat = region.centre
    m = region.radius_km * 1000
    return op.helipad_query_around(lat, lon, m) if kind == "helipad" else op.kind_query_around(lat, lon, m, kind)  # type: ignore[arg-type]


def _parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def fetch_parts(
    client: op.OverpassClient,
    region: Region,
    *,
    refresh: bool = False,
    kinds: Sequence[str] = PART_KINDS,
    now: Callable[[], datetime] = utcnow,
) -> dict[str, PartResult]:
    """Fetch the parts of one region; a failed part is recorded, never raised."""
    out: dict[str, PartResult] = {}
    for kind in kinds:
        key = f"{region.id}__{kind}"
        ql = _query(region, kind)
        try:
            data, fetched = client.run_with_meta(ql, cache_key=key, refresh=refresh)
            out[kind] = PartResult(kind, "ok", list(data.get("elements") or []), _parse_ts(fetched))
        except op.PartialResponse as exc:
            log.warning("%s: partial response (not cached): %s", key, exc)
            out[kind] = PartResult(kind, "partial", list(exc.data.get("elements") or []), now(), str(exc)[:300])
        except op.OverpassError as exc:
            log.warning("%s: failed: %s", key, exc)
            out[kind] = PartResult(kind, "failed", [], None, str(exc)[:300])
    return out


def normalise_parts(parts: dict[str, PartResult], fallback_time: datetime) -> list[Facility]:
    pad = parts.get("helipad")
    index = HelipadIndex.from_elements(pad.elements) if pad and pad.status != "failed" else None
    out: list[Facility] = []
    for kind in KINDS:
        p = parts.get(kind)
        if not p or p.status == "failed":
            continue
        for el in p.elements:
            f = normalise_element(el, kind, retrieved_at=p.fetched_at or fallback_time, helipads=index)
            if f:
                out.append(f)
    return out


def fetch_ring(client: op.OverpassClient, lat: float, lon: float, ring_km: int, *, key: str, refresh: bool = False) -> list[RawElement]:
    """Raw elements of a ring (3 kinds + helipad), each copy tagged ``_kind`` and ``_fetched_at`` (ISO Z).

    Raises OverpassError when any part fails (the T28b caller treats the job as failed). Cache keys are
    ``<key>__<kind>``; use ``fetch_parts`` + ``normalise_parts`` for the richer per-part result.
    """
    region = Region(id=key, kind="ring", centre=(lon, lat), radius_km=ring_km)
    parts = fetch_parts(client, region, refresh=refresh)
    bad = [p for p in parts.values() if p.status != "ok"]
    if bad:
        raise op.OverpassError(f"ring {key}: {bad[0].kind}: {bad[0].error}")
    out: list[RawElement] = []
    for kind, p in parts.items():
        for el in p.elements:
            out.append({**el, "_kind": kind, "_fetched_at": to_iso_z(p.fetched_at) if p.fetched_at else None})
    return out


# ---------------------------------------------------------------------------- files

def read_rows(path: Path) -> list[tuple[Facility, list[str]]]:
    """Existing parquet as (Facility, region_ids); empty on a missing or unreadable file."""
    if not path.exists():
        return []
    try:
        df = pl.read_parquet(path)
        rows = df.to_dicts()
        return [(row_to_facility(r), list(r.get("region_ids") or [])) for r in rows]
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot read %s: %s", path, exc)
        return []


def merge_into(path: Path, facilities: list[Facility], region_id: str, now: datetime) -> int:
    """Atomic read-modify-write: replace the rows of ``region_id`` with ``facilities``.

    Rows whose region_ids are exactly [region_id] are dropped, shared rows lose the id, then the new rows
    are added (shared ids gain region_id), deduplicated over everything. Returns the number of rows that
    now carry ``region_id``. ``now`` is unused for the data (retrieved_at comes from the facilities).
    """
    with _WRITE_LOCK:
        merged: dict[str, tuple[Facility, set[str]]] = {}
        for f, regs in read_rows(path):
            rest = set(regs) - {region_id}
            if rest:
                merged[f.id] = (f, rest)
        for f in facilities:
            if f.id in merged:
                old, regs = merged[f.id]
                merged[f.id] = (f if f.source.retrieved_at >= old.source.retrieved_at else old, regs | {region_id})
            else:
                merged[f.id] = (f, {region_id})
        rows, regmap = _dedupe_with_regions([(f, r) for f, r in merged.values()])
        write_parquet(path, [f for f, _ in rows], [sorted(r) for _, r in rows])
        return sum(1 for _, r in rows if region_id in r)


def _dedupe_with_regions(items: list[tuple[Facility, set[str]]]) -> tuple[list[tuple[Facility, set[str]]], None]:
    owner = {id(f): regs for f, regs in items}
    out: list[tuple[Facility, set[str]]] = []
    for best, members in dedupe_groups([f for f, _ in items]):
        regs: set[str] = set()
        for m in members:
            regs |= owner.get(id(m), set())
        out.append((best, regs))
    return out, None


def write_meta(path: Path, meta: dict) -> None:
    op.atomic_write_bytes(path, (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _read_meta(path: Path) -> dict:
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------------- build

def build(
    data_dir: Path,
    *,
    country: str = "CZ",
    rings: bool = True,
    ring_km: int = 50,
    refresh: bool = False,
    registry: SiteRegistry | None = None,
    client: op.OverpassClient | None = None,
    now: Callable[[], datetime] = utcnow,
    kinds: Sequence[str] | None = None,
) -> BuildResult:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    parquet, meta_path = data_dir / PARQUET_NAME, data_dir / META_NAME
    if client is None:
        client = op.OverpassClient(cache_dir=data_dir / RAW_DIR)
    elif client.cache_dir is None:
        client.cache_dir = data_dir / RAW_DIR
    if rings and registry is None:
        registry = SiteRegistry.from_settings(Settings(data_dir=data_dir))
    wanted = [k for k in PART_KINDS if kinds is None or k in kinds or k == "helipad"]
    regions = plan_regions(country, rings, ring_km, registry)
    built_at = now()
    result = BuildResult()
    errors: list[dict] = []
    items: list[tuple[Facility, set[str]]] = []
    failed_parts: set[tuple[str, str]] = set()  # (region_id, kind) carried over from the old file
    region_meta: list[dict] = []

    for region in regions:
        parts = fetch_parts(client, region, refresh=refresh, kinds=wanted, now=now)
        for k in KINDS:
            if k not in wanted:
                failed_parts.add((region.id, k))
        for k, p in parts.items():
            if p.status == "failed":
                failed_parts.add((region.id, k))
                name = f"{region.id.replace(':', '_')}__{k}"
                result.skipped_parts.append(name)
                errors.append({"part": name, "error": p.error, "at": to_iso_z(now())})
            elif p.status == "partial":
                name = f"{region.id.replace(':', '_')}__{k}"
                errors.append({"part": name, "error": p.error, "at": to_iso_z(now())})
        statuses = {p.status for p in parts.values()}
        status = "ok" if statuses == {"ok"} else ("failed" if statuses == {"failed"} else "partial")
        for f in normalise_parts(parts, built_at):
            items.append((f, {region.id}))
        fetched = [p.fetched_at for p in parts.values() if p.fetched_at]
        entry: dict[str, Any] = {"id": region.id, "kind": region.kind}
        if region.kind == "area":
            entry["country"] = region.country
        else:
            entry.update(sites=region.sites, centre=list(region.centre or ()), radius_km=region.radius_km)
        entry.update(status=status, fetched_at=to_iso_z(max(fetched)) if fetched else None)
        entry["error"] = next((p.error for p in parts.values() if p.error), None)
        region_meta.append(entry)

    # carry over the old rows of failed (region, kind) parts
    carried = 0
    if failed_parts:
        for f, regs in read_rows(parquet):
            keep = {r for r in regs if (r, f.kind) in failed_parts}
            if keep:
                items.append((f, keep))
                carried += 1
    merged: dict[str, tuple[Facility, set[str]]] = {}
    for f, regs in items:
        if f.id in merged:
            old, oregs = merged[f.id]
            merged[f.id] = (f if f.source.retrieved_at >= old.source.retrieved_at else old, oregs | regs)
        else:
            merged[f.id] = (f, set(regs))
    final, _ = _dedupe_with_regions(list(merged.values()))

    old_total = len(read_rows(parquet)) if parquet.exists() else 0
    if not final and old_total > 0:
        raise BuildEmptyError("build produced 0 facilities; keeping the existing file")

    write_parquet(parquet, [f for f, _ in final], [sorted(r) for _, r in final])

    counts: dict[str, dict[str, int]] = {k: {} for k in KINDS}
    per_region: dict[str, Counter] = {r.id: Counter() for r in regions}
    for f, regs in final:
        c = f.country or "??"
        counts[f.kind][c] = counts[f.kind].get(c, 0) + 1
        for r in regs:
            per_region.setdefault(r, Counter())[f.kind] += 1
    for entry in region_meta:
        entry["counts"] = {k: per_region[entry["id"]].get(k, 0) for k in KINDS}
    retrieved = max((f.source.retrieved_at for f, _ in final), default=None)
    meta = {
        "schema": 1,
        "built_at": to_iso_z(built_at),
        "retrieved_at": to_iso_z(retrieved) if retrieved else None,
        "ring_km": ring_km,
        "regions": region_meta,
        "counts": counts,
        "total": len(final),
        "errors": errors,
        "last_error": errors[-1] if errors else None,
        "sources": SOURCES,
    }
    write_meta(meta_path, meta)
    result.total, result.counts, result.regions = len(final), counts, region_meta
    for entry in region_meta:
        print(f"{entry['id']}: {entry['status']} {entry['counts']}")
    print(f"total: {len(final)} facilities ({carried} carried over) -> {parquet}")
    return result


class BuildEmptyError(Exception):
    """The new result is empty while the old file is not; the old file is kept."""


# ---------------------------------------------------------------------------- stats

def stats(data_dir: Path) -> int:
    parquet = Path(data_dir) / PARQUET_NAME
    if not parquet.exists():
        print(f"no facilities file at {parquet}", file=sys.stderr)
        return 1
    meta = _read_meta(Path(data_dir) / META_NAME)
    rows = read_rows(parquet)
    print(f"retrieved_at: {meta.get('retrieved_at')}  built_at: {meta.get('built_at')}  total: {len(rows)}")
    print("regions:")
    for r in meta.get("regions", []):
        print(f"  {r.get('id')}: {r.get('status')} {r.get('counts')}")
    table: dict[str, Counter] = {k: Counter() for k in KINDS}
    sub: dict[str, Counter] = {k: Counter() for k in KINDS}
    for f, _ in rows:
        table[f.kind][f.country or "??"] += 1
        sub[f.kind][f.subtype] += 1
    countries = sorted({c for t in table.values() for c in t})
    print("kind x country:")
    print("  " + "kind".ljust(14) + "".join(c.rjust(7) for c in countries))
    for k in KINDS:
        print("  " + k.ljust(14) + "".join(str(table[k].get(c, 0)).rjust(7) for c in countries))
    print("subtype distribution:")
    for k in KINDS:
        print(f"  {k}: " + ", ".join(f"{s}={n}" for s, n in sorted(sub[k].items(), key=lambda t: -t[1])))
    if meta.get("errors"):
        print("errored parts:")
        for e in meta["errors"]:
            print(f"  {e.get('part')}: {e.get('error')}")
    return 0


# ---------------------------------------------------------------------------- CLI

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m seclayer.facilities", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="download and normalise hospitals, police and fire stations")
    b.add_argument("--data-dir", type=Path, default=None)
    b.add_argument("--country", default="CZ", help="ISO 3166-1 alpha-2 for the area region (default CZ)")
    b.add_argument("--rings", action=argparse.BooleanOptionalAction, default=True, help="50 km ring around every registry site")
    b.add_argument("--ring-km", type=int, default=50)
    b.add_argument("--refresh", action="store_true", help="ignore the raw cache and refetch every part")
    b.add_argument("--kinds", default=None, help="comma list of kinds to fetch (smoke runs); rows of other kinds are kept")
    b.add_argument("--log-level", default="INFO")
    s = sub.add_parser("stats", help="print counts of the built dataset")
    s.add_argument("--data-dir", type=Path, default=None)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    data_dir = args.data_dir or get_settings().data_dir
    if args.cmd == "stats":
        return stats(data_dir)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not (len(args.country) == 2 and args.country.isalpha()):
        print("--country must be a 2-letter ISO code", file=sys.stderr)
        return 1
    kinds = None
    if args.kinds:
        kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
        bad = [k for k in kinds if k not in KINDS]
        if bad:
            print(f"unknown kinds: {bad}", file=sys.stderr)
            return 1
    try:
        res = build(data_dir, country=args.country, rings=args.rings, ring_km=args.ring_km, refresh=args.refresh, kinds=kinds)
    except BuildEmptyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        log.exception("fatal: %s", exc)
        return 1
    if res.skipped_parts:
        print(f"skipped parts: {', '.join(res.skipped_parts)}", file=sys.stderr)
        return 2
    return 0


