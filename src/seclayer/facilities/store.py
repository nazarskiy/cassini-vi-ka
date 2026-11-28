"""Read-only FacilityStore over data/facilities.parquet (T28) and the shared atomic Parquet writer.

The store keeps an immutable snapshot; `reload_if_changed()` swaps it when the file's mtime/size changes.
A missing, unreadable or corrupt file is an empty store (never raises).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import math
import os
import threading
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl

from seclayer.config import Settings
from seclayer.facilities.model import (
    KINDS,
    Address,
    Facility,
    FacilityHit,
    FacilityQuery,
    FacilitySource,
    Kind,
    to_iso_z,
)

logger = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6371.0088
KM_PER_DEG = 111.195
META_NAME = "facilities_meta.json"
_KIND_RANK = {k: i for i, k in enumerate(KINDS)}

SCHEMA: dict[str, Any] = {
    "id": pl.Utf8, "kind": pl.Utf8, "name": pl.Utf8, "name_en": pl.Utf8,
    "lon": pl.Float64, "lat": pl.Float64, "h3": pl.Utf8, "country": pl.Utf8,
    "addr_street": pl.Utf8, "addr_housenumber": pl.Utf8, "addr_postcode": pl.Utf8, "addr_city": pl.Utf8,
    "operator": pl.Utf8, "operator_type": pl.Utf8, "phone": pl.Utf8, "website": pl.Utf8, "email": pl.Utf8,
    "opening_hours": pl.Utf8, "wikidata": pl.Utf8, "subtype": pl.Utf8,
    "specialities": pl.List(pl.Utf8), "speciality_source": pl.Utf8,
    "emergency": pl.Boolean, "beds": pl.Int32, "helipad": pl.Boolean, "description": pl.Utf8,
    "source_osm_id": pl.Utf8, "source_retrieved_at": pl.Datetime("us", "UTC"),
    "region_ids": pl.List(pl.Utf8),
}


def strip_accents(text: str) -> str:
    """Accent-stripped lower-case text (NFKD)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


# --------------------------------------------------------------------------- writing


def facility_to_row(f: Facility, region_ids: Sequence[str]) -> dict[str, Any]:
    return {
        "id": f.id, "kind": f.kind, "name": f.name, "name_en": f.name_en,
        "lon": f.point[0], "lat": f.point[1], "h3": f.h3, "country": f.country,
        "addr_street": f.address.street, "addr_housenumber": f.address.housenumber,
        "addr_postcode": f.address.postcode, "addr_city": f.address.city,
        "operator": f.operator, "operator_type": f.operator_type, "phone": f.phone,
        "website": f.website, "email": f.email, "opening_hours": f.opening_hours,
        "wikidata": f.wikidata, "subtype": f.subtype,
        "specialities": list(f.specialities) if f.specialities is not None else None,
        "speciality_source": f.speciality_source, "emergency": f.emergency, "beds": f.beds,
        "helipad": f.helipad, "description": f.description,
        "source_osm_id": f.source.osm_id, "source_retrieved_at": f.source.retrieved_at,
        "region_ids": list(region_ids),
    }


def facilities_frame(facilities: Sequence[Facility], region_ids: Sequence[Sequence[str]] | None = None) -> pl.DataFrame:
    """Flattened frame sorted by id. `region_ids[i]` belongs to `facilities[i]`; default ["test"]."""
    if region_ids is not None and len(region_ids) != len(facilities):
        raise ValueError("region_ids must have one entry per facility")
    pairs = sorted(
        zip(facilities, region_ids if region_ids is not None else [["test"]] * len(facilities), strict=True),
        key=lambda p: p[0].id,
    )
    rows = [facility_to_row(f, r) for f, r in pairs]
    return pl.DataFrame(rows, schema=SCHEMA, orient="row") if rows else pl.DataFrame(schema=SCHEMA)


def write_parquet(path: Path, facilities: Sequence[Facility], region_ids: Sequence[Sequence[str]] | None = None) -> None:
    """Atomic write (unique tmp in the same dir, fsync, os.replace); tmp removed if anything raises."""
    write_frame(path, facilities_frame(facilities, region_ids))


def write_frame(path: Path, df: pl.DataFrame) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        df.write_parquet(tmp, compression="zstd")
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


