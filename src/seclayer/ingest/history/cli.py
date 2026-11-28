"""python -m seclayer.ingest.history plan|fetch. T02a implements `plan`; `fetch` arrives with T02b."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from .config import HistorySettings
from .groundtruth import DEFAULT_GROUND_TRUTH, GroundTruthError, GroundTruthEvent, load_ground_truth, select_events
from .plan import Plan, build_adhoc_plan, build_plan, format_plan, parse_slot_spec


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m seclayer.ingest.history", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "fetch"):
        s = sub.add_parser(name)
        s.add_argument("--ground-truth", type=Path, default=DEFAULT_GROUND_TRUTH, metavar="PATH")
        s.add_argument("--events", metavar="SPEC", help="core | all | id[,id...]")
        s.add_argument("--pad-hours", type=float)
        s.add_argument("--baseline-weeks", type=int)
        s.add_argument("--date", dest="dates", action="append", type=date.fromisoformat, metavar="YYYY-MM-DD")
        s.add_argument("--slots", metavar="SPEC", help='"31-47", "0,1,5" or "all"')
        s.add_argument("--radius-km", type=float)
        s.add_argument("--data-dir", type=Path)
        s.add_argument("--log-level", default="WARNING")
        if name == "plan":
            s.add_argument("--exact", action="store_true", help="use tar sizes (needs T02b)")
        else:
            s.add_argument("--keep-raw", action="store_true")
            s.add_argument("--dry-run", action="store_true")
    return p


def _err(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def _plans(args: argparse.Namespace, settings: HistorySettings) -> tuple[Plan, Plan | None, Plan | None]:
    """The selected plan plus the core and all plans (None when they cannot be built)."""
    common = dict(
        data_dir=settings.data_dir,
        pad_hours=settings.pad_hours,
        baseline_weeks=settings.baseline_weeks,
        radius_km=settings.radius_km,
    )
    adhoc = bool(args.dates)
    events: list[GroundTruthEvent] | None = None
    try:
        events = load_ground_truth(args.ground_truth)
    except GroundTruthError:
        if not adhoc:
            raise
    if adhoc:
        if not args.slots:
            raise ValueError("--date needs --slots")
        selected = build_adhoc_plan(
            args.dates, parse_slot_spec(args.slots), data_dir=settings.data_dir, radius_km=settings.radius_km
        )
    else:
        assert events is not None
        spec = args.events or ("all" if args.cmd == "plan" else None)
        selected = build_plan(select_events(events, spec), label=spec, **common)

    def extra(spec: str) -> Plan | None:
        if events is None:
            return None
        try:
            return build_plan(select_events(events, spec), label=spec, **common)
        except GroundTruthError as e:
            print(f"warning: no TOTAL {spec} line: {e}", file=sys.stderr)
            return None

    return selected, extra("core"), extra("all")


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _run(argv)
    except KeyboardInterrupt:
        print("interrupted, rerun to resume", file=sys.stderr)
        return 130


def _run(argv: Sequence[str] | None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "fetch" and not args.events and not args.dates:
        return _err("pass --events core|all (core is about 2.3 GB)")
    overrides: dict = {}
    for field, value in (
        ("data_dir", args.data_dir), ("radius_km", args.radius_km), ("pad_hours", args.pad_hours),
        ("baseline_weeks", args.baseline_weeks),
    ):
        if value is not None:
            overrides[field] = value
    try:
        settings = HistorySettings(**overrides)
    except ValidationError as e:
        return _err(f"bad settings: {e}")
    try:
        selected, core, all_ = _plans(args, settings)
    except (GroundTruthError, ValueError) as e:
        return _err(str(e))
    if args.cmd == "plan":
        if args.exact:
            return _err("plan --exact needs T02b")
        print(format_plan(selected, core=core, all_=all_))
        return 0
    print(format_plan(selected, core=core, all_=all_))
    return _err("fetch needs T02b")
