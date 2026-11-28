"""Event construction and runners for the airport disruption detector."""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from seclayer.airfields import MONITORED, Airfield
from seclayer.config import get_settings
from seclayer.detectors.baselines import (
    BASELINE_SCHEMA,
    HOURLY_STORE_SCHEMA,
    DEFAULT_BASELINE_WEEKS,
    BaselineSeriesStore,
    HourlyFeatureStore,
    build_baseline_series,
)
from seclayer.detectors.config import DEFAULT_CONFIG, TrackConfig
from seclayer.detectors.disruption import Candidate, DisruptionConfig, detect_disruptions
from seclayer.detectors.features import compute_airfield_features
from seclayer.detectors.schemas import HOURLY_SCHEMA, conform_to, empty_hourly
from seclayer.detectors.tracks import DataInterval
from seclayer.evidence import EmptyTrackError, EvidenceStore, number_evidence
from seclayer.evidence.copernicus import Chip, CopernicusClient, chips_to_evidence, copernicus_source, fetch_chips
from seclayer.filters import EventFilter
from seclayer.ingest.history import GroundTruthEvent, data_intervals, scan_history
from seclayer.models import (
    Baseline,
    Event,
    EventType,
    Evidence,
    EvidenceKind,
    Location,
    Provenance,
    Source,
    Subject,
    SubjectKind,
    TimeInfo,
    new_event_id,
    utcnow,
)
from seclayer.sites import lookup_airfield
from seclayer.store import MAX_LIMIT, EventStore

log = logging.getLogger("seclayer.airport_disruption")
DETECTOR_NAME, DETECTOR_VERSION = "airport_disruption", "0.1"
SOURCE_LICENSES = {
    "adsb.lol": "ODbL-1.0",
    "adsb.lol-history": "ODbL-1.0",
    "adsb.fi": "adsb.fi open data terms (non-commercial, attribution to adsb.fi)",
}
GUARD_GAP = timedelta(hours=2)
ESCALATION_DELTA = 0.15
MAX_EVENTS_PER_INCIDENT = 3
MAX_TRACK_AIRCRAFT = 20
TRACK_MAX_POINTS = 300
TRACK_PAD = timedelta(minutes=10)
RELATED_RADIUS_KM = 100.0


class EvidenceWriter(Protocol):
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime,
                 evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...

    def put_track_geojson(self, states: pl.DataFrame, *, source: str, captured_at: datetime,
                          evidence_id: str = "ev1", **kwargs: Any) -> Evidence: ...


@dataclass
class DisruptionRunReport:
    airfields: list[str]
    candidates: int = 0
    suppressed_low_confidence: int = 0
    suppressed_by_guard: int = 0
    inserted: int = 0
    events: list[Event] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    series_rows: int = 0
    series: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=BASELINE_SCHEMA))


def resolve_airfield(icao: str, known: Mapping[str, Airfield] | None = None) -> Airfield:
    """known first, then sites.lookup_airfield (MONITORED, then catalog). Raises KeyError(icao) if unknown."""
    if known is not None and icao in known:
        return known[icao]
    found = lookup_airfield(icao)
    if found is None:
        raise KeyError(icao)
    return found


def other_monitored(airfield: Airfield, known: Mapping[str, Airfield] | None = None) -> list[Airfield]:
    """known=None -> MONITORED minus airfield. Else the values of ``known`` minus airfield."""
    source = MONITORED if known is None else known
    return [field for code, field in source.items() if code != airfield.icao]


def select_track_states(states: pl.DataFrame, manoeuvres: pl.DataFrame, cand: Candidate,
                        *, max_aircraft: int = MAX_TRACK_AIRCRAFT) -> pl.DataFrame:
    if states.is_empty() or manoeuvres.is_empty():
        return states.head(0)
    relevant = manoeuvres.filter(
        (pl.col("airfield") == cand.airfield)
        & pl.col("kind").is_in(["diversion", "hold", "go_around"])
        & (pl.col("t_key") >= cand.start)
        & (pl.col("t_key") < cand.end)
    )
    if relevant.is_empty():
        return states.head(0)
    rank = pl.when(pl.col("kind") == "diversion").then(0).when(pl.col("kind") == "hold").then(1).otherwise(2)
    selected = relevant.with_columns(rank.alias("_rank"), (pl.col("t_end") - pl.col("t_start")).dt.total_seconds().alias("_duration"))
    aircraft = selected.sort(["_rank", "_duration"], descending=[False, True]).unique("icao24", keep="first").head(max_aircraft)["icao24"].to_list()
    return states.filter(
        pl.col("icao24").is_in(aircraft)
        & (pl.col("t") >= cand.start - TRACK_PAD)
        & (pl.col("t") <= cand.end)
    ).sort(["icao24", "t"])


