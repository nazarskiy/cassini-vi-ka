"""Build data/watchlist.parquet: OpenSanctions Airplane entities joined to ICAO24 through tar1090-db."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from seclayer.config import get_settings
from seclayer.models import utcnow

log = logging.getLogger("seclayer.watchlist")

OPENSANCTIONS_INDEX_URL = "https://data.opensanctions.org/datasets/latest/sanctions/index.json"
OPENSANCTIONS_LICENSE = "CC-BY-NC-4.0"
AIRCRAFT_DB_URL = "https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz"
AIRCRAFT_DB_LICENSE = "unstated (Mictronics / tar1090-db)"
USER_AGENT = "seclayer-watchlist/0.1"  # generic, no personal data
MIN_ENTITIES = 100  # fewer parsed airplanes means the upstream format changed

_DT = pl.Datetime("us", "UTC")
WATCHLIST_SCHEMA: dict[str, Any] = {
    "entity_id": pl.String,
    "registration_norm": pl.String,  # A-Z0-9 only, never null
    "registration_raw": pl.String,  # as written in the source (display)
    "icao24": pl.String,  # lowercase 6-hex or null
    "icao24_source": pl.String,  # "tar1090-db" | "tar1090-db-alias" | "opensanctions" | "synthetic" | null
    "name": pl.String,
    "operator": pl.String,
    "model": pl.String,
    "type_code": pl.String,
    "programs": pl.List(pl.String),
    "countries": pl.List(pl.String),
    "ru_registration": pl.Boolean,
    "source_url": pl.String,
    "retrieved_at": _DT,
    "synthetic": pl.Boolean,  # True only for the in-memory replay row; the real build writes False
}
_KEY = ["entity_id", "registration_norm", "icao24"]

_HEX_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
_ICAO_RE = re.compile(r"^[0-9a-f]{6}$")
_TAIL_PATTERNS = [
    re.compile(r"^[A-Z0-9]{1,2}-[A-Z0-9]{1,5}$"),
    re.compile(r"^[A-Z]{1,2}\d{3,5}$"),
    re.compile(r"^N\d{1,5}[A-Z]{0,2}$"),
]
_OWNER_JUNK = {"CANCELLED", "NOT ASSIGNED"}


class WatchlistError(RuntimeError):
    """Download failure, missing input or malformed database."""


class WatchlistSanityError(WatchlistError):
    """Fewer than the minimum number of entities parsed (exit code 4)."""


def normalize_registration(value: str | None) -> str | None:
    if value is None:
        return None
    out = re.sub(r"[^A-Z0-9]", "", value.strip().upper())
    return out or None


def registration_alias(reg_norm: str) -> str | None:
    """RA <-> RF with the same digits; only for RA/RF followed by at least 4 characters."""
    if len(reg_norm) >= 6 and reg_norm[:2] in ("RA", "RF"):
        return ("RF" if reg_norm[:2] == "RA" else "RA") + reg_norm[2:]
    return None


@dataclass(frozen=True)
class DbRecord:
    icao24: str
    registration: str
    type_code: str | None
    owner: str | None


@dataclass
class AircraftDb:
    by_reg: dict[str, list[DbRecord]] = field(default_factory=dict)
    by_hex: dict[str, DbRecord] = field(default_factory=dict)


def parse_airplane_lines(lines: Iterable[str]) -> tuple[list[dict[str, Any]], int]:
    entities: list[dict[str, Any]] = []
    malformed = 0
    for line in lines:
        if '"schema":"Airplane"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if isinstance(obj, dict) and obj.get("schema") == "Airplane":
            entities.append(obj)
    return entities, malformed


def load_aircraft_db(path: Path) -> AircraftDb:
    opener = gzip.open if str(path).endswith(".gz") else open
    db = AircraftDb()
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.rstrip("\r\n").split(";")
                if len(parts) < 7:
                    continue
                icao = parts[0].strip().lower()
                if not _ICAO_RE.match(icao):
                    continue
                owner = parts[6].strip() or None
                rec = DbRecord(icao, parts[1].strip(), parts[2].strip() or None, owner)
                db.by_hex[icao] = rec
                key = normalize_registration(rec.registration)
                if key:
                    db.by_reg.setdefault(key, []).append(rec)
    except OSError as e:
        raise WatchlistError(f"cannot read aircraft database {path}: {e}") from e
    for recs in db.by_reg.values():
        recs.sort(key=lambda r: r.icao24)
    return db


def _download(client: httpx.Client, url: str, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise WatchlistError(f"GET {url} -> HTTP {resp.status_code}")
            with open(tmp, "wb") as f:
                for chunk in resp.iter_bytes():
                    f.write(chunk)
        os.replace(tmp, dest)
    except httpx.HTTPError as e:
        raise WatchlistError(f"GET {url} failed: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def fetch_inputs(client: httpx.Client, cache_dir: Path) -> tuple[Path, Path, str, datetime]:
    """Download once into cache_dir (existing files are reused). Only Airplane lines of the big file are kept."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    ent_path, ver_path, db_path = (cache_dir / n for n in ("airplanes.jsonl", "airplanes.version", "aircraft.csv.gz"))
    try:
        if not (ent_path.exists() and ver_path.exists()):
            resp = client.get(OPENSANCTIONS_INDEX_URL)
            if resp.status_code != 200:
                raise WatchlistError(f"GET {OPENSANCTIONS_INDEX_URL} -> HTTP {resp.status_code}")
            index = resp.json()
            res = next((r for r in index.get("resources", []) if r.get("name") == "entities.ftm.json"), None)
            if res is None or not res.get("url"):
                raise WatchlistError("OpenSanctions index has no entities.ftm.json resource")
            tmp = ent_path.with_name(ent_path.name + ".tmp")
            kept = 0
            try:
                with client.stream("GET", res["url"]) as r, open(tmp, "w", encoding="utf-8") as out:
                    if r.status_code != 200:
                        raise WatchlistError(f"GET {res['url']} -> HTTP {r.status_code}")
                    for line in r.iter_lines():
                        if '"schema":"Airplane"' in line:
                            out.write(line + "\n")
                            kept += 1
                os.replace(tmp, ent_path)
            finally:
                tmp.unlink(missing_ok=True)
            ver_path.write_text(str(index.get("version") or "unknown"), encoding="utf-8")
            log.info("downloaded %d Airplane lines (version %s)", kept, index.get("version"))
        if not db_path.exists():
            _download(client, AIRCRAFT_DB_URL, db_path)
    except httpx.HTTPError as e:
        raise WatchlistError(f"download failed: {e}") from e
    retrieved_at = datetime.fromtimestamp(ent_path.stat().st_mtime, UTC)
    return ent_path, db_path, ver_path.read_text(encoding="utf-8").strip(), retrieved_at