_write_parquet = write_parquet  # name used by the spec


def row_to_facility(row: dict[str, Any]) -> Facility:
    return Facility(
        id=row["id"], kind=row["kind"], name=row["name"], name_en=row.get("name_en"),
        point=(row["lon"], row["lat"]), h3=row["h3"], country=row.get("country"),
        address=Address(
            street=row.get("addr_street"), housenumber=row.get("addr_housenumber"),
            postcode=row.get("addr_postcode"), city=row.get("addr_city"),
        ),
        operator=row.get("operator"), operator_type=row.get("operator_type"),
        phone=row.get("phone"), website=row.get("website"), email=row.get("email"),
        opening_hours=row.get("opening_hours"), wikidata=row.get("wikidata"),
        subtype=row["subtype"], specialities=row.get("specialities"),
        speciality_source=row.get("speciality_source"), emergency=row.get("emergency"),
        beds=row.get("beds"), helipad=row.get("helipad"), description=row["description"],
        source=FacilitySource(osm_id=row["source_osm_id"], retrieved_at=row["source_retrieved_at"]),
    )


# --------------------------------------------------------------------------- snapshot


@dataclass(frozen=True)
class _Snapshot:
    """Immutable view of the file; never mutated after construction."""

    rows: tuple[dict[str, Any], ...] = ()
    name_key: tuple[str, ...] = ()
    specs: tuple[frozenset[str], ...] = ()
    order: tuple[int, ...] = ()  # row indices by (kind rank, accent-stripped name, id)
    index: dict[str, int] = field(default_factory=dict)
    retrieved_at: str | None = None
    counts: dict[str, dict[str, int]] = field(default_factory=dict)


def _build_snapshot(df: pl.DataFrame) -> _Snapshot:
    for col, dtype in SCHEMA.items():
        if col not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=dtype).alias(col))
    df = df.select(list(SCHEMA)).with_columns(
        pl.col("lon").cast(pl.Float64), pl.col("lat").cast(pl.Float64), pl.col("beds").cast(pl.Int32)
    )
    rows = df.to_dicts()
    if not rows:
        return _Snapshot()
    name_key = tuple(
        strip_accents(" ".join(x for x in (r["name"], r["name_en"], r["addr_city"]) if x)) for r in rows
    )
    sort_keys = [(_KIND_RANK.get(r["kind"], 99), strip_accents(r["name"]), r["id"]) for r in rows]
    order = tuple(sorted(range(len(rows)), key=sort_keys.__getitem__))
    counts: dict[str, dict[str, int]] = {}
    for r in rows:
        c = counts.setdefault(r["kind"], {})
        key = r["country"] or "??"
        c[key] = c.get(key, 0) + 1
    ts = [r["source_retrieved_at"] for r in rows if r["source_retrieved_at"] is not None]
    return _Snapshot(
        rows=tuple(rows),
        name_key=name_key,
        specs=tuple(frozenset(r["specialities"] or ()) for r in rows),
        order=order,
        index={r["id"]: i for i, r in enumerate(rows)},
        retrieved_at=to_iso_z(max(ts)) if ts else None,
        counts=counts,
    )


def _load_snapshot(path: Path) -> _Snapshot:
    """Read the Parquet file; empty snapshot on any failure (logged by the caller)."""
    return _build_snapshot(pl.read_parquet(path))


def _fingerprint(q: FacilityQuery) -> str:
    canon = {
        "kinds": sorted(q.kinds) if q.kinds else None,
        "country": q.country.upper() if q.country else None,
        "bbox": list(q.bbox) if q.bbox else None,
        "near": list(q.near) if q.near else None,
        "radius_km": q.radius_km if q.near else None,
        "specialities": sorted(q.specialities) if q.specialities else None,
        "emergency": q.emergency,
        "q": q.q,
    }
    return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:8]


def _encode_cursor(offset: int, fp: str) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset, "f": fp}, separators=(",", ":")).encode()).decode()


def _decode_cursor(cursor: str, fp: str) -> int:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        offset, cfp = data["o"], data["f"]
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 or cfp != fp:
            raise ValueError
    except Exception:
        raise ValueError("invalid_cursor") from None
    return offset