def coverage_payload(cand: Candidate, hourly: pl.DataFrame, config: DisruptionConfig,
                     *, baseline_sources: Sequence[str]) -> dict[str, Any]:
    rows = hourly.filter((pl.col("airfield") == cand.airfield) & pl.col("hour").is_in(list(cand.hours)))
    weeks_used = [
        {"metric": row["metric"], "hour": row["t"].astimezone(UTC).isoformat().replace("+00:00", "Z"),
         "samples": [{"t": sample["t"].astimezone(UTC).isoformat().replace("+00:00", "Z"), "source": sample["source"]}
                     for sample in (row["baseline_samples"] or [])]}
        for row in cand.detail.iter_rows(named=True)
    ]
    used_sources = sorted({
        _source_name(sample["source"])
        for row in cand.detail.iter_rows(named=True)
        for sample in (row["baseline_samples"] or [])
    })
    role_by_key = {(hit.metric, hit.hour): hit.role.value for hit in (cand.primary, *cand.supporting)}
    hours_payload = []
    for row in rows.iter_rows(named=True):
        hour = row["hour"]
        metrics = []
        for detail in cand.detail.filter(pl.col("t") == hour).iter_rows(named=True):
            key = (detail["metric"], hour)
            metrics.append({
                "metric": detail["metric"], "observed": detail["observed"], "expected": detail["expected"],
                "surprise": detail["surprise"], "role": role_by_key.get(key),
                "n_baseline": detail["n_baseline"], "dst_mismatch": detail["dst_mismatch"],
            })
        hours_payload.append({
            "hour": hour.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "metrics": metrics, "covered_frac": row["covered_frac"], "complete": row["complete"],
            "n_samples": row["n_samples"], "n_samples_ground": row["n_samples_ground"],
            "n_samples_enroute": row["n_samples_enroute"],
            "partial": not row["complete"],
        })
    return {
        "schema": "airport_disruption_coverage@1",
        "airfield": cand.airfield,
        "window": {"start": cand.start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                   "end": cand.end.astimezone(UTC).isoformat().replace("+00:00", "Z")},
        "weeks": cand.weeks,
        "baseline_weeks_used": weeks_used,
        "hours": hours_payload,
        "baseline_sources": used_sources,
        "control_basis": cand.control_basis,
        "ground_level": float(cand.detail["ground_level"].drop_nulls().max()) if cand.detail.height else None,
        "thresholds": {"min_confidence": config.min_confidence, "bridge_hours": config.bridge_hours,
                       "metrics": [{"name": metric.name, "flag_surprise": metric.flag_surprise,
                                    "support_surprise": metric.support_surprise,
                                    "continue_surprise": metric.continue_surprise}
                                   for metric in config.baseline.metrics]},
        "limits": [
            f"Thin baseline: {cand.weeks} same-weekday samples.",
            "Baseline is UTC aligned and can be one local hour off across DST changes.",
            "Historical heatmap data uses 10-second decimation; live polling and feeder coverage differ.",
            "Closures at hours with a norm below 6 movements per hour are invisible.",
            "Hour-grid time resolution is about +/-1 hour.",
            "EBBR and EBLG coverage radii overlap.",
        ],
    }


