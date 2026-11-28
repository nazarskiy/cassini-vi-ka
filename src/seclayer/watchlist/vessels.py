"""Build data/vessel_watchlist.parquet from the OpenSanctions `maritime` CSV (sanctioned and shadow-fleet vessels).

Data licence: CC-BY-NC-4.0 (OpenSanctions; non-commercial, attribution required).
One row per (entity, IMO, MMSI). No detector and no live wiring here: a pure MMSI/IMO matcher only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import polars as pl

from seclayer.config import get_settings
from seclayer.models import utcnow
from seclayer.watchlist.build import OPENSANCTIONS_LICENSE, USER_AGENT, WatchlistError, WatchlistSanityError

log = logging.getLogger("seclayer.watchlist")

MARITIME_INDEX_URL = "https://data.opensanctions.org/datasets/latest/maritime/index.json"
MIN_VESSELS = 1000  # fewer kept vessels means the upstream format changed (real: 6,364)
KEEP_TAGS = ("sanction", "mare.shadow")
SYNTHETIC_ENTITY_ID = "xx-syn-vessel-01"
SYNTHETIC_MMSI = "999000001"
SYNTHETIC_IMO = "9999993"
CSV_COLUMNS = ("type", "caption", "imo", "risk", "countries", "flag", "mmsi", "id", "url", "datasets", "aliases")

_DT = pl.Datetime("us", "UTC")
VESSEL_WATCHLIST_SCHEMA: dict[str, Any] = {
    "entity_id": pl.String,
    "name": pl.String,
    "aliases": pl.List(pl.String),
    "imo": pl.String,
    "mmsi": pl.String,
    "flag": pl.String,
    "countries": pl.List(pl.String),
    "risk_tags": pl.List(pl.String),
    "risk_class": pl.String,  # "sanction" | "shadow_fleet"
    "datasets": pl.List(pl.String),
    "source_url": pl.String,
    "retrieved_at": _DT,
    "synthetic": pl.Boolean,
}

_IMO_RE = re.compile(r"^(?:IMO)?(\d{7})$")
_MMSI_RE = re.compile(r"^\d{9}$")
_ISO2_RE = re.compile(r"^[a-z]{2}$")
_RANK = {"mmsi+imo": 0, "imo": 1, "mmsi": 2}


class VesselMatch(NamedTuple):
    entity_id: str
    name: str
    imo: str | None
    mmsi: str | None
    flag: str | None
    risk_class: str
    risk_tags: tuple[str, ...]
    match_kind: str  # "mmsi+imo" | "imo" | "mmsi"
    synthetic: bool


@dataclass(frozen=True)
class VesselIndex:
    by_imo: dict[str, list[int]]
    by_mmsi: dict[str, list[int]]
    rows: list[dict[str, Any]]


def imo_check_digit_ok(imo: str) -> bool:
    if not isinstance(imo, str) or not (len(imo) == 7 and imo.isascii() and imo.isdigit()):
        return False
    d = [int(c) for c in imo]
    return sum(d[i] * (7 - i) for i in range(6)) % 10 == d[6]


def _text(value: Any) -> str | None:
    if isinstance(value, bool) or isinstance(value, float):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return None


def normalize_imo(value: str | int | None) -> str | None:
    s = _text(value)
    if not s:
        return None
    m = _IMO_RE.match(s.upper())
    if m is None or not imo_check_digit_ok(m.group(1)):
        return None
    return m.group(1)


def normalize_mmsi(value: str | int | None) -> str | None:
    s = _text(value)
    if not s or not _MMSI_RE.match(s) or set(s) == {"0"}:
        return None
    return s


def _download_csv(client: httpx.Client, url: str, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise WatchlistError(f"GET {url} -> HTTP {resp.status_code}")
            with open(tmp, "wb") as f:
                for chunk in resp.iter_bytes():
                    f.write(chunk)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def fetch_maritime_csv(client: httpx.Client, cache_dir: Path) -> tuple[Path, str, datetime]:
    """Download once into cache_dir (existing files are reused; delete the directory to refresh)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    csv_path, ver_path, url_path = (cache_dir / n for n in ("maritime.csv", "maritime.version", "maritime.url"))
    if not (csv_path.exists() and ver_path.exists()):
        try:
            resp = client.get(MARITIME_INDEX_URL)
            if resp.status_code != 200:
                raise WatchlistError(f"GET {MARITIME_INDEX_URL} -> HTTP {resp.status_code}")
            try:
                index = resp.json()
            except ValueError as e:
                raise WatchlistError("OpenSanctions index is not valid JSON") from e
            resources = index.get("resources", []) if isinstance(index, dict) else []
            res = next((r for r in resources if isinstance(r, dict) and r.get("name") == "maritime.csv"), None)
            if res is None or not res.get("url"):
                raise WatchlistError("OpenSanctions index has no maritime.csv resource")
            _download_csv(client, res["url"], csv_path)
            url_path.write_text(str(res["url"]), encoding="utf-8")
            ver_path.write_text(str(index.get("version") or "unknown"), encoding="utf-8")
            log.info("downloaded maritime.csv (version %s)", index.get("version"))
        except httpx.HTTPError as e:
            raise WatchlistError(f"download failed: {e}") from e
    return csv_path, ver_path.read_text(encoding="utf-8").strip(), datetime.fromtimestamp(csv_path.stat().st_mtime, UTC)


