"""Which half-hour heatmap slots does the backtest need? Slots, plan, totals and the printed table."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from seclayer.airfields import MONITORED

from .groundtruth import GroundTruthEvent

Role = Literal["event", "baseline", "adhoc"]
Status = Literal["todo", "done", "out_of_coverage"]

_SLOT = timedelta(minutes=30)


@dataclass(frozen=True, order=True)
class SlotKey:
    day: date  # UTC date
    slot: int  # 0..47; slot NN starts at NN*30 min UTC

    def __post_init__(self) -> None:
        if not 0 <= self.slot <= 47:
            raise ValueError(f"slot must be 0..47, got {self.slot}")

    @property
    def start(self) -> datetime:
        return datetime(self.day.year, self.day.month, self.day.day, tzinfo=UTC) + self.slot * _SLOT

    @property
    def end(self) -> datetime:
        return self.start + _SLOT

    @classmethod
    def from_datetime(cls, t: datetime) -> SlotKey:
        t = t.astimezone(UTC)
        return cls(t.date(), (t.hour * 60 + t.minute) // 30)

    def shifted(self, days: int) -> SlotKey:
        return SlotKey(self.day + timedelta(days=days), self.slot)


def repo_for(day: date) -> str | None:
    if date(2024, 12, 29) <= day <= date(2025, 12, 30):
        return "adsblol/globe_history_2025"
    if date(2025, 12, 31) <= day <= date(2026, 12, 31):
        return "adsblol/globe_history_2026"
    return None


def estimate_bytes(slot: int) -> int:
    """Rough compressed size of one slot (MB = 10**6). Only three points are measured."""
    if slot <= 11:
        mb = 13
    elif slot <= 15:
        mb = 18
    elif slot <= 43:
        mb = 22
    else:
        mb = 17
    return mb * 10**6


def slots_overlapping(start: datetime, end: datetime) -> list[SlotKey]:
    """Slots overlapping the half-open interval [start, end), ascending."""
    out: list[SlotKey] = []
    if end <= start:
        return out
    key = SlotKey.from_datetime(start)
    while key.start < end:
        out.append(key)
        key = SlotKey.from_datetime(key.end)
    return out


def event_slots(ev: GroundTruthEvent, pad_before_h: float, pad_after_h: float) -> list[SlotKey]:
    before = ev.pad_before_h if ev.pad_before_h is not None else pad_before_h
    after = ev.pad_after_h if ev.pad_after_h is not None else pad_after_h
    return slots_overlapping(ev.start - timedelta(hours=before), ev.end + timedelta(hours=after))


def baseline_keys(key: SlotKey, weeks: int) -> list[SlotKey]:
    return [key.shifted(-7 * k) for k in range(1, weeks + 1)]


@dataclass(frozen=True)
class PlanItem:
    key: SlotKey
    roles: frozenset[Role]
    event_ids: tuple[str, ...]
    priority: int  # 0 = event slot (or adhoc); k >= 1 = nearest baseline week using it
    est_bytes: int
    exact: bool
    status: Status


@dataclass(frozen=True)
class PlanTotals:
    n_slots: int
    n_todo: int
    n_done: int
    n_out_of_coverage: int
    n_dates: int
    est_bytes_todo: int


@dataclass(frozen=True)
class Plan:
    items: tuple[PlanItem, ...]
    events: tuple[GroundTruthEvent, ...]
    label: str
    pad_hours: float
    baseline_weeks: int
    radius_km: float
    airfields: tuple[str, ...]

    def totals(self) -> PlanTotals:
        return PlanTotals(
            n_slots=len(self.items),
            n_todo=sum(i.status == "todo" for i in self.items),
            n_done=sum(i.status == "done" for i in self.items),
            n_out_of_coverage=sum(i.status == "out_of_coverage" for i in self.items),
            n_dates=len({i.key.day for i in self.items}),
            est_bytes_todo=sum(i.est_bytes for i in self.items if i.status == "todo"),
        )

    def with_exact_sizes(self, sizes: Mapping[SlotKey, int]) -> Plan:
        items = tuple(
            replace(i, est_bytes=sizes[i.key], exact=True) if i.key in sizes else i for i in self.items
        )
        return replace(self, items=items)


def _status(key: SlotKey, data_dir: Path, airfields: Sequence[str], radius_km: float) -> Status:
    from .store import is_slot_done  # store imports SlotKey from here

    if repo_for(key.day) is None:
        return "out_of_coverage"
    return "done" if is_slot_done(data_dir, key, airfields, radius_km) else "todo"


def _finish(
    acc: dict[SlotKey, dict], *, data_dir: Path, airfields: tuple[str, ...], radius_km: float
) -> tuple[PlanItem, ...]:
    items = [
        PlanItem(
            key=key,
            roles=frozenset(a["roles"]),
            event_ids=tuple(sorted(a["ids"])),
            priority=a["priority"],
            est_bytes=estimate_bytes(key.slot),
            exact=False,
            status=_status(key, data_dir, airfields, radius_km),
        )
        for key, a in acc.items()
    ]
    items.sort(key=lambda i: (i.priority, i.key.day, i.key.slot))
    return tuple(items)


def _add(acc: dict[SlotKey, dict], key: SlotKey, role: Role, priority: int, event_id: str | None) -> None:
    a = acc.setdefault(key, {"roles": set(), "ids": set(), "priority": priority})
    a["roles"].add(role)
    if event_id:
        a["ids"].add(event_id)
    a["priority"] = min(a["priority"], priority)


def build_plan(
    events: Sequence[GroundTruthEvent],
    *,
    data_dir: Path,
    label: str = "all",
    pad_hours: float = 1.0,
    baseline_weeks: int = 2,
    radius_km: float = 100.0,
    airfields: Sequence[str] | None = None,
) -> Plan:
    airf = tuple(airfields) if airfields is not None else tuple(MONITORED)
    acc: dict[SlotKey, dict] = {}
    for ev in events:
        for key in event_slots(ev, pad_hours, pad_hours):
            _add(acc, key, "event", 0, ev.event_id)
            for k, base in enumerate(baseline_keys(key, baseline_weeks), start=1):
                _add(acc, base, "baseline", k, ev.event_id)
    return Plan(
        items=_finish(acc, data_dir=data_dir, airfields=airf, radius_km=radius_km),
        events=tuple(events),
        label=label,
        pad_hours=pad_hours,
        baseline_weeks=baseline_weeks,
        radius_km=radius_km,
        airfields=airf,
    )


def build_adhoc_plan(
    days: Sequence[date],
    slots: Sequence[int],
    *,
    data_dir: Path,
    radius_km: float = 100.0,
    airfields: Sequence[str] | None = None,
) -> Plan:
    airf = tuple(airfields) if airfields is not None else tuple(MONITORED)
    acc: dict[SlotKey, dict] = {}
    for d in days:
        for s in slots:
            _add(acc, SlotKey(d, s), "adhoc", 0, None)
    return Plan(
        items=_finish(acc, data_dir=data_dir, airfields=airf, radius_km=radius_km),
        events=(),
        label="adhoc",
        pad_hours=0.0,
        baseline_weeks=0,
        radius_km=radius_km,
        airfields=airf,
    )


def parse_slot_spec(spec: str) -> list[int]:
    """'31-47', '0,1,5', 'all' (and mixes like '0-3,10'); ValueError outside 0..47."""
    spec = spec.strip().lower()
    if spec == "all":
        return list(range(48))
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not m:
            raise ValueError(f"bad slot spec {part!r}")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) is not None else a
        if a > b or b > 47:
            raise ValueError(f"slot range {part!r} outside 0..47")
        out.update(range(a, b + 1))
    return sorted(out)


def _label(item: PlanItem) -> str:
    if item.priority >= 1:
        return f"baseline{item.priority}"
    return "event" if "event" in item.roles else "adhoc"


def _hhmm(t: datetime) -> str:
    return f"{t:%H:%M}"


def _mb_text(est_bytes: int, exact: bool) -> str:
    mb = round(est_bytes / 1e6)
    return f"{mb}" if exact else f"~{mb}"


def _total_line(plan: Plan, label: str) -> str:
    t = plan.totals()
    exact = all(i.exact for i in plan.items)
    line = (
        f"TOTAL {label}: {t.n_slots} slots on {t.n_dates} dates; {t.n_todo} todo, {t.n_done} done; "
        f"{_mb_text(t.est_bytes_todo, exact)} MB ({'exact' if exact else 'estimate'})"
    )
    if t.n_out_of_coverage:
        line += f"; {t.n_out_of_coverage} out of coverage"
    return line


def format_plan(plan: Plan, *, core: Plan | None = None, all_: Plan | None = None) -> str:
    n = len(plan.events)
    if plan.label == "adhoc":
        what = "ad-hoc slots"
    else:
        what = f"{n} event{'' if n == 1 else 's'} ({plan.label})"
    head = (
        f"Plan: {what}, pad +/-{plan.pad_hours:.1f} h, baseline {plan.baseline_weeks} weeks, "
        f"radius {plan.radius_km:g} km, decode {' '.join(plan.airfields)}"
    )
    rows: list[tuple[str, str, str, str, str, str]] = []
    run: list[PlanItem] = []

    def flush() -> None:
        if not run:
            return
        first, last = run[0], run[-1]
        est = sum(i.est_bytes for i in run)
        exact = all(i.exact for i in run)
        rows.append((
            _label(first),
            f"{first.key.day:%Y-%m-%d}",
            f"{first.key.slot}-{last.key.slot}" if first is not last else f"{first.key.slot}",
            f"{_hhmm(first.key.start)}-{_hhmm(last.key.end)}",
            str(len(run)),
            f"{_mb_text(est, exact)}  {first.status}",
        ))
        run.clear()

    for item in plan.items:
        if run and not (
            _label(run[0]) == _label(item)
            and run[0].key.day == item.key.day
            and run[0].status == item.status
            and run[-1].key.slot + 1 == item.key.slot
        ):
            flush()
        run.append(item)
    flush()

    lines = [head, f"{'label':<10} {'date':<10}  {'slots':<6} {'(UTC)':<11} {'n':>3} {'est MB':>7}  status"]
    for label, day, slots, utc, cnt, tail in rows:
        mb, status = tail.split("  ", 1)
        lines.append(f"{label:<10} {day:<10}  {slots:<6} {utc:<11} {cnt:>3} {mb:>7}  {status}")
    lines.append(_total_line(plan, plan.label))
    for extra, name in ((core, "core"), (all_, "all")):
        if extra is not None and plan.label != name:
            lines.append(_total_line(extra, name))
    return "\n".join(lines)


__all__ = [
    "Plan", "PlanItem", "PlanTotals", "SlotKey", "baseline_keys", "build_adhoc_plan", "build_plan",
    "estimate_bytes", "event_slots", "format_plan", "parse_slot_spec", "repo_for", "slots_overlapping",
]
