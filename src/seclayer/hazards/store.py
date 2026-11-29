"""Read-only HazardStore over data/hazards.parquet (T35a) and the shared atomic Parquet writer.

The store keeps an immutable snapshot; `reload_if_changed()` swaps it when the file's mtime/size changes. A
missing, unreadable or corrupt file is an empty store (never raises). Status is recomputed on every read from
`ref_at` / `is_current` with the store clock, so it stays right between fetches. Geometry is kept as a JSON
string per row and parsed lazily (only for `near` distances, `get` and `include_geometry=True`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import h3
import polars as pl

from seclayer.config import Settings
from seclayer.facilities.store import KM_PER_DEG, write_frame
from seclayer.hazards.geometry import (
    bbox_intersects,
    distance_km_to_geometry,
)
from seclayer.hazards.model import (
    KINDS,
    Hazard,
    HazardHit,
    HazardQuery,
    HazardRecord,
    HazardSource,
    Kind,
    Status,
    compute_status,
    to_iso_z,
)
from seclayer.models import utcnow

logger = logging.getLogger(__name__)

META_NAME = "hazards_meta.json"
_STATUS_RANK = {"active": 0, "recent": 1, "past": 2}
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)

_DT = pl.Datetime("us", "UTC")
SCHEMA: dict[str, Any] = {
    "id": pl.Utf8, "kind": pl.Utf8, "name": pl.Utf8, "geometry_json": pl.Utf8,
    "lon": pl.Float64, "lat": pl.Float64, "h3": pl.Utf8,
    "min_lon": pl.Float64, "min_lat": pl.Float64, "max_lon": pl.Float64, "max_lat": pl.Float64,
    "country": pl.Utf8, "severity": pl.Utf8, "area_ha": pl.Float64,
    "observed_at": _DT, "updated_at": _DT, "ref_at": _DT, "is_current": pl.Boolean,
    "source_name": pl.Utf8, "source_license": pl.Utf8, "source_url": pl.Utf8, "source_retrieved_at": _DT,
}
_REQUIRED = ("id", "kind", "name", "lon", "lat", "min_lon", "min_lat", "max_lon", "max_lat",
             "observed_at", "ref_at", "source_name")


# --------------------------------------------------------------------------- writing


def record_to_row(rec: HazardRecord) -> dict[str, Any]:
    h = rec.hazard
    return {
        "id": h.id, "kind": h.kind, "name": h.name,
        "geometry_json": json.dumps(h.geometry, separators=(",", ":")) if h.geometry is not None else None,
        "lon": h.point[0], "lat": h.point[1], "h3": h.h3,
        "min_lon": h.bbox[0], "min_lat": h.bbox[1], "max_lon": h.bbox[2], "max_lat": h.bbox[3],
        "country": h.country, "severity": h.severity, "area_ha": h.area_ha,
        "observed_at": h.observed_at, "updated_at": h.updated_at, "ref_at": rec.ref_at,
        "is_current": rec.is_current,
        "source_name": h.source.name, "source_license": h.source.license, "source_url": h.source.url,
        "source_retrieved_at": h.source.retrieved_at,
    }


def records_frame(records: Sequence[HazardRecord]) -> pl.DataFrame:
    """Frame in the stored schema, sorted by id."""
    rows = [record_to_row(r) for r in sorted(records, key=lambda r: r.hazard.id)]
    return pl.DataFrame(rows, schema=SCHEMA, orient="row") if rows else pl.DataFrame(schema=SCHEMA)


def write_records(path: Path, records: Sequence[HazardRecord]) -> None:
    """Atomic write (unique tmp in the same dir, fsync, os.replace; tmp removed on error), zstd, sorted by id.
    Writes the file even when `records` is empty (schema only)."""
    write_frame(Path(path), records_frame(records))


def _read_frame(path: Path) -> list[dict[str, Any]]:
    df = pl.read_parquet(path)
    for col, dtype in SCHEMA.items():
        if col not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=dtype).alias(col))
    rows = df.select(list(SCHEMA)).to_dicts()
    good = []
    for r in rows:
        if any(r[c] is None for c in _REQUIRED) or r["kind"] not in KINDS:
            logger.debug("hazards: skipping malformed row %r", r.get("id"))
            continue
        if r["source_name"] not in ("EFFIS", "GDACS", "CEMS-RM"):
            continue
        r["updated_at"] = r["updated_at"] or r["observed_at"]
        r["source_retrieved_at"] = r["source_retrieved_at"] or r["updated_at"]
        r["source_license"] = r["source_license"] or ""
        if r["h3"] is None:
            r["h3"] = h3.latlng_to_cell(r["lat"], r["lon"], 7)
        good.append(r)
    return good


def _row_hazard(row: dict[str, Any], status: Status, geometry: dict | None) -> Hazard:
    return Hazard(
        id=row["id"], kind=row["kind"], status=status, name=row["name"], geometry=geometry,
        point=(row["lon"], row["lat"]), h3=row["h3"],
        bbox=(row["min_lon"], row["min_lat"], row["max_lon"], row["max_lat"]),
        country=row["country"], severity=row["severity"], area_ha=row["area_ha"],
        observed_at=row["observed_at"], updated_at=row["updated_at"],
        source=HazardSource(name=row["source_name"], license=row["source_license"], url=row["source_url"],
                            retrieved_at=row["source_retrieved_at"]),
    )


def _parse_geom(row: dict[str, Any]) -> dict | None:
    gj = row["geometry_json"]
    if not gj:
        return None
    try:
        g = json.loads(gj)
        return g if isinstance(g, dict) else None
    except ValueError:
        return None


def read_records(path: Path, now: datetime | None = None) -> list[HazardRecord]:
    """All records of the Parquet file (geometry included; status computed at `now`, default the real clock).
    Missing or corrupt file gives []. Never raises."""
    try:
        rows = _read_frame(Path(path))
        at = now or utcnow()
        return [
            HazardRecord(
                hazard=_row_hazard(r, compute_status(r["ref_at"], bool(r["is_current"]), at), _parse_geom(r)),
                ref_at=r["ref_at"], is_current=bool(r["is_current"]),
            )
            for r in rows
        ]
    except Exception as exc:
        logger.debug("hazards file %s unreadable (%s)", path, exc)
        return []


# --------------------------------------------------------------------------- snapshot


@dataclass(frozen=True)
class _Snapshot:
    """Immutable view of the file (the geometry cache is a lazily filled memo)."""

    rows: tuple[dict[str, Any], ...] = ()
    index: dict[str, int] = field(default_factory=dict)
    geoms: dict[int, dict | None] = field(default_factory=dict)

    def geom(self, i: int) -> dict | None:
        if i not in self.geoms:
            self.geoms[i] = _parse_geom(self.rows[i])
        return self.geoms[i]


def _load_snapshot(path: Path) -> _Snapshot:
    rows = _read_frame(path)
    return _Snapshot(rows=tuple(rows), index={r["id"]: i for i, r in enumerate(rows)})


def _fingerprint(q: HazardQuery) -> str:
    canon = {
        "kinds": sorted(q.kinds) if q.kinds else None,
        "statuses": sorted(q.statuses) if q.statuses else None,
        "country": q.country.upper() if q.country else None,
        "bbox": list(q.bbox) if q.bbox else None,
        "near": list(q.near) if q.near else None,
        "radius_km": q.radius_km if q.near else None,
    }
    return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:8]


def _encode_cursor(key: tuple, fp: str) -> str:
    return base64.urlsafe_b64encode(json.dumps({"k": list(key), "f": fp}, separators=(",", ":")).encode()).decode()


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _decode_cursor(cursor: str, fp: str, near: bool) -> tuple:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        k, cfp = data["k"], data["f"]
        if cfp != fp or not isinstance(k, list):
            raise ValueError
        if near:
            ok = len(k) == 2 and _is_num(k[0]) and isinstance(k[1], str)
        else:
            ok = len(k) == 4 and all(_is_int(x) for x in k[:3]) and isinstance(k[3], str)
        if not ok:
            raise ValueError
    except Exception:
        raise ValueError("invalid_cursor") from None
    return tuple(k)


class HazardStore:
    def __init__(self, path: Path, *, now: Callable[[], datetime] = utcnow) -> None:
        self._path = Path(path)
        self._now = now
        self._lock = threading.RLock()
        self._snap = _Snapshot()
        self._sig: tuple[int, int] | None = None
        self._loader = _load_snapshot
        self._warned_sig: tuple[int, int] | None = None
        self.reload_if_changed()

    @classmethod
    def from_settings(cls, settings: Settings) -> HazardStore:
        return cls(settings.data_dir / "hazards.parquet")

    @property
    def path(self) -> Path:
        return self._path

    def __len__(self) -> int:
        return len(self._snap.rows)

    # ------------------------------------------------------------------ loading

    def reload_if_changed(self) -> None:
        """One stat; swap the snapshot when mtime_ns/size changed. Never raises."""
        try:
            st = os.stat(self._path)
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig == self._sig:
            return
        with self._lock:
            if sig == self._sig:
                return
            snap = _Snapshot()
            if sig is not None:
                try:
                    snap = self._loader(self._path)
                except Exception as exc:
                    if self._warned_sig != sig:
                        logger.warning("hazards file %s unreadable (%s); using empty store", self._path, exc)
                        self._warned_sig = sig
            self._snap = snap
            self._sig = sig

    def meta(self) -> dict:
        try:
            data = json.loads((self._path.parent / META_NAME).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # ------------------------------------------------------------------ queries

    def get(self, id: str) -> Hazard | None:
        snap = self._snap
        i = snap.index.get(id)
        if i is None:
            return None
        r = snap.rows[i]
        return _row_hazard(r, compute_status(r["ref_at"], bool(r["is_current"]), self._now()), snap.geom(i))

    def _select(self, q: HazardQuery, snap: _Snapshot, now: datetime) -> list[tuple[tuple, int, Status, float | None]]:
        """Matching rows as (sort key, row index, status, distance_km), sorted by key."""
        kinds = set(q.kinds) if q.kinds else None
        statuses = set(q.statuses) if q.statuses else None
        country = q.country.upper() if q.country else None
        if q.near:
            lon0, lat0 = q.near
            pad = q.radius_km * 1.02 + 1e-3  # margin for projection error (see geometry.py)
            dlat = pad / KM_PER_DEG
            dlon = pad / (KM_PER_DEG * max(math.cos(math.radians(lat0)), 1e-6))
        out: list[tuple[tuple, int, Status, float | None]] = []
        for i, r in enumerate(snap.rows):
            if kinds is not None and r["kind"] not in kinds:
                continue
            if country is not None and r["country"] != country:
                continue
            status = compute_status(r["ref_at"], bool(r["is_current"]), now)
            if statuses is not None and status not in statuses:
                continue
            if q.since is not None and r["ref_at"] < q.since:
                continue
            hbox = (r["min_lon"], r["min_lat"], r["max_lon"], r["max_lat"])
            if q.bbox is not None and not bbox_intersects(hbox, q.bbox):
                continue
            if q.near:
                if not (hbox[0] - dlon <= lon0 <= hbox[2] + dlon and hbox[1] - dlat <= lat0 <= hbox[3] + dlat):
                    continue
                g = snap.geom(i) or {"type": "Point", "coordinates": [r["lon"], r["lat"]]}
                d = round(distance_km_to_geometry(lon0, lat0, g), 3)
                if d > q.radius_km:
                    continue
                out.append(((d, r["id"]), i, status, d))
            else:
                obs_us = (r["observed_at"] - _EPOCH) // _US
                key = (_STATUS_RANK[status], _SEVERITY_RANK.get(r["severity"], 3), -obs_us, r["id"])
                out.append((key, i, status, None))
        out.sort(key=lambda t: t[0])
        return out

    def _hit(self, snap: _Snapshot, i: int, status: Status, d: float | None, geometry: bool) -> HazardHit:
        return HazardHit(hazard=_row_hazard(snap.rows[i], status, snap.geom(i) if geometry else None),
                         distance_km=d)

    def query(self, q: HazardQuery, *, include_geometry: bool = False) -> tuple[list[HazardHit], str | None]:
        """One page in the defined order (see module docs / spec); `next_cursor` is a keyset cursor.
        Without `near`: status rank, severity rank (high first, null last), observed_at desc, id.
        With `near`: (distance_km, id). A malformed or stale cursor raises ValueError("invalid_cursor")."""
        fp = _fingerprint(q)
        after = _decode_cursor(q.cursor, fp, q.near is not None) if q.cursor else None
        snap = self._snap
        if not snap.rows:
            return [], None
        matched = self._select(q, snap, self._now())
        if after is not None:
            matched = [m for m in matched if m[0] > after]
        page = matched[: q.limit]
        hits = [self._hit(snap, i, s, d, include_geometry) for _, i, s, d in page]
        nxt = _encode_cursor(page[-1][0], fp) if len(matched) > q.limit else None
        return hits, nxt

    def nearest(
        self,
        point: tuple[float, float],
        radius_km: float = 50,
        limit: int = 10,
        kinds: Sequence[Kind] | None = None,
        statuses: Sequence[Status] | None = None,
    ) -> list[HazardHit]:
        """Hazards within `radius_km` of `point`, sorted by (distance_km, id), without geometry."""
        q = HazardQuery(kinds=list(kinds) if kinds else None, statuses=list(statuses) if statuses else None,
                        near=point, radius_km=radius_km)
        snap = self._snap
        if not snap.rows:
            return []
        return [self._hit(snap, i, s, d, False) for _, i, s, d in self._select(q, snap, self._now())[:max(limit, 0)]]

    def coverage(self) -> dict:
        """Counts at the store clock plus the meta `sources`; `retrieved_at` is the max `last_ok_at` over the
        meta sources (None when there is no meta or no source ever succeeded), so T36 can use it as "loaded"."""
        meta = self.meta()
        sources = meta.get("sources") if isinstance(meta.get("sources"), dict) else {}
        oks: list[datetime] = []
        for s in sources.values():
            ts = s.get("last_ok_at") if isinstance(s, dict) else None
            if isinstance(ts, str):
                try:
                    oks.append(datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC))
                except ValueError:
                    continue
        retrieved_at = to_iso_z(max(oks)) if oks else None
        snap = self._snap
        if not snap.rows and retrieved_at is None:
            return {"retrieved_at": None, "total": 0,
                    "counts": {"by_kind": {}, "by_status": {}, "by_source": {}}, "sources": {}}
        now = self._now()
        by_kind: dict[str, int] = {}
        by_status: dict[str, int] = {}
        by_source: dict[str, int] = {}
        for r in snap.rows:
            st = compute_status(r["ref_at"], bool(r["is_current"]), now)
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            by_status[st] = by_status.get(st, 0) + 1
            by_source[r["source_name"]] = by_source.get(r["source_name"], 0) + 1
        return {"retrieved_at": retrieved_at, "total": len(snap.rows),
                "counts": {"by_kind": by_kind, "by_status": by_status, "by_source": by_source},
                "sources": sources}
