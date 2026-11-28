"""Append-only Parquet event store, queried with Polars."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import h3
import polars as pl
from ulid import ULID

from .filters import EventFilter
from .models import H3_RESOLUTION, Event, is_valid_event_id

if TYPE_CHECKING:
    from .config import Settings

DEFAULT_LIMIT: int = 50
MAX_LIMIT: int = 500

_DT = pl.Datetime("us", "UTC")

EVENT_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "id": pl.Utf8,
    "type": pl.Utf8,
    "domain": pl.Utf8,
    "time_start": _DT,
    "time_end": _DT,
    "detected_at": _DT,
    "h3": pl.Utf8,
    **{f"h3_r{r}": pl.Utf8 for r in range(H3_RESOLUTION)},
    "lon": pl.Float64,
    "lat": pl.Float64,
    "geometry_json": pl.Utf8,
    "subject_kind": pl.Utf8,
    "subject_icao24": pl.Utf8,
    "subject_registration": pl.Utf8,
    "subject_callsign": pl.Utf8,
    "subject_type_code": pl.Utf8,
    "subject_operator": pl.Utf8,
    "subject_airfield": pl.Utf8,
    "subject_mmsi": pl.Utf8,
    "subject_imo": pl.Utf8,
    "subject_name": pl.Utf8,
    "subject_flag": pl.Utf8,
    "subject_port": pl.Utf8,
    "score": pl.Float64,
    "confidence": pl.Float64,
    "baseline_metric": pl.Utf8,
    "baseline_observed": pl.Float64,
    "baseline_expected": pl.Float64,
    "baseline_ratio": pl.Float64,
    "baseline_window_days": pl.Int32,
    "summary": pl.Utf8,
    "evidence_json": pl.Utf8,
    "provenance_json": pl.Utf8,
    "related_json": pl.Utf8,
}

_SUBJECT_FIELDS = ("icao24", "registration", "callsign", "type_code", "operator", "airfield",
                   "mmsi", "imo", "name", "flag", "port")


def _scan(files: Sequence[Path]) -> pl.LazyFrame:
    """The only way the store opens event Parquet files (old files lack the newer columns)."""
    return pl.scan_parquet(files, schema=EVENT_SCHEMA, missing_columns="insert")


class InvalidCursorError(ValueError):
    """Bad cursor string."""


class EventPage(NamedTuple):
    items: list[Event]
    next_cursor: str | None


def event_to_row(event: Event) -> dict[str, Any]:
    cell = event.location.h3
    row: dict[str, Any] = {
        "id": event.id,
        "type": event.type.value,
        "domain": event.domain,
        "time_start": event.time.start,
        "time_end": event.time.end,
        "detected_at": event.time.detected_at,
        "h3": cell,
    }
    for r in range(H3_RESOLUTION):
        row[f"h3_r{r}"] = h3.cell_to_parent(cell, r)
    row["lon"] = event.location.point[0]
    row["lat"] = event.location.point[1]
    geom = event.location.geometry
    row["geometry_json"] = None if geom is None else json.dumps(geom, separators=(",", ":"))
    row["subject_kind"] = event.subject.kind.value
    for name in _SUBJECT_FIELDS:
        row[f"subject_{name}"] = getattr(event.subject, name)
    row["score"] = event.score
    row["confidence"] = event.confidence
    b = event.baseline
    row["baseline_metric"] = None if b is None else b.metric
    row["baseline_observed"] = None if b is None else b.observed
    row["baseline_expected"] = None if b is None else b.expected
    row["baseline_ratio"] = None if b is None else b.ratio
    row["baseline_window_days"] = None if b is None else b.window_days
    row["summary"] = event.summary
    row["evidence_json"] = json.dumps([e.model_dump(mode="json") for e in event.evidence])
    row["provenance_json"] = event.provenance.model_dump_json()
    row["related_json"] = json.dumps(event.related)
    return row


def row_to_event(row: Mapping[str, Any]) -> Event:
    baseline = None
    if row["baseline_metric"] is not None:
        baseline = {
            "metric": row["baseline_metric"],
            "observed": row["baseline_observed"],
            "expected": row["baseline_expected"],
            "ratio": row["baseline_ratio"],
            "window_days": row["baseline_window_days"],
        }
    geom = row["geometry_json"]
    data = {
        "id": row["id"],
        "type": row["type"],
        "domain": row["domain"],
        "time": {"start": row["time_start"], "end": row["time_end"], "detected_at": row["detected_at"]},
        "location": {
            "h3": row["h3"],
            "point": (row["lon"], row["lat"]),
            "geometry": None if geom is None else json.loads(geom),
        },
        "subject": {"kind": row["subject_kind"], **{n: row[f"subject_{n}"] for n in _SUBJECT_FIELDS}},
        "score": row["score"],
        "confidence": row["confidence"],
        "baseline": baseline,
        "summary": row["summary"],
        "evidence": json.loads(row["evidence_json"]),
        "provenance": json.loads(row["provenance_json"]),
        "related": json.loads(row["related_json"]),
    }
    return Event.model_validate(data)


def _filter_expr(flt: EventFilter | None) -> pl.Expr:
    exprs: list[pl.Expr] = []
    if flt is not None:
        if flt.type is not None:
            exprs.append(pl.col("type").is_in([t.value for t in flt.type]))
        if flt.airfield is not None:
            exprs.append(pl.col("subject_airfield").is_in(flt.airfield).fill_null(False))
        if flt.icao24 is not None:
            exprs.append(pl.col("subject_icao24").is_in(flt.icao24).fill_null(False))
        if flt.domain is not None:
            exprs.append(pl.col("domain").is_in(list(flt.domain)))
        if flt.port is not None:
            exprs.append(pl.col("subject_port").is_in(flt.port).fill_null(False))
        if flt.mmsi is not None:
            exprs.append(pl.col("subject_mmsi").is_in(flt.mmsi).fill_null(False))
        if flt.imo is not None:
            exprs.append(pl.col("subject_imo").is_in(flt.imo).fill_null(False))
        if flt.h3 is not None:
            by_res: dict[int, list[str]] = {}
            for cell in flt.h3:
                by_res.setdefault(h3.get_resolution(cell), []).append(cell)
            parts = []
            for r, cells in by_res.items():
                col = "h3" if r == H3_RESOLUTION else f"h3_r{r}"
                parts.append(pl.col(col).is_in(cells))
            exprs.append(pl.any_horizontal(parts))
        if flt.bbox is not None:
            b = flt.bbox
            exprs.append(pl.col("lat").is_between(b.min_lat, b.max_lat, closed="both"))
            exprs.append(pl.col("lon").is_between(b.min_lon, b.max_lon, closed="both"))
        if flt.since is not None:
            exprs.append(pl.col("time_end") >= pl.lit(flt.since, dtype=_DT))
        if flt.until is not None:
            exprs.append(pl.col("time_start") <= pl.lit(flt.until, dtype=_DT))
        if flt.min_score is not None:
            exprs.append(pl.col("score") >= flt.min_score)
        if flt.min_confidence is not None:
            exprs.append(pl.col("confidence") >= flt.min_confidence)
    if not exprs:
        return pl.lit(True)
    return pl.all_horizontal(exprs)


class EventStore:
    def __init__(self, events_dir: Path) -> None:
        self.events_dir = Path(events_dir)
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self._thread_lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> EventStore:
        if settings is None:
            from .config import get_settings

            settings = get_settings()
        return cls(settings.events_dir)

    # ---- files -------------------------------------------------------
    def _files(self) -> list[Path]:
        return sorted(self.events_dir.glob("dt=*/part-*.parquet"))

    def _partition_dir(self, d: date) -> Path:
        return self.events_dir / f"dt={d.isoformat()}"

    # ---- writes ------------------------------------------------------
    def append(self, events: Sequence[Event]) -> int:
        return len(self.append_new(events))

    def append_new(self, events: Sequence[Event]) -> list[Event]:
        """Append events and return the exact subset committed by this call."""
        if not events:
            return []
        with self._thread_lock:
            lock_path = self.events_dir / ".writer.lock"
            with open(lock_path, "a+b") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    return self._append_locked(events)
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _append_locked(self, events: Sequence[Event]) -> list[Event]:
        unique: dict[str, Event] = {}
        for e in events:
            unique.setdefault(e.id, e)
        by_part: dict[date, list[Event]] = {}
        for e in unique.values():
            by_part.setdefault(e.partition_date, []).append(e)

        inserted: list[Event] = []
        for part_date, evs in by_part.items():
            pdir = self._partition_dir(part_date)
            existing_files = sorted(pdir.glob("part-*.parquet")) if pdir.exists() else []
            if existing_files:
                existing = set(_scan(existing_files).select("id").collect()["id"].to_list())
                evs = [e for e in evs if e.id not in existing]
            if not evs:
                continue
            evs.sort(key=lambda e: e.id)
            df = pl.DataFrame([event_to_row(e) for e in evs], schema=EVENT_SCHEMA)
            pdir.mkdir(parents=True, exist_ok=True)
            final = pdir / f"part-{ULID()}.parquet"
            tmp = final.with_name(final.name + ".tmp")
            with open(tmp, "wb") as f:
                df.write_parquet(f, compression="zstd")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, final)
            inserted.extend(evs)
        return inserted

    # ---- reads -------------------------------------------------------
    def get(self, event_id: str) -> Event | None:
        if not is_valid_event_id(event_id):
            return None
        part_date = ULID.from_str(event_id[4:]).datetime.date()
        pdir = self._partition_dir(part_date)
        files = sorted(pdir.glob("part-*.parquet")) if pdir.exists() else []
        if not files:
            return None
        df = _scan(files).filter(pl.col("id") == event_id).head(1).collect()
        if df.height == 0:
            return None
        return row_to_event(df.row(0, named=True))

    def query(
        self, flt: EventFilter | None = None, limit: int = DEFAULT_LIMIT, cursor: str | None = None
    ) -> EventPage:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be in 1..{MAX_LIMIT}")
        if cursor is not None and not is_valid_event_id(cursor):
            raise InvalidCursorError(f"invalid cursor: {cursor!r}")
        files = self._files()
        if not files:
            return EventPage([], None)
        cond = _filter_expr(flt)
        if cursor is not None:
            cond = cond & (pl.col("id") < cursor)
        df = _scan(files).filter(cond).sort("id", descending=True).head(limit + 1).collect()
        next_cursor = None
        if df.height > limit:
            next_cursor = df["id"][limit - 1]
            df = df.head(limit)
        return EventPage([row_to_event(r) for r in df.iter_rows(named=True)], next_cursor)

    def count(self, flt: EventFilter | None = None) -> int:
        files = self._files()
        if not files:
            return 0
        return _scan(files).filter(_filter_expr(flt)).select(pl.len()).collect().item()

    def count_by(self, column: str, flt: EventFilter | None = None) -> dict[str, int]:
        """Event counts per value of `subject_airfield` or `subject_port` (null values are skipped)."""
        if column not in ("subject_airfield", "subject_port"):
            raise ValueError("column must be subject_airfield or subject_port")
        files = self._files()
        if not files:
            return {}
        df = (_scan(files).filter(_filter_expr(flt)).filter(pl.col(column).is_not_null())
              .group_by(column).agg(pl.len().alias("n")).collect())
        return {k: int(n) for k, n in zip(df[column].to_list(), df["n"].to_list())}

    def latest_detected_at(self) -> datetime | None:
        files = self._files()
        if not files:
            return None
        value = _scan(files).select(pl.col("detected_at").max()).collect().item()
        return None if value is None else value.astimezone(UTC)
