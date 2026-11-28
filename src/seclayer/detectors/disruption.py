"""Pure airport-disruption candidate detection over T04 hourly baselines."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import polars as pl

from seclayer.detectors.baselines import BASELINE_SCHEMA, BaselineConfig, METRICS, MetricSpec, build_baseline_series


@dataclass(frozen=True)
class DisruptionConfig:
    baseline: BaselineConfig = BaselineConfig()
    bridge_hours: int = 2
    support_cap_n: int = 2
    surprise_full: float = 12.0
    score_base: float = 0.20
    w_sev: float = 0.55
    w_support: float = 0.15
    w_duration: float = 0.10
    duration_full_hours: int = 4
    base_floor: float = 0.50
    full_baseline_weeks: int = 4
    agree: tuple[float, float, float] = (0.60, 0.80, 1.00)
    control_factor: dict[str, float] = field(default_factory=lambda: {"ground": 1.0, "enroute": 0.85})
    dst_factor: float = 0.85
    partial_factor: float = 0.80
    single_hour_factor: float = 0.85
    conf_floor: float = 0.10
    conf_cap: float = 0.95
    min_confidence: float = 0.25

    def __post_init__(self) -> None:
        if self.duration_full_hours < 2 or self.full_baseline_weeks < 2 or self.bridge_hours < 0:
            raise ValueError("invalid duration, baseline, or bridge setting")
        if self.support_cap_n < 1:
            raise ValueError("support_cap_n must be positive")
        for weight in (self.w_sev, self.w_support, self.w_duration):
            if not 0 <= weight <= 1:
                raise ValueError("score weights must be in [0, 1]")


class Role(StrEnum):
    flag = "flag"
    support = "support"
    cont = "continue"


@dataclass(frozen=True)
class MetricHit:
    metric: str
    hour: datetime
    observed: float
    expected: float
    ratio: float | None
    surprise: float
    severity: float
    role: Role
    is_flag: bool
    is_support: bool
    is_continue: bool
    n_baseline: int


@dataclass(frozen=True, eq=False)
class Candidate:
    airfield: str
    start: datetime
    end: datetime
    hours: tuple[datetime, ...]
    primary: MetricHit
    supporting: tuple[MetricHit, ...]
    n_hours: int
    n_baseline_min: int
    weeks: int
    min_covered_frac: float
    partial_tail: bool
    dst_mismatch: bool
    control_basis: str
    score: float
    confidence: float
    detail: pl.DataFrame


def score_candidate(primary: MetricHit, n_support: int, n_hours: int, config: DisruptionConfig) -> float:
    severity = min(1.0, primary.surprise / config.surprise_full)
    support = min(1.0, n_support / config.support_cap_n)
    duration = min(1.0, (n_hours - 1) / (config.duration_full_hours - 1))
    score = config.score_base + config.w_sev * severity + config.w_support * support + config.w_duration * duration
    return round(min(1.0, max(0.0, score)), 3)


def confidence_candidate(
    *, min_covered_frac: float, n_baseline: float, n_agree: int, control_basis: str,
    dst_mismatch: bool, partial_tail: bool, n_hours: int, config: DisruptionConfig,
) -> float:
    baseline = config.base_floor + (1.0 - config.base_floor) * min(1.0, max(0.0, (n_baseline - 1) / (config.full_baseline_weeks - 1)))
    agree_idx = min(2, max(0, n_agree - 1))
    control = config.control_factor.get(control_basis, 0.0)
    duration = config.single_hour_factor if n_hours == 1 else 1.0
    confidence = min_covered_frac * baseline * config.agree[agree_idx] * control
    if dst_mismatch:
        confidence *= config.dst_factor
    if partial_tail:
        confidence *= config.partial_factor
    confidence *= duration
    return round(min(config.conf_cap, max(config.conf_floor, confidence)), 3)


def _hit(row: dict[str, object], spec: MetricSpec, config: DisruptionConfig) -> MetricHit | None:
    if not row["eligible"] or row["surprise"] is None or row["observed"] is None or row["expected"] is None:
        return None
    observed = float(row["observed"])
    surprise_value = float(row["surprise"])
    if spec.direction == "drop":
        flag = bool(row["testable"]) and float(row["expected"]) >= spec.min_expected and observed <= spec.max_frac * float(row["expected"]) and surprise_value >= spec.flag_surprise
        support = bool(row["testable"]) and float(row["expected"]) >= spec.min_expected and observed <= spec.max_frac * float(row["expected"]) and surprise_value >= spec.support_surprise
        cont = bool(row["testable"]) and float(row["expected"]) >= spec.min_expected and observed <= spec.max_frac * float(row["expected"]) and surprise_value >= spec.continue_surprise
    else:
        flag = observed >= spec.min_obs_flag and surprise_value >= spec.flag_surprise
        support = observed >= spec.min_obs_support and surprise_value >= spec.support_surprise
        cont = surprise_value >= spec.continue_surprise and observed >= spec.min_obs_support
    if flag:
        role = Role.flag
    elif support:
        role = Role.support
    elif cont:
        role = Role.cont
    else:
        return None
    return MetricHit(
        metric=spec.name, hour=row["t"], observed=observed, expected=float(row["expected"]),
        ratio=None if row["ratio"] is None else float(row["ratio"]), surprise=surprise_value,
        severity=min(1.0, surprise_value / config.surprise_full), role=role, is_flag=flag, is_support=support,
        is_continue=cont, n_baseline=int(row["n_baseline"]),
    )


def find_candidates(
    series: pl.DataFrame,
    config: DisruptionConfig = DisruptionConfig(),
    *,
    window_end: datetime | None = None,
) -> list[Candidate]:
    if not set(BASELINE_SCHEMA).issubset(series.columns):
        raise ValueError("series must conform to BASELINE_SCHEMA")
    if series.is_empty():
        return []

    metric_order = {spec.name: index for index, spec in enumerate(METRICS)}
    spec_by_name = {spec.name: spec for spec in config.baseline.metrics}
    rows_by_airfield: dict[str, dict[datetime, dict[str, dict[str, object]]]] = {}
    hits_by_airfield: dict[str, dict[datetime, list[tuple[MetricHit, dict[str, object]]]]] = {}
    for row in series.iter_rows(named=True):
        airfield = row["airfield"]
        hour = row["t"]
        rows_by_airfield.setdefault(airfield, {}).setdefault(hour, {})[row["metric"]] = row
        spec = spec_by_name.get(row["metric"])
        if spec is None:
            continue
        hit = _hit(row, spec, config)
        if hit is not None:
            hits_by_airfield.setdefault(airfield, {}).setdefault(hour, []).append((hit, row))

    candidates: list[Candidate] = []
    for airfield, hour_rows in rows_by_airfield.items():
        hit_hours = hits_by_airfield.get(airfield, {})
        ordered_hours = sorted(hour_rows)
        seeds = {
            hour for hour, hits in hit_hours.items()
            if any(hit.is_flag for hit, _ in hits)
        }
        continuations = {
            hour for hour, hits in hit_hours.items()
            if any(hit.is_continue for hit, _ in hits)
        }

        # First grow each seed through immediately adjacent continuing hours.
        active_hours: set[datetime] = set()
        for seed in sorted(seeds):
            component = {seed}
            frontier = [seed]
            while frontier:
                current = frontier.pop()
                for neighbor in (current - timedelta(hours=1), current + timedelta(hours=1)):
                    if neighbor in continuations and neighbor not in component:
                        component.add(neighbor)
                        frontier.append(neighbor)
            active_hours.update(component)

        active_components: list[list[datetime]] = []
        for hour in sorted(active_hours):
            if active_components and hour == active_components[-1][-1] + timedelta(hours=1):
                active_components[-1].append(hour)
            else:
                active_components.append([hour])

        # Only eligible, role-free, low-movement hours may bridge active components.
        runs: list[list[datetime]] = []
        current_run = list(active_components[0]) if active_components else []
        for component in active_components[1:]:
            previous_end = current_run[-1]
            next_start = component[0]
            gap = int((next_start - previous_end).total_seconds() // 3600) - 1
            quiet_hours: list[datetime] = []
            bridgeable = 0 < gap <= config.bridge_hours
            if bridgeable:
                for offset in range(1, gap + 1):
                    quiet_hour = previous_end + timedelta(hours=offset)
                    quiet_rows = hour_rows.get(quiet_hour)
                    if quiet_rows is None or len(quiet_rows) < len(config.baseline.metrics):
                        bridgeable = False
                        break
                    if any(row.get("eligible") is not True for row in quiet_rows.values()):
                        bridgeable = False
                        break
                    if hit_hours.get(quiet_hour):
                        bridgeable = False
                        break
                    movement_row = quiet_rows.get("movements_per_hour")
                    if (
                        movement_row is None
                        or movement_row.get("expected") is None
                        or movement_row.get("observed") is None
                        or float(movement_row["expected"]) >= 6.0
                        or float(movement_row["observed"]) >= 6.0
                    ):
                        bridgeable = False
                        break
                    quiet_hours.append(quiet_hour)
            if bridgeable:
                current_run.extend(quiet_hours)
                current_run.extend(component)
            else:
                runs.append(current_run)
                current_run = list(component)
        if current_run:
            runs.append(current_run)

        for active_run in runs:
            first = active_run[0]
            last = active_run[-1]
            all_hours = tuple(
                first + timedelta(hours=index)
                for index in range(int((last - first).total_seconds() // 3600) + 1)
            )
            run_hits = [item for hour in active_run for item in hit_hours.get(hour, [])]
            seed_hits = [hit for hit, _ in run_hits if hit.is_flag]
            if not seed_hits:
                continue

            primary = max(
                [hit for hit, _ in run_hits if hit.is_flag or hit.is_continue],
                key=lambda hit: (hit.severity, -metric_order.get(hit.metric, 999), -hit.hour.timestamp()),
            )
            supporting: list[MetricHit] = []
            for metric in config.baseline.metrics:
                if metric.name == primary.metric:
                    continue
                metric_hits = [
                    hit for hit, _ in run_hits
                    if hit.metric == metric.name and (hit.is_support or hit.is_flag or hit.is_continue)
                ]
                if metric_hits:
                    supporting.append(max(metric_hits, key=lambda hit: (hit.severity, -hit.hour.timestamp())))
            supporting.sort(key=lambda hit: metric_order.get(hit.metric, 999))

            detail_rows = [
                row
                for hour in all_hours
                for row in hour_rows.get(hour, {}).values()
            ]
            detail = pl.DataFrame(detail_rows, schema=BASELINE_SCHEMA).sort(["metric", "t"])
            eligible_run_rows = [
                row for hour in all_hours for row in hour_rows.get(hour, {}).values()
                if row.get("eligible") is True
            ]
            active_hit_rows = [
                row for hour in active_run for hit, row in hit_hours.get(hour, [])
                if hit.is_flag or hit.is_continue
            ]
            min_coverage = min(float(row["covered_frac"] or 0.0) for row in active_hit_rows)
            baseline_min = min(int(row["n_baseline"]) for row in eligible_run_rows)
            partial_tail = any(bool(row["partial"]) for row in eligible_run_rows)
            dst_mismatch = any(bool(row["dst_mismatch"]) for row in active_hit_rows)
            controls = {row["control_basis"] for row in active_hit_rows}
            control_basis = "enroute" if "enroute" in controls else "ground"
            n_agree = 1 + len(supporting)
            run_hours = len(all_hours)
            score = score_candidate(primary, len(supporting), run_hours, config)
            confidence = confidence_candidate(
                min_covered_frac=min_coverage,
                n_baseline=baseline_min,
                n_agree=n_agree,
                control_basis=control_basis,
                dst_mismatch=dst_mismatch,
                partial_tail=partial_tail,
                n_hours=run_hours,
                config=config,
            )
            end = last + timedelta(hours=1)
            if window_end is not None:
                end = min(end, window_end)
            candidates.append(Candidate(
                airfield=airfield,
                start=first,
                end=end,
                hours=all_hours,
                primary=primary,
                supporting=tuple(supporting),
                n_hours=run_hours,
                n_baseline_min=baseline_min,
                weeks=config.baseline.weeks,
                min_covered_frac=min_coverage,
                partial_tail=partial_tail,
                dst_mismatch=dst_mismatch,
                control_basis=control_basis,
                score=score,
                confidence=confidence,
                detail=detail,
            ))

    return sorted(candidates, key=lambda candidate: (candidate.start, candidate.airfield))


def detect_disruptions(
    hourly: pl.DataFrame, baseline_hourly: pl.DataFrame, *, config: DisruptionConfig = DisruptionConfig(),
    allow_partial_tail: bool = False, window_end: datetime | None = None,
) -> list[Candidate]:
    series = build_baseline_series(hourly, baseline_hourly, config=config.baseline, allow_partial_tail=allow_partial_tail)
    return find_candidates(series, config, window_end=window_end)