def build_event(cand: Candidate, *, run_id: str, detected_at: datetime | None = None,
                evidence: EvidenceWriter | None = None, states: pl.DataFrame | None = None,
                manoeuvres: pl.DataFrame | None = None, hourly: pl.DataFrame | None = None,
                chips: Sequence[Chip] = (), source_names: Sequence[str] = (),
                baseline_sources: Sequence[str] = (), config: DisruptionConfig = DisruptionConfig(),
                airfields: Mapping[str, Airfield] | None = None) -> Event:
    now = (detected_at or utcnow()).astimezone(UTC)
    af = resolve_airfield(cand.airfield, airfields)
    evidences: list[Evidence] = []
    if evidence is not None:
        if states is not None and manoeuvres is not None:
            track = select_track_states(states, manoeuvres, cand)
            if not track.is_empty():
                try:
                    evidences.append(evidence.put_track_geojson(
                        track, source="adsb.lol-history" if "adsb.lol-history" in source_names else (source_names[0] if source_names else "adsb.fi"),
                        captured_at=now, evidence_id="ev1", max_points=TRACK_MAX_POINTS,
                    ))
                except EmptyTrackError:
                    pass
        if hourly is not None:
            coverage_ev = evidence.put_json(coverage_payload(cand, hourly, config, baseline_sources=baseline_sources),
                                            kind=EvidenceKind.coverage,
                                            source="adsb.lol-history" if "adsb.lol-history" in source_names else (source_names[0] if source_names else "adsb.fi"),
                                            captured_at=now, evidence_id=f"ev{len(evidences) + 1}")
            evidences.append(coverage_ev)
    evidences.extend(chips_to_evidence(chips))
    evidences = number_evidence(evidences)
    all_source_names = list(dict.fromkeys([*source_names, *baseline_sources]))
    srcs = [Source(name=name, license=SOURCE_LICENSES.get(name, "unstated"), retrieved_at=now) for name in all_source_names]
    srcs.extend(source for source in [copernicus_source(chips)] if source is not None)
    observed = cand.primary.observed
    expected = cand.primary.expected
    ratio = cand.primary.ratio
    return Event(
        id=new_event_id(now), type=EventType.airport_disruption,
        time=TimeInfo(start=cand.start, end=cand.end, detected_at=now),
        location=Location(h3=af.h3, point=(af.lon, af.lat)),
        subject=Subject(kind=SubjectKind.airfield, airfield=cand.airfield),
        score=cand.score, confidence=cand.confidence,
        baseline=Baseline(metric=cand.primary.metric, observed=observed, expected=expected, ratio=ratio,
                          window_days=7 * cand.weeks),
        summary=_summary(cand),
        evidence=evidences,
        provenance=Provenance(detector=f"{DETECTOR_NAME}@{DETECTOR_VERSION}", run_id=run_id, sources=srcs),
    )


def _summary(cand: Candidate) -> str:
    hit = cand.primary
    peak = hit.hour.astimezone(UTC).strftime("%H:00 UTC")
    if hit.metric == "movements_per_hour":
        base = f"Movements fell to {hit.observed:g}/h vs {hit.expected:.0f} expected at {cand.airfield} (peak {peak}, {cand.n_hours} h)"
    elif hit.metric == "holds_per_hour":
        norm = f"{hit.ratio:.1f}x the {cand.weeks}-week norm" if hit.ratio is not None else f"vs {hit.expected:.1f} expected"
        base = f"{hit.observed:.0f} aircraft holding at {cand.airfield}, {norm}"
    else:
        label = "diversions" if hit.metric == "diversions_per_hour" else "go-arounds"
        base = f"{hit.observed:.0f} {label} in one hour at {cand.airfield} vs {hit.expected:.1f} expected"
    support_names = {
        "holds_per_hour": "aircraft holding", "diversions_per_hour": "diversions",
        "go_arounds_per_hour": "go-arounds", "movements_per_hour": "movements",
    }
    support = ", ".join(f"{item.observed:g} {support_names[item.metric]}" for item in cand.supporting)
    text = f"{base}; {support}." if support else f"{base}."
    text += f" Baseline: {hit.n_baseline} of {cand.weeks} same-weekday samples used."
    if cand.partial_tail:
        text += " (partial hour)"
    return text if len(text) <= 500 else text[:499] + "…"


def suppress_continuations(cands: Sequence[Candidate], store: EventStore) -> tuple[list[tuple[Candidate, list[str]]], int]:
    out: list[tuple[Candidate, list[str]]] = []
    suppressed = 0
    for cand in cands:
        existing = store.query(EventFilter(type=[EventType.airport_disruption], airfield=[cand.airfield],
                                           since=cand.start - GUARD_GAP, until=cand.end + GUARD_GAP),
                               limit=MAX_LIMIT).items
        matches = [event for event in existing if event.time.start - GUARD_GAP <= cand.end
                   and cand.start <= event.time.end + GUARD_GAP]
        if not matches:
            out.append((cand, []))
            continue
        max_score = max(event.score for event in matches)
        if cand.score - max_score >= ESCALATION_DELTA and len(matches) < MAX_EVENTS_PER_INCIDENT:
            newest = sorted(matches, key=lambda event: event.time.start, reverse=True)[:5]
            out.append((cand, [event.id for event in newest]))
        else:
            suppressed += 1
    return out, suppressed


