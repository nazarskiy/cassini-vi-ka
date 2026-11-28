"""Pitch chart: hourly observed vs expected airport activity around one ground-truth closure.

Runs the frozen airport_disruption detector exactly as the T06 backtest does (dry_run, bypass_guard,
no chips, no evidence, no store), so ./data is only read. Writes <out-dir>/<event_id>_<metric>.csv and .png.
Usage: .venv/bin/python scripts/pitch_chart.py ekch-2025-09-22 [--metric movements_per_hour] [--weeks 2]
PNG needs matplotlib: `uv sync --group pitch` (the CSV works without it).
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

from seclayer.config import get_settings
from seclayer.detectors.airport_disruption import run_backtest_event
from seclayer.detectors.baselines import DEFAULT_BASELINE_WEEKS, METRIC_BY_NAME
from seclayer.ingest.history import DEFAULT_GROUND_TRUTH, load_ground_truth

DEFAULT_METRIC = "movements_per_hour"   # primary drop metric: arrivals + departures per UTC hour
CSV_COLUMNS = ["t", "observed", "expected", "ratio", "eligible", "reason"]
BLUE, ORANGE, GREY = "#0072B2", "#E69F00", "#9a9a9a"


class ChartError(RuntimeError):
    pass


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_series(event, data_dir: Path, metric: str, weeks: int, pad_hours: float,
                 detector: Callable = run_backtest_event):
    """Return (rows, candidate_intervals). Raises ChartError when there is nothing to draw."""
    report = detector(event, data_dir=data_dir, store=None, weeks=weeks, pad_hours=pad_hours,
                      run_id=f"pitch-{event.event_id}", dry_run=True, bypass_guard=True,
                      with_chips=False, evidence=None)
    reason = report.skipped.get(event.airfield)
    if reason:
        raise ChartError(f"{event.event_id}: skipped by the detector ({reason})")
    series = report.series
    if series.is_empty() or "metric" not in series.columns:
        raise ChartError(f"{event.event_id}: no baseline series (no_data)")
    rows = [r for r in series.sort("t").iter_rows(named=True)
            if r["metric"] == metric and r["airfield"] == event.airfield]
    if not rows:
        raise ChartError(f"{event.event_id}: no series rows for metric {metric}")
    if all(r["expected"] is None for r in rows):
        raise ChartError(f"{event.event_id}: no baseline (no_baseline)")
    out = [{"t": r["t"].astimezone(UTC), "observed": r["observed"], "expected": r["expected"],
            "ratio": r["ratio"], "eligible": bool(r["eligible"]), "reason": r["reason"] or ""} for r in rows]
    cands = [(e.time.start.astimezone(UTC), e.time.end.astimezone(UTC)) for e in report.events]
    return out, cands


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for r in rows:
            writer.writerow([_iso(r["t"])] + ["" if r[c] is None else r[c] for c in CSV_COLUMNS[1:4]]
                            + [str(r["eligible"]).lower(), r["reason"]])


def plot_png(rows, cands, event, metric: str, weeks: int, path: Path) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
        from matplotlib.patches import Patch
    except ImportError as exc:
        raise ChartError("matplotlib is required for the PNG: run `uv sync --group pitch`") from exc
    from datetime import timedelta
    hour = timedelta(hours=1)
    fig, ax = plt.subplots(figsize=(16, 9), dpi=150)
    nan = float("nan")
    for r in rows:
        obs = nan if r["observed"] is None else r["observed"]
        if r["eligible"]:
            ax.bar(r["t"], obs, width=hour * 0.8, align="edge", color=BLUE, zorder=3)
        else:
            ax.bar(r["t"], obs, width=hour * 0.8, align="edge", color="#d9d9d9", edgecolor=GREY,
                   hatch="//", zorder=3)
    xs = [r["t"] + hour * 0.4 for r in rows]
    ys = [nan if r["expected"] is None else r["expected"] for r in rows]
    ax.plot(xs, ys, color=ORANGE, marker="o", lw=3, ms=8, zorder=4)
    ax.axvspan(event.start, event.end, color=ORANGE, alpha=0.15, zorder=1)
    top = max([v for v in ys if v == v] + [r["observed"] or 0 for r in rows] + [1]) * 1.12
    ax.set_ylim(0, top * 1.08)
    for s, e in cands:
        ax.plot([s, e], [top * 1.03] * 2, color="black", lw=4, solid_capstyle="butt", zorder=5)
        ax.plot([s, s], [top * 1.0, top * 1.06], color="black", lw=2, zorder=5)
        ax.plot([e, e], [top * 1.0, top * 1.06], color="black", lw=2, zorder=5)
    ax.set_xlim(rows[0]["t"], rows[-1]["t"] + hour)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=UTC))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=2, tz=UTC))
    ax.set_xlabel("UTC hour", fontsize=16)
    ax.set_ylabel(metric.replace("_", " "), fontsize=16)
    ax.tick_params(labelsize=14)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.3, zorder=0)
    date = event.start.strftime("%Y-%m-%d")
    fig.suptitle(f"{event.airfield} {date}: {metric.replace('_', ' ')}, observed vs expected",
                 fontsize=24, fontweight="bold", x=0.06, ha="left")
    ax.set_title(f"expected = median of the same UTC hour on the {weeks} previous weeks (same weekday)",
                 fontsize=15, loc="left", color="#444444")
    handles = [Patch(color=BLUE, label="observed"),
               plt.Line2D([], [], color=ORANGE, marker="o", lw=3, label="expected (baseline)"),
               Patch(color=ORANGE, alpha=0.15, label="reported closure (ground truth)"),
               plt.Line2D([], [], color="black", lw=4, label="detector event interval"),
               Patch(facecolor="#d9d9d9", edgecolor=GREY, hatch="//", label="not baseline-eligible")]
    ax.legend(handles=handles, fontsize=13, frameon=False, loc="upper left", bbox_to_anchor=(0, -0.1), ncol=5)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def main(argv: list[str] | None = None, detector: Callable = run_backtest_event) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("event_id")
    p.add_argument("--data-dir", type=Path, default=get_settings().data_dir)
    p.add_argument("--ground-truth", type=Path, default=DEFAULT_GROUND_TRUTH)
    p.add_argument("--metric", default=DEFAULT_METRIC, choices=sorted(METRIC_BY_NAME))
    p.add_argument("--out-dir", type=Path, default=Path("docs/pitch/assets"))
    p.add_argument("--weeks", type=int, default=DEFAULT_BASELINE_WEEKS)
    p.add_argument("--pad-hours", type=float, default=6.0)
    a = p.parse_args(argv)
    try:
        truth = {e.event_id: e for e in load_ground_truth(a.ground_truth)}
        if a.event_id not in truth:
            raise ChartError(f"unknown event id {a.event_id}")
        event = truth[a.event_id]
        rows, cands = build_series(event, a.data_dir, a.metric, a.weeks, a.pad_hours, detector)
        stem = a.out_dir / f"{a.event_id}_{a.metric}"
        try:
            import matplotlib  # noqa: F401
            have_mpl = True
        except ImportError:
            have_mpl = False
        if not have_mpl:
            write_csv(rows, stem.with_suffix(".csv"))
            raise ChartError("matplotlib is required for the PNG: run `uv sync --group pitch` (CSV written)")
        plot_png(rows, cands, event, a.metric, a.weeks, stem.with_suffix(".png"))
        write_csv(rows, stem.with_suffix(".csv"))
    except ChartError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {stem.with_suffix('.png')} and {stem.with_suffix('.csv')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
