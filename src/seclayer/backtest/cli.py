"""Command line interface for offline backtesting."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from seclayer.config import get_settings
from seclayer.ingest.history import DEFAULT_GROUND_TRUTH

from .metrics import render_summary
from .runner import BacktestConfig, run_backtest


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid ISO timestamp: {value}") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("control timestamps must include a UTC offset")
    if parsed.utcoffset().total_seconds() != 0:
        raise argparse.ArgumentTypeError("control timestamps must be UTC")
    return parsed.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m seclayer.backtest", description="Score frozen airport disruption detector events offline.")
    parser.add_argument("--events", default="core", help="core, all, or comma-separated event IDs")
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_GROUND_TRUTH)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weeks", type=int, default=2)
    parser.add_argument("--pad-hours", type=float, default=1.0)
    parser.add_argument("--control-start", type=_time)
    parser.add_argument("--control-end", type=_time)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="compute and print without writing result artifacts")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = BacktestConfig(
            events=args.events,
            ground_truth=args.ground_truth,
            data_dir=args.data_dir or get_settings().data_dir,
            weeks=args.weeks,
            pad_hours=args.pad_hours,
            control_start=args.control_start,
            control_end=args.control_end,
            output_dir=args.output_dir,
            write_artifacts=not args.dry_run,
        )
        result = run_backtest(config)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(render_summary(result))
    if not args.dry_run:
        print(f"Wrote {result.event_path}, {result.control_path}, {result.summary_path}")
    return 0