def link_related(events: Sequence[Event], airfields: Mapping[str, Airfield] | None = None) -> list[Event]:
    linked = list(events)
    for index, first in enumerate(linked):
        first_af = resolve_airfield(first.subject.airfield, airfields)
        related = list(first.related)
        for other_index, second in enumerate(linked):
            if index == other_index or first.subject.airfield == second.subject.airfield:
                continue
            if first.time.start > second.time.end or second.time.start > first.time.end:
                continue
            second_af = resolve_airfield(second.subject.airfield, airfields)
            lat1, lat2 = math.radians(first_af.lat), math.radians(second_af.lat)
            dlat = lat2 - lat1
            dlon = math.radians(second_af.lon - first_af.lon)
            a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
            distance = 6371.0 * 2 * math.asin(math.sqrt(a))
            if distance <= RELATED_RADIUS_KM and second.id not in related:
                related.append(second.id)
        linked[index] = first.model_copy(update={"related": related})
    return linked


def _feature_for_history(data_dir: Path, airfield: str, start: datetime, end: datetime,
                         track_config: TrackConfig) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    states = scan_history(data_dir, airfield, start, end).collect()
    intervals = data_intervals(data_dir, airfield, start, end)
    features = compute_airfield_features(states, MONITORED[airfield], config=track_config, start=start, end=end,
                                         data_intervals=intervals, other_airfields=other_monitored(MONITORED[airfield]),
                                         densify=True, keep_points=False)
    return states, features.manoeuvres, features.hourly


def _read_hourly(data_dir: Path, airfield: str, start: datetime, end: datetime) -> pl.DataFrame:
    """Read cached hours without creating a store directory (dry-run must be read-only)."""
    root = Path(data_dir) / "features" / "hourly"
    path = root / f"airfield={airfield}.parquet"
    if not path.is_file():
        return pl.DataFrame(schema=HOURLY_SCHEMA)
    reader = object.__new__(HourlyFeatureStore)
    reader.root = root
    reader.schema = HOURLY_STORE_SCHEMA
    provenance_frame = reader.read_with_provenance(airfield, start, end)
    return (
        provenance_frame.select([*HOURLY_SCHEMA, "source", "computed_at"]).sort(["airfield", "hour"])
    )


def _baseline_sources(hourly: pl.DataFrame) -> list[str]:
    """Return exact source labels actually used by the cached baseline samples."""
    if "source" not in hourly.columns:
        return []
    return sorted({_source_name(source) for source in hourly["source"].drop_nulls().to_list()})


def _source_name(source: str) -> str:
    if source in {"history", "adsb.lol-history"}:
        return "adsb.lol-history"
    if source == "live":
        return "adsb.fi"
    return source


def _candidate_sources(cand: Candidate) -> list[str]:
    return sorted({
        _source_name(sample["source"])
        for row in cand.detail.iter_rows(named=True)
        for sample in (row["baseline_samples"] or [])
    })