def _first(values: Any) -> str | None:
    if isinstance(values, list) and values:
        v = str(values[0]).strip()
        return v or None
    return None


def _entity_candidates(props: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Return (registration candidates in order: tail-like names first, then registrationNumber values; hex hints)."""
    cands: list[str] = []
    hints: list[str] = []
    for n in props.get("name") or []:
        n = str(n).strip().upper()
        if any(p.match(n) for p in _TAIL_PATTERNS) and n not in cands:
            cands.append(n)
    for v in props.get("registrationNumber") or []:
        v = str(v).strip()
        if _HEX_RE.match(v):
            if v.lower() not in hints:
                hints.append(v.lower())
        elif v and v.upper() not in cands:
            cands.append(v.upper())
    return cands, hints


def _usable_owner(rec: DbRecord | None) -> str | None:
    if rec is None or rec.owner is None or rec.owner.upper() in _OWNER_JUNK:
        return None
    return rec.owner


def _entity_rows(entity: Mapping[str, Any], db: AircraftDb, retrieved_at: datetime) -> list[dict[str, Any]]:
    props = entity.get("properties") or {}
    cands, hints = _entity_candidates(props)
    if not cands:
        log.warning("entity %s has no registration candidate; skipped", entity.get("id"))
        return []
    names = [str(n).strip().upper() for n in props.get("name") or [] if str(n).strip()]
    base = {
        "entity_id": str(entity.get("id")),
        "name": names[0] if names else None,
        "model": _first(props.get("model")),
        "programs": sorted({str(p) for p in props.get("programId") or []}),
        "countries": sorted({str(c).upper() for c in props.get("country") or []}),
        "source_url": _first(props.get("sourceUrl")),
        "retrieved_at": retrieved_at,
        "synthetic": False,
    }
    rows: list[dict[str, Any]] = []
    seen_norm: set[str] = set()
    for raw in cands:
        norm = normalize_registration(raw)
        if norm is None or norm in seen_norm:
            continue
        seen_norm.add(norm)
        recs, source = db.by_reg.get(norm, []), "tar1090-db"
        if not recs and (alias := registration_alias(norm)):
            recs, source = db.by_reg.get(alias, []), "tar1090-db-alias"
        variants: list[tuple[DbRecord | None, str | None]] = [(r, source) for r in recs] or [(None, None)]
        for rec, src in variants:
            rows.append({
                **base,
                "registration_norm": norm,
                "registration_raw": raw,
                "icao24": rec.icao24 if rec else None,
                "icao24_source": src if rec else None,
                "operator": _usable_owner(rec),
                "type_code": rec.type_code if rec else None,
                "ru_registration": norm.startswith(("RA", "RF")),
            })
    # hex hints: attach to the primary row when it has no hex, else add a row with the primary registration
    primary = rows[0]
    for hint in hints:
        if any(r["icao24"] == hint for r in rows):
            continue
        if primary["icao24"] is None:
            primary["icao24"], primary["icao24_source"] = hint, "opensanctions"
        else:
            rows.append({**primary, "icao24": hint, "icao24_source": "opensanctions", "operator": None, "type_code": None})
    # alias inheritance: exactly one distinct hex -> null-hex rows inherit it
    distinct = {r["icao24"] for r in rows if r["icao24"]}
    if len(distinct) == 1:
        donor = next(r for r in rows if r["icao24"])
        for r in rows:
            if r["icao24"] is None:
                r["icao24"], r["icao24_source"] = donor["icao24"], donor["icao24_source"]
                r["operator"], r["type_code"] = donor["operator"], donor["type_code"]
    return rows


def build_watchlist(
    entities: Sequence[Mapping[str, Any]],
    db: AircraftDb,
    *,
    retrieved_at: datetime,
    min_entities: int = MIN_ENTITIES,
) -> pl.DataFrame:
    if len(entities) < min_entities:
        raise WatchlistSanityError(f"only {len(entities)} Airplane entities parsed, expected at least {min_entities}")
    rows: list[dict[str, Any]] = []
    for e in entities:
        rows.extend(_entity_rows(e, db, retrieved_at))
    df = pl.DataFrame(rows, schema=WATCHLIST_SCHEMA)
    return df.unique(subset=_KEY, keep="first", maintain_order=True).sort(_KEY, nulls_last=True)


def watchlist_path(data_dir: Path) -> Path:
    return Path(data_dir) / "watchlist.parquet"


def _meta_path(data_dir: Path) -> Path:
    return Path(data_dir) / "watchlist.meta.json"


def write_watchlist(df: pl.DataFrame, meta: dict[str, Any], data_dir: Path) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    final = watchlist_path(data_dir)
    tmp = final.with_name(final.name + ".tmp")
    df.write_parquet(tmp, compression="zstd")
    os.replace(tmp, final)
    mfinal = _meta_path(data_dir)
    mtmp = mfinal.with_name(mfinal.name + ".tmp")
    mtmp.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(mtmp, mfinal)
    return final


def load_watchlist(data_dir: Path | None = None) -> pl.DataFrame:
    path = watchlist_path(data_dir if data_dir is not None else get_settings().data_dir)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; run: python -m seclayer.watchlist build")
    return pl.read_parquet(path).cast(WATCHLIST_SCHEMA)


def load_watchlist_meta(data_dir: Path | None = None) -> dict[str, Any] | None:
    """The sidecar as a plain dict, or None when it is missing or unreadable."""
    path = _meta_path(data_dir if data_dir is not None else get_settings().data_dir)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def watchlist_hexes(df: pl.DataFrame | None = None, data_dir: Path | None = None) -> list[str]:
    if df is None:
        df = load_watchlist(data_dir)
    return sorted(set(df.filter(pl.col("icao24").is_not_null())["icao24"].str.to_lowercase().to_list()))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m seclayer.watchlist")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build data/watchlist.parquet")
    b.add_argument("--data-dir", type=Path, default=None)
    b.add_argument("--entities-file", type=Path, default=None)
    b.add_argument("--aircraft-db-file", type=Path, default=None)
    b.add_argument("--min-entities", type=int, default=MIN_ENTITIES)
    b.add_argument("--log-level", default="INFO")
    args = ap.parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(message)s")
    data_dir = (args.data_dir or get_settings().data_dir).expanduser().resolve()

    try:
        version, ent_path, db_path = "local-file", args.entities_file, args.aircraft_db_file
        retrieved_at = utcnow()
        if ent_path is not None:
            try:
                retrieved_at = datetime.fromtimestamp(ent_path.stat().st_mtime, UTC)
            except OSError as e:
                raise WatchlistError(f"cannot read entities file {ent_path}: {e}") from e
        if ent_path is None or db_path is None:
            with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as client:
                d_ent, d_db, d_ver, d_ret = fetch_inputs(client, data_dir / "cache" / "watchlist")
            if ent_path is None:
                ent_path, version, retrieved_at = d_ent, d_ver, d_ret
            db_path = db_path or d_db
        try:
            with open(ent_path, encoding="utf-8") as f:
                entities, malformed = parse_airplane_lines(f)
        except OSError as e:
            raise WatchlistError(f"cannot read entities file {ent_path}: {e}") from e
        if malformed:
            log.warning("%d malformed Airplane lines skipped", malformed)
        db = load_aircraft_db(db_path)
        df = build_watchlist(entities, db, retrieved_at=retrieved_at, min_entities=args.min_entities)
    except WatchlistSanityError as e:
        print(f"watchlist: {e}", file=sys.stderr)
        return 4
    except WatchlistError as e:
        print(f"watchlist: {e}", file=sys.stderr)
        return 3

    n_hex = df.filter(pl.col("icao24").is_not_null())["entity_id"].n_unique()
    sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    meta = {
        "built_at": utcnow().isoformat().replace("+00:00", "Z"),
        "opensanctions_version": version,
        "opensanctions_url": OPENSANCTIONS_INDEX_URL,
        "opensanctions_license": OPENSANCTIONS_LICENSE,
        "opensanctions_retrieved_at": retrieved_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "aircraft_db_url": AIRCRAFT_DB_URL,
        "aircraft_db_sha256": sha,
        "aircraft_db_license": AIRCRAFT_DB_LICENSE,
        "entities": len(entities),
        "rows": df.height,
        "entities_with_icao24": n_hex,
    }
    path = write_watchlist(df, meta, data_dir)
    print(f"watchlist: {len(entities)} entities, {df.height} rows, {n_hex} with icao24 -> {path}")
    return 0
