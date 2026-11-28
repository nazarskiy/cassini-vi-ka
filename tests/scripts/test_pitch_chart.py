import csv
import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from seclayer.detectors.airport_disruption import DisruptionRunReport
from seclayer.detectors.baselines import BASELINE_SCHEMA

_spec = importlib.util.spec_from_file_location(
    "pitch_chart", Path(__file__).resolve().parents[2] / "scripts" / "pitch_chart.py")
pitch = importlib.util.module_from_spec(_spec)
sys.modules["pitch_chart"] = pitch
_spec.loader.exec_module(pitch)

GT = ("event_id,airfield,start_utc,end_utc,kind,time_confidence,source_url,notes\n"
      "ekch-2025-09-22,EKCH,2025-09-22T18:30:00Z,2025-09-22T22:30:00Z,drone,medium,x,n\n")


class _Evt:
    class time:
        start = datetime(2025, 9, 22, 19, tzinfo=UTC)
        end = datetime(2025, 9, 22, 22, tzinfo=UTC)


def _series(drop: bool = True, expected: bool = True) -> pl.DataFrame:
    rows = []
    for h in range(12, 27):
        t = datetime(2025, 9, 22, 12, tzinfo=UTC) + timedelta(hours=h - 12)
        closed = drop and 19 <= h < 22
        rows.append({"airfield": "EKCH", "metric": "movements_per_hour", "t": t,
                     "observed": 0.0 if closed else 40.0, "expected": 43.0 if expected else None,
                     "ratio": 0.0 if closed else 0.93, "eligible": h != 13, "reason": "outage" if h == 13 else None})
    return pl.DataFrame(rows, schema_overrides={k: v for k, v in BASELINE_SCHEMA.items()
                                                if k in ("t", "observed", "expected", "ratio")})


def _detector(series: pl.DataFrame | None, skipped: dict | None = None, events=(_Evt,)):
    def run(event, **kw):
        assert kw["dry_run"] and kw["bypass_guard"] and not kw["with_chips"]
        assert kw["store"] is None and kw["evidence"] is None
        if series is None:
            return DisruptionRunReport(airfields=["EKCH"], skipped=skipped or {"EKCH": "no_data"})
        return DisruptionRunReport(airfields=["EKCH"], series=series, events=list(events))
    return run


def _args(tmp_path):
    gt = tmp_path / "gt.csv"
    gt.write_text(GT)
    data = tmp_path / "data"
    data.mkdir()
    (data / "marker.txt").write_text("x")
    return gt, data, ["ekch-2025-09-22", "--data-dir", str(data), "--ground-truth", str(gt),
                      "--out-dir", str(tmp_path / "out")]


def test_csv_series_shape(tmp_path):
    _, _, argv = _args(tmp_path)
    mpl = pytest.importorskip("matplotlib")
    assert mpl and pitch.main(argv, detector=_detector(_series())) == 0
    rows = list(csv.DictReader(open(tmp_path / "out" / "ekch-2025-09-22_movements_per_hour.csv")))
    assert list(rows[0]) == ["t", "observed", "expected", "ratio", "eligible", "reason"]
    assert len(rows) == 15 and rows[0]["t"] == "2025-09-22T12:00:00Z"
    closed = [r for r in rows if r["t"] == "2025-09-22T20:00:00Z"][0]
    assert float(closed["observed"]) == 0 and float(closed["expected"]) == 43
    assert [r for r in rows if r["eligible"] == "false"][0]["reason"] == "outage"


def test_no_data_or_no_baseline_exits_nonzero_and_writes_nothing(tmp_path, capsys):
    _, _, argv = _args(tmp_path)
    assert pitch.main(argv, detector=_detector(None)) == 1
    assert pitch.main(argv, detector=_detector(None, {"EKCH": "no_baseline"})) == 1
    assert pitch.main(argv, detector=_detector(_series(expected=False))) == 1
    assert not (tmp_path / "out").exists()
    assert "no_data" in capsys.readouterr().err


def test_unknown_event(tmp_path):
    _, _, argv = _args(tmp_path)
    argv[0] = "nope"
    assert pitch.main(argv, detector=_detector(_series())) == 1


def test_data_dir_untouched_and_png_written(tmp_path):
    pytest.importorskip("matplotlib")
    _, data, argv = _args(tmp_path)
    before = sorted(str(p) for p in data.rglob("*"))
    assert pitch.main(argv, detector=_detector(_series())) == 0
    assert sorted(str(p) for p in data.rglob("*")) == before
    png = tmp_path / "out" / "ekch-2025-09-22_movements_per_hour.png"
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    from matplotlib.image import imread
    h, w = imread(png).shape[:2]
    assert w >= 1600 and h >= 900