def _split(value: str | None) -> list[str]:
    return [p.strip() for p in (value or "").split(";") if p.strip()]


def parse_maritime_csv(path: Path) -> tuple[list[dict[str, str]], int, int]:
    kept: list[dict[str, str]] = []
    total = skipped = 0
    try:
        with open(path, encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                raise WatchlistError("maritime.csv: empty or malformed")
            for col in CSV_COLUMNS:
                if col not in reader.fieldnames:
                    raise WatchlistError(f"maritime.csv: missing column {col}")
            for raw in reader:
                row = {c: (raw.get(c) or "") for c in CSV_COLUMNS}
                if row["type"] != "VESSEL":
                    continue
                total += 1
                if not set(_split(row["risk"])) & set(KEEP_TAGS):
                    continue
                if not row["id"].strip():
                    skipped += 1
                    continue
                kept.append(row)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise WatchlistError(f"cannot read {path}: {e}") from e
    return kept, total, skipped


def _unique(values: Sequence[str | None]) -> list[str | None]:
    out: list[str | None] = []
    for v in values:
        if v not in out:
            out.append(v)
    return out


def build_vessel_watchlist(
    rows: Sequence[Mapping[str, str]], *, retrieved_at: datetime, min_vessels: int = MIN_VESSELS
) -> tuple[pl.DataFrame, dict[str, int]]:
    if len(rows) < min_vessels:
        raise WatchlistSanityError(
            f"only {len(rows)} sanctioned/shadow vessels parsed, expected at least {min_vessels}"
        )
    stats = {"invalid_imo": 0, "invalid_mmsi": 0, "no_identifier": 0}
    out: list[dict[str, Any]] = []
    for r in rows:
        g = {k: (r.get(k) or "") for k in CSV_COLUMNS}
        tags = sorted(set(_split(g["risk"])))
        aliases_all = sorted(set(_split(g["aliases"])))
        entity_id = g["id"].strip()
        name = g["caption"].strip() or (aliases_all[0] if aliases_all else entity_id)
        flags = {v for v in _split(g["flag"]) if _ISO2_RE.match(v)}
        imos: list[str | None] = []
        for v in _split(g["imo"]):
            n = normalize_imo(v)
            if n is None:
                stats["invalid_imo"] += 1
            else:
                imos.append(n)
        mmsis: list[str | None] = []
        for v in _split(g["mmsi"]):
            n = normalize_mmsi(v)
            if n is None:
                stats["invalid_mmsi"] += 1
            else:
                mmsis.append(n)
        imos, mmsis = _unique(imos) or [None], _unique(mmsis) or [None]
        if imos == [None] and mmsis == [None]:
            stats["no_identifier"] += 1
            continue
        base = {
            "entity_id": entity_id,
            "name": name,
            "aliases": [a for a in aliases_all if a != name],
            "flag": next(iter(flags)).upper() if len(flags) == 1 else None,
            "countries": sorted({v.upper() for v in _split(g["countries"]) if _ISO2_RE.match(v)}),
            "risk_tags": tags,
            "risk_class": "sanction" if "sanction" in tags else "shadow_fleet",
            "datasets": sorted(set(_split(g["datasets"]))),
            "source_url": g["url"].strip() or None,
            "retrieved_at": retrieved_at,
            "synthetic": False,
        }
        out.extend({**base, "imo": i, "mmsi": m} for i in imos for m in mmsis)
    df = (
        pl.DataFrame(out, schema=VESSEL_WATCHLIST_SCHEMA)
        .unique(subset=["entity_id", "imo", "mmsi"], keep="first", maintain_order=True)
        .sort(["entity_id", "imo", "mmsi"], nulls_last=True)
    )
    ent_mmsi = df.filter(pl.col("mmsi").is_not_null()).group_by("entity_id").agg(pl.col("mmsi").n_unique().alias("n"))
    per_entity = df.group_by("entity_id").agg(pl.col("risk_class").first())
    stats.update(
        vessels_kept=len(rows),
        entities=df["entity_id"].n_unique(),
        rows=df.height,
        rows_with_imo=int(df["imo"].is_not_null().sum()),
        rows_with_mmsi=int(df["mmsi"].is_not_null().sum()),
        rows_with_both=int((df["imo"].is_not_null() & df["mmsi"].is_not_null()).sum()),
        multi_mmsi_entities=int((ent_mmsi["n"] > 1).sum()),
        sanction_entities=int((per_entity["risk_class"] == "sanction").sum()),
        shadow_fleet_entities=int((per_entity["risk_class"] == "shadow_fleet").sum()),
    )
    return df, stats


def vessel_watchlist_path(data_dir: Path) -> Path:
    return Path(data_dir) / "vessel_watchlist.parquet"


def _meta_path(data_dir: Path) -> Path:
    return Path(data_dir) / "vessel_watchlist.meta.json"


def write_vessel_watchlist(df: pl.DataFrame, meta: dict[str, Any], data_dir: Path) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    final = vessel_watchlist_path(data_dir)
    tmp = final.with_name(final.name + ".tmp")
    df.write_parquet(tmp, compression="zstd")
    os.replace(tmp, final)
    mfinal = _meta_path(data_dir)
    mtmp = mfinal.with_name(mfinal.name + ".tmp")
    mtmp.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(mtmp, mfinal)
    return final


def load_vessel_watchlist(data_dir: Path | None = None) -> pl.DataFrame:
    path = vessel_watchlist_path(data_dir if data_dir is not None else get_settings().data_dir)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; run: python -m seclayer.watchlist.vessels")
    return pl.read_parquet(path).cast(VESSEL_WATCHLIST_SCHEMA)


def load_vessel_watchlist_meta(data_dir: Path | None = None) -> dict[str, Any] | None:
    path = _meta_path(data_dir if data_dir is not None else get_settings().data_dir)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build_vessel_index(df: pl.DataFrame) -> VesselIndex:
    by_imo: dict[str, list[int]] = {}
    by_mmsi: dict[str, list[int]] = {}
    rows: list[dict[str, Any]] = []
    for pos, row in enumerate(df.iter_rows(named=True)):
        rows.append(row)
        if row["imo"]:
            by_imo.setdefault(row["imo"], []).append(pos)
        if row["mmsi"]:
            by_mmsi.setdefault(row["mmsi"], []).append(pos)
    return VesselIndex(by_imo, by_mmsi, rows)


def _nulls_last(v: str | None) -> tuple[bool, str]:
    return (v is None, v or "")


def match_vessel(watchlist: pl.DataFrame | VesselIndex, mmsi: Any, imo: Any) -> list[VesselMatch]:
    """Pure identifier match; at most one VesselMatch per entity (best row kind, lowest (mmsi, imo))."""
    m, i = normalize_mmsi(mmsi), normalize_imo(imo)
    if m is None and i is None:
        return []
    index = watchlist if isinstance(watchlist, VesselIndex) else build_vessel_index(watchlist)
    positions = set(index.by_imo.get(i, ())) if i else set()
    if m:
        positions |= set(index.by_mmsi.get(m, ()))
    best: dict[str, tuple[tuple[Any, ...], str, dict[str, Any]]] = {}
    for pos in positions:
        row = index.rows[pos]
        if m and i and row["mmsi"] == m and row["imo"] == i:
            kind = "mmsi+imo"
        elif i and row["imo"] == i:
            kind = "imo"
        else:
            kind = "mmsi"
        key = (_RANK[kind], _nulls_last(row["mmsi"]), _nulls_last(row["imo"]))
        cur = best.get(row["entity_id"])
        if cur is None or key < cur[0]:
            best[row["entity_id"]] = (key, kind, row)
    ordered = sorted(best.items(), key=lambda kv: (kv[1][0][0], kv[0]))
    return [
        VesselMatch(
            entity_id=eid,
            name=row["name"],
            imo=row["imo"],
            mmsi=row["mmsi"],
            flag=row["flag"],
            risk_class=row["risk_class"],
            risk_tags=tuple(row["risk_tags"] or ()),
            match_kind=kind,
            synthetic=bool(row["synthetic"]),
        )
        for eid, (_, kind, row) in ordered
    ]


def synthetic_vessel_watchlist(now: datetime) -> pl.DataFrame:
    """One labelled synthetic row for demo replays (MID 999 is unallocated; IMO 9999993 has a valid check digit)."""
    row = {
        "entity_id": SYNTHETIC_ENTITY_ID,
        "name": "SYNTHETIC SEC-DEMO",
        "aliases": [],
        "imo": SYNTHETIC_IMO,
        "mmsi": SYNTHETIC_MMSI,
        "flag": None,
        "countries": [],
        "risk_tags": ["sanction", "synthetic"],
        "risk_class": "sanction",
        "datasets": ["synthetic"],
        "source_url": None,
        "retrieved_at": now.astimezone(UTC),
        "synthetic": True,
    }
    return pl.DataFrame([row], schema=VESSEL_WATCHLIST_SCHEMA)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m seclayer.watchlist.vessels",
        description="Build data/vessel_watchlist.parquet from the OpenSanctions maritime CSV (CC-BY-NC-4.0). "
        "Delete data/cache/vessels/ to force a fresh download.",
    )
    ap.add_argument("--data-dir", type=Path, default=None)
    ap.add_argument("--csv-file", type=Path, default=None)
    ap.add_argument("--min-vessels", type=int, default=MIN_VESSELS)
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(message)s")
    data_dir = (args.data_dir or get_settings().data_dir).expanduser().resolve()

    try:
        if args.csv_file is not None:
            csv_path, version, csv_url = args.csv_file, "local-file", "local-file"
            try:
                retrieved_at = datetime.fromtimestamp(csv_path.stat().st_mtime, UTC)
            except OSError as e:
                raise WatchlistError(f"cannot read csv file {csv_path}: {e}") from e
        else:
            cache_dir = data_dir / "cache" / "vessels"
            with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as client:
                csv_path, version, retrieved_at = fetch_maritime_csv(client, cache_dir)
            try:
                csv_url = (cache_dir / "maritime.url").read_text(encoding="utf-8").strip() or "unknown"
            except OSError:
                csv_url = "unknown"
        kept, total, skipped = parse_maritime_csv(csv_path)
        df, stats = build_vessel_watchlist(kept, retrieved_at=retrieved_at, min_vessels=args.min_vessels)
        try:
            sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
        except OSError as e:
            raise WatchlistError(f"cannot read csv file {csv_path}: {e}") from e
    except WatchlistSanityError as e:
        print(f"vessel watchlist: {e}", file=sys.stderr)
        return 4
    except WatchlistError as e:
        print(f"vessel watchlist: {e}", file=sys.stderr)
        return 3

    stats["vessels_total"] = total
    stats["skipped_no_id"] = skipped
    meta: dict[str, Any] = {
        "built_at": utcnow().isoformat().replace("+00:00", "Z"),
        "source_url": MARITIME_INDEX_URL,
        "csv_url": csv_url,
        "dataset_version": version,
        "license": OPENSANCTIONS_LICENSE,
        "retrieved_at": retrieved_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "csv_sha256": sha,
        **stats,
    }
    path = write_vessel_watchlist(df, meta, data_dir)
    print(
        f"vessel watchlist: {stats['vessels_kept']} vessels, {stats['rows']} rows, "
        f"{stats['rows_with_imo']} with IMO, {stats['rows_with_mmsi']} with MMSI -> {path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
