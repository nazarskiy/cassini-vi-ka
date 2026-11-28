"""Ground-truth closure events (backtest/ground_truth.csv)."""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from seclayer.airfields import MONITORED

DEFAULT_GROUND_TRUTH: Path = Path(__file__).resolve().parents[4] / "backtest" / "ground_truth.csv"
PRESET_CORE: tuple[str, ...] = ("ekch-2025-09-22", "eddm-2025-10-02", "ebbr-2025-11-04")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_REQUIRED = ("event_id", "airfield", "start_utc", "end_utc")


@dataclass(frozen=True)
class GroundTruthEvent:
    event_id: str
    airfield: str
    start: datetime  # UTC aware
    end: datetime  # UTC aware, > start
    kind: str | None  # free text: "drone" | "balloon" | "other"
    time_confidence: str | None  # "high" | "medium" | "low"
    pad_before_h: float | None  # per-event override of the pad; None = default
    pad_after_h: float | None


class GroundTruthError(ValueError):
    pass


def _parse_time(text: str, col: str) -> datetime:
    try:
        t = datetime.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"{col}: unparsable time {text!r}") from None
    if t.tzinfo is None:
        raise ValueError(f"{col}: naive time {text!r} (use Z or an explicit offset)")
    return t.astimezone(UTC)


def _parse_pad(text: str | None, col: str) -> float | None:
    if text is None or not text.strip():
        return None
    try:
        v = float(text)
    except ValueError:
        raise ValueError(f"{col}: not a number {text!r}") from None
    if not v >= 0:  # also rejects NaN
        raise ValueError(f"{col}: must be >= 0, got {text!r}")
    return v


def _opt(text: str | None) -> str | None:
    return text.strip() or None if text is not None else None


def load_ground_truth(path: Path) -> list[GroundTruthEvent]:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise GroundTruthError(f"{path}: cannot read ({e.strerror or e})") from None
    lines: list[str] = []
    numbers: list[int] = []
    for n, line in enumerate(text.splitlines(), start=1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        lines.append(line)
        numbers.append(n)

    def at(reader: "csv._reader") -> int:
        return numbers[min(reader.line_num, len(numbers)) - 1]

    reader = csv.reader(lines)
    try:
        header = next(reader)
    except StopIteration:
        raise GroundTruthError(f"{path}:1: empty file, header row required") from None
    header_line = at(reader)
    cols = [h.strip() for h in header]
    missing = [c for c in _REQUIRED if c not in cols]
    if missing:
        raise GroundTruthError(f"{path}:{header_line}: missing required column(s) {missing}")

    events: list[GroundTruthEvent] = []
    seen: set[str] = set()
    for row in reader:
        lineno = at(reader)
        rec = dict(zip(cols, row, strict=False))
        try:
            event_id = (rec.get("event_id") or "").strip()
            if not _ID_RE.match(event_id):
                raise ValueError(f"event_id: invalid {event_id!r}")
            if event_id in seen:
                raise ValueError(f"event_id: duplicate {event_id!r}")
            airfield = (rec.get("airfield") or "").strip().upper()
            if airfield not in MONITORED:
                raise ValueError(f"airfield: {airfield!r} is not monitored")
            start = _parse_time(rec.get("start_utc") or "", "start_utc")
            end = _parse_time(rec.get("end_utc") or "", "end_utc")
            if end <= start:
                raise ValueError("end_utc must be after start_utc")
            ev = GroundTruthEvent(
                event_id=event_id,
                airfield=airfield,
                start=start,
                end=end,
                kind=_opt(rec.get("kind")),
                time_confidence=_opt(rec.get("time_confidence")),
                pad_before_h=_parse_pad(rec.get("pad_before_h"), "pad_before_h"),
                pad_after_h=_parse_pad(rec.get("pad_after_h"), "pad_after_h"),
            )
        except ValueError as e:
            raise GroundTruthError(f"{path}:{lineno}: {e}") from None
        seen.add(event_id)
        events.append(ev)
    return events


def select_events(events: Sequence[GroundTruthEvent], spec: str) -> list[GroundTruthEvent]:
    """'all', 'core' (PRESET_CORE ids in that order) or a comma-separated list of ids (order as given)."""
    by_id = {e.event_id: e for e in events}
    spec = spec.strip()
    if spec == "all":
        return list(events)
    ids = list(PRESET_CORE) if spec == "core" else [s.strip() for s in spec.split(",") if s.strip()]
    if not ids:
        raise GroundTruthError("empty event selection")
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        what = "core preset id(s) missing from the ground truth" if spec == "core" else "unknown event id(s)"
        raise GroundTruthError(f"{what}: {', '.join(unknown)}")
    return [by_id[i] for i in ids]
