"""Hour-of-week baseline construction and Parquet caches for T05."""

from __future__ import annotations

import fcntl
import math
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl

from seclayer.config import get_settings
from seclayer.detectors.schemas import HOURLY_SCHEMA, conform_to

BASELINE_WINDOW_DAYS = 14
DEFAULT_BASELINE_WEEKS = 2
SURPRISE_CAP = 12.0
_DT = pl.Datetime("ms", "UTC")
AIRFIELD_TZ = {
    "EKCH": "Europe/Copenhagen", "ENGM": "Europe/Oslo", "EDDM": "Europe/Berlin",
    "EBBR": "Europe/Brussels", "EBLG": "Europe/Brussels", "EYVI": "Europe/Vilnius",
    "LKPR": "Europe/Prague",
}


@dataclass(frozen=True)
class MetricSpec:
    name: str
    column: str
    direction: Literal["drop", "spike"]
    flow: bool
    lam_floor: float
    min_obs_flag: int
    flag_surprise: float
    min_obs_support: int
    support_surprise: float
    continue_surprise: float
    min_expected: float
    max_frac: float


METRICS = (
    MetricSpec("movements_per_hour", "movements", "drop", True, 3.0, 0, 4.0, 0, 2.0, 2.0, 6.0, 0.5),
    MetricSpec("holds_per_hour", "aircraft_holding", "spike", False, 0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
    MetricSpec("diversions_per_hour", "diversions", "spike", True, 0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
    MetricSpec("go_arounds_per_hour", "go_arounds", "spike", True, 0.25, 3, 3.0, 2, 1.0, 2.0, 0.0, 1.0),
)
METRIC_BY_NAME: dict[str, MetricSpec] = {metric.name: metric for metric in METRICS}

BASELINE_SCHEMA: dict[str, pl.DataType] = {
    "airfield": pl.String, "metric": pl.String, "t": _DT,
    "observed": pl.Float64, "expected": pl.Float64, "ratio": pl.Float64, "lam_ref": pl.Float64,
    "n_baseline": pl.Int32, "weeks": pl.Int32, "surprise": pl.Float64, "eligible": pl.Boolean,
    "reason": pl.String, "testable": pl.Boolean, "partial": pl.Boolean, "control_basis": pl.String,
    "dst_mismatch": pl.Boolean, "covered_frac": pl.Float64, "window_days": pl.Int32,
    "ground_level": pl.Float64,
    "baseline_samples": pl.List(pl.Struct({"t": _DT, "source": pl.String})),
    "computed_at": _DT,
}
HOURLY_STORE_SCHEMA = {**HOURLY_SCHEMA, "source": pl.String, "computed_at": _DT}


def poisson_cdf(k: int, lam: float) -> float:
    if k < 0:
        return 0.0
    if lam <= 0:
        return 1.0
    terms = [-lam + i * math.log(lam) - math.lgamma(i + 1) for i in range(k + 1)]
    peak = max(terms)
    return min(1.0, math.exp(peak) * sum(math.exp(term - peak) for term in terms))


def poisson_sf(k: int, lam: float) -> float:
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    mode = int(lam)
    if k <= mode:
        mode_log = -lam + mode * math.log(lam) - math.lgamma(mode + 1)
        mode_mass = math.exp(mode_log)
        total = mode_mass
        term = mode_mass
        i = mode
        while i > k:
            term *= i / lam
            i -= 1
            total += term
        term = mode_mass
        i = mode
        while term > 1e-18 * total and i < max(mode + 10000, int(lam + 10000)):
            i += 1
            term *= lam / i
            total += term
        return min(1.0, total)
    log_term = -lam + k * math.log(lam) - math.lgamma(k + 1)
    term = math.exp(log_term)
    total = term
    i = k
    while term > 1e-18 * total and i < max(k + 10000, int(lam + 10000)):
        i += 1
        term *= lam / i
        total += term
    return min(1.0, total)


def surprise(spec: MetricSpec, observed: float, lam_ref: float, n_baseline: int) -> float:
    infl = 1.0 + 1.0 / max(n_baseline, 1)
    if spec.direction == "spike":
        p = poisson_sf(math.ceil(observed), lam_ref * infl)
    else:
        p = poisson_cdf(math.floor(observed), lam_ref / infl)
    return min(SURPRISE_CAP, -math.log10(max(p, 1e-12)))


@dataclass(frozen=True)
class BaselineConfig:
    weeks: int = DEFAULT_BASELINE_WEEKS
    ground_min_level: float = 20.0
    ground_min_frac: float = 0.5
    enroute_min_expected: float = 20.0
    enroute_min_frac: float = 0.25
    partial_min_frac: float = 0.5
    metrics: tuple[MetricSpec, ...] = METRICS

    def __post_init__(self) -> None:
        if self.weeks < 1 or not self.metrics:
            raise ValueError("weeks and metrics must be positive")
        for value in (self.ground_min_frac, self.enroute_min_frac, self.partial_min_frac):
            if not 0 < value <= 1:
                raise ValueError("coverage fractions must be in (0, 1]")


def _ensure_hourly(df: pl.DataFrame, label: str) -> pl.DataFrame:
    missing = set(HOURLY_SCHEMA) - set(df.columns)
    if missing:
        raise ValueError(f"{label} missing HOURLY_SCHEMA columns: {sorted(missing)}")
    if df.schema["hour"] != _DT:
        raise ValueError(f"{label}.hour must be Datetime(ms, UTC)")
    if df.select(pl.col("hour").is_null().any()).item():
        raise ValueError(f"{label}.hour cannot contain nulls")
    return conform_to(df, HOURLY_SCHEMA)


def _median(values: list[float]) -> float | None:
    return float(median(values)) if values else None


def _local_offset(airfield: str, hour: datetime) -> timedelta | None:
    zone = AIRFIELD_TZ.get(airfield)
    if zone is None:
        return None
    return hour.astimezone(ZoneInfo(zone)).utcoffset()


def build_baseline_series(
    target: pl.DataFrame,
    history: pl.DataFrame,
    *,
    config: BaselineConfig = BaselineConfig(),
    allow_partial_tail: bool = False,
    computed_at: datetime | None = None,
) -> pl.DataFrame:
    target_sources = target["source"].to_list() if "source" in target.columns else None
    history_sources = history["source"].to_list() if "source" in history.columns else None
    target = _ensure_hourly(target, "target")
    history = _ensure_hourly(history, "history")
    now = computed_at or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("computed_at must be timezone-aware")
    hist = {(r["airfield"], r["hour"]): r for r in history.iter_rows(named=True)}
    history_source_by_key: dict[tuple[str, datetime], str] = {}
    if history_sources is not None:
        for row, source in zip(history.iter_rows(named=True), history_sources, strict=True):
            history_source_by_key[(row["airfield"], row["hour"])] = source or "history"
    target_rows = list(target.iter_rows(named=True))
    last_target_hour = {}
    for target_row in target_rows:
        airfield = target_row["airfield"]
        last_target_hour[airfield] = max(last_target_hour.get(airfield, target_row["hour"]), target_row["hour"])
    ground_history: dict[str, list[float]] = {}
    for history_row in history.iter_rows(named=True):
        if history_row["complete"] is True:
            ground_history.setdefault(history_row["airfield"], []).append(float(history_row["n_samples_ground"] or 0))
    ground_levels = {airfield: _median(values) for airfield, values in ground_history.items()}
    out: list[dict[str, object]] = []
    for row in target_rows:
        airfield = row["airfield"]
        hour = row["hour"]
        assert isinstance(hour, datetime)
        sample_keys = [(airfield, hour - timedelta(days=7 * week)) for week in range(1, config.weeks + 1)]
        samples = [hist.get(key) for key in sample_keys]
        samples = [s for s in samples if s is not None and s["complete"] is True]
        ground_level = ground_levels.get(airfield)
        ground_usable = ground_level is not None and ground_level >= config.ground_min_level
        if ground_usable:
            samples = [s for s in samples if float(s["n_samples_ground"] or 0) >= config.ground_min_frac * ground_level]
        enroute_values = [float(s["n_samples_enroute"] or 0) for s in samples]
        enroute_expected = _median(enroute_values)
        enroute_usable = enroute_expected is not None and enroute_expected >= config.enroute_min_expected
        complete = row["complete"] is True
        frac = float(row["covered_frac"] or 0.0)
        partial = bool(allow_partial_tail and hour == last_target_hour[airfield] and not complete and frac >= config.partial_min_frac)
        exposure = frac if partial else 1.0
        if ground_usable:
            control_basis = "ground"
            control_pass = float(row["n_samples_ground"] or 0) >= config.ground_min_frac * float(ground_level) * exposure
        elif enroute_usable:
            control_basis = "enroute"
            control_pass = float(row["n_samples_enroute"] or 0) >= config.enroute_min_frac * float(enroute_expected) * exposure
        else:
            control_basis = "none"
            control_pass = False
        data_ok = complete or partial
        eligible_quality = data_ok and control_pass
        reason_base = "incomplete" if not data_ok else ("control_unavailable" if control_basis == "none" else "outage")
        computed = now.astimezone(UTC)
        for spec in config.metrics:
            valid_samples = [s for s in samples if s[spec.column] is not None]
            vals = sorted(float(s[spec.column]) for s in valid_samples)
            n = len(vals)
            expected_full = _median(vals)
            expected = None if expected_full is None else expected_full * (frac if partial and spec.flow else 1.0)
            observed = float(row[spec.column]) if data_ok and row[spec.column] is not None else None
            lam_ref = None if expected_full is None else max(expected_full, spec.lam_floor)
            if partial and spec.flow and lam_ref is not None:
                lam_ref *= frac
            ratio = observed / expected if observed is not None and expected not in (None, 0) else None
            eligible = eligible_quality and n > 0
            reason = None if eligible else (
                "no_baseline" if complete and n == 0 else reason_base
            )
            testable = not (spec.direction == "drop" and expected is not None and expected < spec.min_expected)
            surpr = surprise(spec, observed, lam_ref, n) if eligible and observed is not None and lam_ref is not None else None
            used_times = [s["hour"] for s in valid_samples]
            offsets = [_local_offset(airfield, t) for t in used_times]
            offset = _local_offset(airfield, hour)
            dst_mismatch = offset is not None and any(x is not None and x != offset for x in offsets)
            out.append({
                "airfield": airfield, "metric": spec.name, "t": hour, "observed": observed,
                "expected": expected, "ratio": ratio, "lam_ref": lam_ref, "n_baseline": n,
                "weeks": config.weeks, "surprise": surpr, "eligible": eligible, "reason": reason,
                "testable": testable, "partial": partial, "control_basis": control_basis,
                "dst_mismatch": dst_mismatch, "covered_frac": frac, "window_days": 7 * config.weeks,
                "ground_level": ground_level, "baseline_samples": [
                    {"t": s["hour"], "source": history_source_by_key.get((airfield, s["hour"]), "history")}
                    for s in valid_samples
                ],
                "computed_at": computed,
            })
    if not out:
        return pl.DataFrame(schema=BASELINE_SCHEMA)
    return pl.DataFrame(out, schema=BASELINE_SCHEMA).sort(["airfield", "metric", "t"])


class _ParquetFrameStore:
    def __init__(self, root: Path, schema: dict[str, pl.DataType], keys: tuple[str, ...]) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.schema = schema
        self.keys = keys

    def _path(self, airfield: str) -> Path:
        return self.root / f"airfield={airfield}.parquet"

    def _upsert(self, frame: pl.DataFrame, keys: tuple[str, ...]) -> int:
        if frame.is_empty():
            return 0
        if "airfield" not in frame.columns:
            raise ValueError("airfield column required")
        written = 0
        for airfield in frame["airfield"].unique().to_list():
            part = conform_to(frame.filter(pl.col("airfield") == airfield), self.schema)
            path = self._path(airfield)
            with open(self.root / ".writer.lock", "a+b") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    old = pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=self.schema)
                    merged = pl.concat([old, part], how="diagonal_relaxed").unique(subset=list(keys), keep="last").sort(list(keys))
                    temp = path.with_suffix(".parquet.tmp")
                    merged.write_parquet(temp, compression="zstd")
                    with open(temp, "rb") as f:
                        os.fsync(f.fileno())
                    os.replace(temp, path)
                    written += part.height
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return written


class HourlyFeatureStore(_ParquetFrameStore):
    def __init__(self, root: Path) -> None:
        super().__init__(root, HOURLY_STORE_SCHEMA, ("airfield", "hour"))

    @classmethod
    def from_data_dir(cls, data_dir: Path) -> HourlyFeatureStore:
        return cls(Path(data_dir) / "features" / "hourly")

    def upsert(self, hourly: pl.DataFrame, *, source: str, computed_at: datetime | None = None, only_complete: bool = True) -> int:
        frame = _ensure_hourly(hourly, "hourly")
        if only_complete:
            frame = frame.filter(pl.col("complete"))
        now = computed_at or datetime.now(UTC)
        frame = frame.with_columns(pl.lit(source).alias("source"), pl.lit(now, dtype=_DT).alias("computed_at"))
        return self._upsert(frame, ("airfield", "hour"))

    def read_with_provenance(self, airfield: str, start: datetime, end: datetime) -> pl.DataFrame:
        path = self._path(airfield)
        if not path.exists():
            return pl.DataFrame(schema=self.schema)
        return pl.read_parquet(path).filter(pl.col("hour").is_between(start, end, closed="left")).sort("hour")

    def read(self, airfield: str, start: datetime, end: datetime) -> pl.DataFrame:
        frame = self.read_with_provenance(airfield, start, end)
        return conform_to(frame, HOURLY_SCHEMA)


class BaselineSeriesStore(_ParquetFrameStore):
    def __init__(self, root: Path) -> None:
        super().__init__(root, BASELINE_SCHEMA, ("metric", "window_days", "t"))

    @classmethod
    def from_data_dir(cls, data_dir: Path) -> BaselineSeriesStore:
        return cls(Path(data_dir) / "baselines" / "series")

    def upsert(self, series: pl.DataFrame) -> int:
        return self._upsert(series, ("metric", "window_days", "t"))

    def read(self, airfield: str, metric: str, since: datetime, until: datetime, *, window_days: int = BASELINE_WINDOW_DAYS) -> pl.DataFrame:
        path = self._path(airfield)
        if not path.exists():
            return pl.DataFrame(schema=BASELINE_SCHEMA)
        return pl.read_parquet(path).filter(
            (pl.col("metric") == metric) & (pl.col("window_days") == window_days)
            & pl.col("t").is_between(since, until, closed="both")
        ).sort("t")


def read_baseline_series(airfield: str, metric: str, since: datetime, until: datetime, *, data_dir: Path | None = None) -> pl.DataFrame:
    schema = {"t": _DT, "observed": pl.Float64, "expected": pl.Float64, "ratio": pl.Float64}
    root = Path(data_dir if data_dir is not None else get_settings().data_dir)
    path = root / "baselines" / "series" / f"airfield={airfield}.parquet"
    if not path.exists() or metric not in METRIC_BY_NAME:
        return pl.DataFrame(schema=schema)
    return pl.read_parquet(path).filter(
        (pl.col("metric") == metric) & (pl.col("window_days") == BASELINE_WINDOW_DAYS)
        & pl.col("t").is_between(since, until, closed="both")
        & pl.col("eligible") & pl.col("observed").is_not_null() & pl.col("expected").is_not_null()
    ).select("t", "observed", "expected", "ratio").sort("t")