class FacilityStore:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._snap = _Snapshot()
        self._sig: tuple[int, int] | None = None
        self._loader = _load_snapshot
        self._warned_sig: tuple[int, int] | None = None
        self.reload_if_changed()

    @classmethod
    def from_settings(cls, settings: Settings) -> FacilityStore:
        return cls(settings.data_dir / "facilities.parquet")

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
                        logger.warning("facilities file %s unreadable (%s); using empty store", self._path, exc)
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

    def get(self, id: str) -> Facility | None:
        snap = self._snap
        i = snap.index.get(id)
        return row_to_facility(snap.rows[i]) if i is not None else None

    def query(self, q: FacilityQuery) -> tuple[list[FacilityHit], str | None]:
        snap = self._snap
        n = len(snap.rows)
        fp = _fingerprint(q)
        offset = _decode_cursor(q.cursor, fp) if q.cursor else 0
        if n == 0:
            return [], None
        kinds = set(q.kinds) if q.kinds else None
        country = q.country.upper() if q.country else None
        want = frozenset(q.specialities) if q.specialities else None
        toks = strip_accents(q.q).split() if q.q else []
        rows = snap.rows

        def keep(i: int) -> bool:
            r = rows[i]
            if kinds is not None and r["kind"] not in kinds:
                return False
            if country is not None and r["country"] != country:
                return False
            if q.bbox is not None:
                min_lon, min_lat, max_lon, max_lat = q.bbox
                if not (min_lon <= r["lon"] <= max_lon and min_lat <= r["lat"] <= max_lat):
                    return False
            if q.emergency is not None and r["emergency"] is not q.emergency:
                return False
            if want is not None and not (snap.specs[i] & want):
                return False
            return all(t in snap.name_key[i] for t in toks)

        dist: dict[int, float] | None = None
        if q.near:
            lon0, lat0 = q.near
            dlat = q.radius_km / KM_PER_DEG
            dlon = q.radius_km / (KM_PER_DEG * max(math.cos(math.radians(lat0)), 1e-6))
            found: list[tuple[float, str, int]] = []
            for i, r in enumerate(rows):
                if abs(r["lat"] - lat0) > dlat or abs(r["lon"] - lon0) > dlon or not keep(i):
                    continue
                d = round(haversine_km(lon0, lat0, r["lon"], r["lat"]), 3)
                if d <= q.radius_km:
                    found.append((d, r["id"], i))
            found.sort()
            idx = [i for _, _, i in found]
            dist = {i: d for d, _, i in found}
        else:
            idx = [i for i in snap.order if keep(i)]
        page = idx[offset : offset + q.limit]
        hits = [
            FacilityHit(
                facility=row_to_facility(rows[i]),
                distance_km=dist[i] if dist is not None else None,
            )
            for i in page
        ]
        nxt = _encode_cursor(offset + q.limit, fp) if offset + q.limit < len(idx) else None
        return hits, nxt

    def nearest(
        self,
        point: tuple[float, float],
        radius_km: float = 25,
        per_kind: int = 3,
        kinds: Sequence[Kind] | None = None,
    ) -> dict[str, list[FacilityHit]]:
        if not 0 < radius_km <= 100:
            raise ValueError("radius_km must be in (0, 100]")
        snap = self._snap
        out: dict[str, list[FacilityHit]] = {}
        wanted = list(kinds) if kinds is not None else list(KINDS)
        for kind in wanted:
            hits: list[FacilityHit] = []
            if snap.rows and per_kind > 0:
                hits, _ = self.query(FacilityQuery(kinds=[kind], near=point, radius_km=radius_km, limit=500))
                if kind == "hospital":
                    hits = sorted(
                        hits,
                        key=lambda h: (h.facility.emergency is not True, h.distance_km, h.facility.id),
                    )
                hits = hits[:per_kind]
            out[kind] = hits
        return out

    def coverage(self) -> dict:
        snap = self._snap
        if not snap.rows:
            return {"retrieved_at": None, "regions": [], "counts": {}, "total": 0}
        regions = [
            {k: r.get(k) for k in ("id", "kind", "status", "counts", "fetched_at")}
            for r in (self.meta().get("regions") or [])
            if isinstance(r, dict)
        ]
        return {
            "retrieved_at": snap.retrieved_at,
            "regions": regions,
            "counts": {k: dict(v) for k, v in snap.counts.items()},
            "total": len(snap.rows),
        }