def prepare_baseline(data_dir: Path, airfield: str, for_start: datetime, for_end: datetime, *,
                     weeks: int = DEFAULT_BASELINE_WEEKS, track_config: TrackConfig = DEFAULT_CONFIG,
                     force: bool = False) -> int:
    hourly_store = HourlyFeatureStore.from_data_dir(data_dir)
    written = 0
    for week in range(1, weeks + 1):
        start = _floor_hour(for_start - timedelta(days=7 * week))
        end = _ceil_hour(for_end - timedelta(days=7 * week))
        cached = hourly_store.read(airfield, start, end)
        if not force and cached.height >= int((end - start).total_seconds() // 3600):
            continue
        if not data_intervals(data_dir, airfield, start, end):
            continue
        _, _, hourly = _feature_for_history(data_dir, airfield, start, end, track_config)
        written += hourly_store.upsert(hourly, source="history", only_complete=True)
    return written


def _floor_hour(value: datetime) -> datetime:
    value = value.astimezone(UTC)
    return value.replace(minute=0, second=0, microsecond=0)


def _ceil_hour(value: datetime) -> datetime:
    floor = _floor_hour(value)
    return floor if floor == value.astimezone(UTC) else floor + timedelta(hours=1)


def _report_for(cands: Sequence[Candidate], series: pl.DataFrame, airfields: list[str], *,
                hourly: pl.DataFrame, states: pl.DataFrame, manoeuvres: pl.DataFrame,
                source_names: Sequence[str], baseline_sources: Sequence[str], run_id: str,
                detected_at: datetime | None, store: EventStore | None, evidence: EvidenceWriter | None,
                config: DisruptionConfig, dry_run: bool, bypass_guard: bool,
                with_chips: bool = False, copernicus: CopernicusClient | None = None,
                airfields_by_icao: Mapping[str, Airfield] | None = None) -> DisruptionRunReport:
    report = DisruptionRunReport(airfields=airfields, candidates=len(cands), series=series)
    viable = [c for c in cands if c.confidence >= config.min_confidence]
    report.suppressed_low_confidence = len(cands) - len(viable)
    selected = [(c, []) for c in viable]
    if store is not None and not bypass_guard:
        selected, report.suppressed_by_guard = suppress_continuations(viable, store)
    events: list[Event] = []
    observed_sources = source_names
    if "source" in states.columns and states.height:
        observed_sources = sorted({_source_name(value) for value in states["source"].drop_nulls().to_list()})
    for cand, related_ids in selected:
        chips: Sequence[Chip] = ()
        if with_chips and isinstance(evidence, EvidenceStore) and not dry_run:
            chips = fetch_chips(evidence, when=cand.start, airfield=cand.airfield, client=copernicus,
                                site=resolve_airfield(cand.airfield, airfields_by_icao))
        event = build_event(cand, run_id=run_id, detected_at=detected_at, evidence=evidence, states=states,
                            manoeuvres=manoeuvres, hourly=hourly, chips=chips, source_names=observed_sources,
                            baseline_sources=_candidate_sources(cand), config=config, airfields=airfields_by_icao)
        events.append(event.model_copy(update={"related": related_ids}))
    report.events = link_related(events, airfields_by_icao)
    if store is not None and not dry_run:
        report.inserted = store.append(report.events)
    return report


def run_backtest_event(event: GroundTruthEvent, *, data_dir: Path, store: EventStore | None = None,
                       weeks: int = DEFAULT_BASELINE_WEEKS, pad_hours: float = 1.0,
                       track_config: TrackConfig = DEFAULT_CONFIG, config: DisruptionConfig = DisruptionConfig(),
                       evidence: EvidenceWriter | None = None, with_chips: bool = False,
                       copernicus: CopernicusClient | None = None, run_id: str | None = None,
                       detected_at: datetime | None = None, dry_run: bool = False,
                       bypass_guard: bool = False) -> DisruptionRunReport:
    config = replace(config, baseline=replace(config.baseline, weeks=weeks))
    pad_before = event.pad_before_h if event.pad_before_h is not None else pad_hours
    pad_after = event.pad_after_h if event.pad_after_h is not None else pad_hours
    start = _floor_hour(event.start - timedelta(hours=pad_before))
    end = _ceil_hour(event.end + timedelta(hours=pad_after))
    intervals = data_intervals(data_dir, event.airfield, start, end)
    if not intervals:
        return DisruptionRunReport(airfields=[event.airfield], skipped={event.airfield: "no_data"})
    states = scan_history(data_dir, event.airfield, start, end).collect()
    feature_result = compute_airfield_features(states, MONITORED[event.airfield], config=track_config,
                                               start=start, end=end, data_intervals=intervals,
                                               other_airfields=other_monitored(MONITORED[event.airfield]),
                                               densify=True, keep_points=False)
    hourly = feature_result.hourly
    baseline_frames: list[pl.DataFrame] = []
    hourly_store = HourlyFeatureStore.from_data_dir(data_dir) if not dry_run else None
    for week in range(1, weeks + 1):
        baseline_start = _floor_hour(start - timedelta(days=7 * week))
        baseline_end = _ceil_hour(end - timedelta(days=7 * week))
        cached = _read_hourly(data_dir, event.airfield, baseline_start, baseline_end)
        if cached.filter(pl.col("complete")).height >= int((baseline_end - baseline_start).total_seconds() // 3600):
            baseline_frames.append(cached)
            continue
        if not data_intervals(data_dir, event.airfield, baseline_start, baseline_end):
            baseline_frames.append(cached)
            continue
        _, _, calculated = _feature_for_history(data_dir, event.airfield, baseline_start, baseline_end, track_config)
        complete = calculated.filter(pl.col("complete"))
        if hourly_store is not None:
            hourly_store.upsert(complete, source="history", only_complete=True)
        baseline_frames.append(complete.with_columns(pl.lit("history").alias("source")))
    history = pl.concat(baseline_frames, how="diagonal_relaxed") if baseline_frames else pl.DataFrame(schema={**HOURLY_SCHEMA, "source": pl.String})
    if not dry_run:
        hourly_store = HourlyFeatureStore.from_data_dir(data_dir)
        hourly_store.upsert(hourly, source="history", only_complete=True)
    series = build_baseline_series(hourly, history, config=config.baseline, computed_at=detected_at)
    candidates = detect_disruptions(hourly, history, config=config)
    if not any(row.get("reason") != "no_baseline" for row in series.iter_rows(named=True)):
        return DisruptionRunReport(airfields=[event.airfield], skipped={event.airfield: "no_baseline"}, series=series)
    # Keep diagnostic rows for every evaluated target hour, even when the detector emits no candidate.
    persist = store is not None and not dry_run
    series_rows = BaselineSeriesStore.from_data_dir(data_dir).upsert(series) if persist else 0
    report = _report_for(candidates, series, [event.airfield], hourly=hourly,
                         states=states,
                         manoeuvres=feature_result.manoeuvres,
                         source_names=["adsb.lol-history"], baseline_sources=_baseline_sources(history),
                         run_id=run_id or f"backtest-{event.event_id}", detected_at=detected_at,
                         store=store, evidence=evidence, config=config, dry_run=dry_run,
                         bypass_guard=bypass_guard, with_chips=with_chips, copernicus=copernicus, airfields_by_icao=in_call)
    report.series_rows = series_rows
    return report


def run_window(states: pl.DataFrame | pl.LazyFrame, now: datetime, *, store: EventStore, data_dir: Path,
               airfields: Sequence[str] | None = None, lookback: timedelta = timedelta(hours=6),
               data_intervals: Mapping[str, Sequence[DataInterval]] | Sequence[DataInterval] | None = None,
               weeks: int = DEFAULT_BASELINE_WEEKS, track_config: TrackConfig = DEFAULT_CONFIG,
               config: DisruptionConfig = DisruptionConfig(), evidence: EvidenceWriter | None = None,
               with_chips: bool = False, copernicus: CopernicusClient | None = None,
               run_id: str | None = None, persist: bool = True, bypass_guard: bool = False,
               airfield_objects: Mapping[str, Airfield] | None = None) -> DisruptionRunReport:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    start = _floor_hour(now - lookback)
    chosen = list(MONITORED) if airfields is None else list(airfields)
    if not chosen:
        return DisruptionRunReport(airfields=[], skipped={})
    selected_fields = [resolve_airfield(a, airfield_objects) for a in chosen]
    in_call = {a.icao: a for a in selected_fields}
    hourly_parts: list[pl.DataFrame] = []
    maneuver_parts: list[pl.DataFrame] = []
    for af in selected_fields:
        intervals = data_intervals.get(af.icao, ()) if isinstance(data_intervals, Mapping) else data_intervals
        fr = compute_airfield_features(states, af, config=track_config, start=start, end=now,
                                       data_intervals=intervals, other_airfields=other_monitored(af, in_call), densify=True)
        hourly_parts.append(fr.hourly)
        maneuver_parts.append(fr.manoeuvres)
    hourly = pl.concat(hourly_parts) if hourly_parts else empty_hourly()
    if persist:
        HourlyFeatureStore.from_data_dir(data_dir).upsert(hourly, source="live", only_complete=True)
    series_parts: list[pl.DataFrame] = []
    all_candidates: list[Candidate] = []
    skipped: dict[str, str] = {}
    for af in selected_fields:
        target = hourly.filter(pl.col("airfield") == af.icao)
        base = _read_hourly(data_dir, af.icao, start - timedelta(days=7 * weeks), now - timedelta(days=7))
        if base.filter(pl.col("complete")).is_empty():
            skipped[af.icao] = "no_baseline"
            report_series = build_baseline_series(target, base, config=config.baseline, allow_partial_tail=True, computed_at=now)
            series_parts.append(report_series)
            continue
        series_parts.append(build_baseline_series(target, base, config=config.baseline, allow_partial_tail=True, computed_at=now))
        all_candidates.extend(detect_disruptions(target, base, config=config, allow_partial_tail=True, window_end=now))
    series = pl.concat(series_parts) if series_parts else pl.DataFrame(schema=BASELINE_SCHEMA)
    rows = BaselineSeriesStore.from_data_dir(data_dir).upsert(series) if persist else 0
    report = _report_for(all_candidates, series, chosen, hourly=hourly,
                         states=states.collect() if isinstance(states, pl.LazyFrame) else states,
                         manoeuvres=pl.concat(maneuver_parts) if maneuver_parts else pl.DataFrame(),
                         source_names=["adsb.fi"], baseline_sources=["adsb.fi"], run_id=run_id or f"live-{now:%Y%m%dT%H%M%SZ}",
                         detected_at=now, store=store, evidence=evidence, config=config,
                         dry_run=not persist, bypass_guard=bypass_guard,
                         with_chips=with_chips, copernicus=copernicus)
    report.series_rows = rows
    report.skipped.update(skipped)
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m seclayer.detectors.airport_disruption")
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare-baseline")
    prep.add_argument("--data-dir", type=Path, default=get_settings().data_dir)
    prep.add_argument("--airfield", required=True, choices=sorted(MONITORED))
    prep.add_argument("--start", required=True)
    prep.add_argument("--end", required=True)
    prep.add_argument("--weeks", type=int, default=DEFAULT_BASELINE_WEEKS)
    prep.add_argument("--force", action="store_true")
    backtest = sub.add_parser("backtest")
    backtest.add_argument("--data-dir", type=Path, default=get_settings().data_dir)
    backtest.add_argument("--ground-truth", type=Path)
    backtest.add_argument("--events", default="core")
    backtest.add_argument("--event", help=argparse.SUPPRESS)
    backtest.add_argument("--weeks", type=int, default=DEFAULT_BASELINE_WEEKS)
    backtest.add_argument("--pad-hours", type=float, default=1.0)
    backtest.add_argument("--dry-run", action="store_true")
    backtest.add_argument("--allow-repeat", "--bypass-guard", dest="allow_repeat", action="store_true")
    backtest.add_argument("--chips", "--with-chips", dest="chips", action="store_true")
    backtest.add_argument("--no-evidence", action="store_true")
    backtest.add_argument("--run-id")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from seclayer.ingest.history import DEFAULT_GROUND_TRUTH, load_ground_truth, select_events
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    if args.command == "prepare-baseline":
        try:
            start = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
            end = datetime.fromisoformat(args.end.replace("Z", "+00:00"))
            if start.tzinfo is None or end.tzinfo is None:
                raise ValueError("timestamps must include a timezone")
            count = prepare_baseline(args.data_dir, args.airfield, start.astimezone(UTC), end.astimezone(UTC),
                                     weeks=args.weeks, force=args.force)
        except ValueError as exc:
            print(f"bad time: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"hours_written": count}))
        return 0
    try:
        events = load_ground_truth(args.ground_truth or DEFAULT_GROUND_TRUTH)
        selected = select_events(events, args.event if args.event else args.events)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    settings = get_settings()
    store = None if args.dry_run else EventStore(args.data_dir / "events")
    evidence = None if args.dry_run or args.no_evidence else EvidenceStore(args.data_dir / "evidence")
    no_data = 0
    for event in selected:
        report = run_backtest_event(event, data_dir=args.data_dir, store=store, evidence=evidence,
                                    weeks=args.weeks, pad_hours=args.pad_hours, with_chips=args.chips,
                                    run_id=args.run_id, dry_run=args.dry_run,
                                    bypass_guard=args.allow_repeat)
        no_data += report.skipped.get(event.airfield) == "no_data"
        print(f"event={event.event_id} airfield={event.airfield} candidates={report.candidates} "
              f"suppressed_low_conf={report.suppressed_low_confidence} "
              f"suppressed_guard={report.suppressed_by_guard} inserted={report.inserted} "
              f"skipped={report.skipped.get(event.airfield) or '-'}", file=sys.stderr)
        for item in report.events:
            print(json.dumps(item.model_dump(mode="json"), sort_keys=True))
    return 3 if selected and no_data == len(selected) else 0


if __name__ == "__main__":
    raise SystemExit(main())
