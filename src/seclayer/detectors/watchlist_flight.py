"""watchlist_flight detector: sanctioned aircraft seen in European airspace (CLAUDE.md section 4.2)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from seclayer.config import get_settings
from seclayer.evidence import EmptyTrackError, number_evidence
from seclayer.filters import EventFilter
from seclayer.ingest.schema import conform
from seclayer.models import (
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
from seclayer.regions import region_mask
from seclayer.store import MAX_LIMIT, EventStore
from seclayer.watchlist.build import (
    AIRCRAFT_DB_LICENSE,
    OPENSANCTIONS_LICENSE,
    WATCHLIST_SCHEMA,
    load_watchlist,
    load_watchlist_meta,
    normalize_registration,
)

log = logging.getLogger("seclayer.watchlist_flight")

DETECTOR_NAME, DETECTOR_VERSION = "watchlist_flight", "0.1"
SYNTHETIC_RUN_PREFIX, SYNTHETIC_SOURCE, SYNTHETIC_SUMMARY_PREFIX = "synthetic-", "synthetic-replay", "SYNTHETIC: "
SYNTHETIC_ICAO24 = "00ffee"
SYNTHETIC_REGISTRATION = "XX-SYN01"
SYNTHETIC_OPERATOR = "Synthetic Demo Operator"
SYNTHETIC_TYPE_CODE = "ZZZZ"
SOURCE_LICENSES: dict[str, str] = {
    "adsb.lol": "ODbL-1.0",
    "adsb.lol-history": "ODbL-1.0",
    "synthetic-replay": "synthetic",
    "adsb.fi": "adsb.fi open data terms (non-commercial, attribution to adsb.fi)",
}


class MatchBasis(StrEnum):
    hex_and_reg = "hex_and_reg"
    hex_only = "hex_only"
    reg_only = "reg_only"
    hex_reregistered = "hex_reregistered"
    reg_hex_conflict = "reg_hex_conflict"


PROGRAM_WEIGHT = {
    "US-RUSHAR": 0.80, "US-UKRRUS-REL": 0.80, "US-TERR": 0.75, "US-NON-PROLIF": 0.75, "US-NK": 0.75,
    "US-IRAN": 0.70, "US-CYB": 0.70, "US-BRUS": 0.65, "US-VEN": 0.60, "US-NARCO": 0.60,
}
DEFAULT_PROGRAM_WEIGHT = 0.60
BASIS_CONFIDENCE = {
    MatchBasis.hex_and_reg: 0.90, MatchBasis.hex_only: 0.80, MatchBasis.reg_only: 0.75,
    MatchBasis.hex_reregistered: 0.70, MatchBasis.reg_hex_conflict: 0.40,
}
_HEX_BASES = {MatchBasis.hex_and_reg, MatchBasis.hex_only, MatchBasis.hex_reregistered}
_BASIS_TEXT = {
    MatchBasis.hex_and_reg: "ICAO24 and registration",
    MatchBasis.hex_only: "ICAO24 only",
    MatchBasis.reg_only: "registration only",
    MatchBasis.hex_reregistered: "ICAO24 (registration differs)",
    MatchBasis.reg_hex_conflict: "registration (ICAO24 differs)",
}


@dataclass(frozen=True)
class DetectorConfig:
    gap: timedelta = timedelta(hours=2)
    min_samples: int = 1
    few_samples_threshold: int = 3
    few_samples_penalty: float = 0.15
    opensanctions_hex_penalty: float = 0.10
    alias_hex_penalty: float = 0.10
    airborne_bonus: float = 0.10
    long_sighting_bonus: float = 0.05
    long_sighting: timedelta = timedelta(minutes=30)
    confidence_floor: float = 0.30
    confidence_cap: float = 0.95


@dataclass(frozen=True)
class Sighting:
    entity_id: str
    icao24: str
    basis: MatchBasis
    wl: Mapping[str, Any]
    start: datetime
    end: datetime
    n: int
    n_airborne: int
    rows: pl.DataFrame = field(repr=False)


class EvidenceWriter(Protocol):
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime,
                 evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...

    def put_track_geojson(self, states: pl.DataFrame, *, source: str, captured_at: datetime,
                          evidence_id: str = "ev1", **kwargs: Any) -> Evidence: ...


# --------------------------------------------------------------------------- find_sightings

_REQUIRED = ("icao24", "t", "lat", "lon")
_HELPER_COLS = ("_row", "_reg_norm")


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def find_sightings(
    states: pl.LazyFrame | pl.DataFrame, watchlist: pl.DataFrame, config: DetectorConfig = DetectorConfig()
) -> list[Sighting]:
    lf = states.lazy() if isinstance(states, pl.DataFrame) else states
    schema = lf.collect_schema()
    for col in _REQUIRED:
        if col not in schema.names():
            raise ValueError(f"states missing required column: {col}")
    t_dtype = schema["t"]
    if not isinstance(t_dtype, pl.Datetime) or t_dtype.time_zone is None:
        raise ValueError("states column t must be a timezone-aware Datetime")
    if watchlist.is_empty():
        return []
    if "synthetic" not in watchlist.columns:
        watchlist = watchlist.with_columns(pl.lit(False).alias("synthetic"))

    fills = {
        "registration": pl.lit(None, dtype=pl.String),
        "callsign": pl.lit(None, dtype=pl.String),
        "type_code": pl.lit(None, dtype=pl.String),
        "on_ground": pl.lit(False),
        "alt_baro_ft": pl.lit(None, dtype=pl.Int32),
        "gs_kt": pl.lit(None, dtype=pl.Float32),
        "source": pl.lit("unknown"),
    }
    lf = lf.with_columns([e.alias(c) for c, e in fills.items() if c not in schema.names()])
    cleaned = pl.col("registration").str.to_uppercase().str.replace_all("[^A-Z0-9]", "")
    lf = lf.with_columns(
        pl.when(cleaned.str.len_chars() > 0).then(cleaned).otherwise(None).alias("_reg_norm")
    )
    hexes = watchlist["icao24"].drop_nulls().to_list()
    regs = watchlist["registration_norm"].drop_nulls().to_list()
    df = lf.filter((pl.col("icao24").is_in(hexes) | pl.col("_reg_norm").is_in(regs)).fill_null(False)).collect()

    df = df.filter(pl.col("lat").is_not_null() & pl.col("lon").is_not_null())
    if df.is_empty():
        return []
    df = df.filter(pl.Series(region_mask(df["lon"].to_list(), df["lat"].to_list()), dtype=pl.Boolean))
    if df.is_empty():
        return []
    df = df.with_row_index("_row")

    wl_small = watchlist.with_row_index("_wl").filter(
        (
            pl.col("icao24").is_in(df["icao24"].unique().to_list())
            | pl.col("registration_norm").is_in(df["_reg_norm"].drop_nulls().unique().to_list())
        ).fill_null(False)
    )
    if wl_small.is_empty():
        return []
    pairs = df.select("_row", "icao24", "_reg_norm").join(
        wl_small.select(
            "_wl", "entity_id",
            pl.col("icao24").alias("wl_icao24"), pl.col("registration_norm").alias("wl_reg"),
        ),
        how="cross",
    )
    hex_eq = (pl.col("wl_icao24") == pl.col("icao24")).fill_null(False)
    reg_eq = (pl.col("wl_reg") == pl.col("_reg_norm")).fill_null(False)
    pairs = pairs.filter(hex_eq | reg_eq).with_columns(
        pl.when(hex_eq & reg_eq).then(pl.lit(MatchBasis.hex_and_reg.value))
        .when(hex_eq & pl.col("_reg_norm").is_null()).then(pl.lit(MatchBasis.hex_only.value))
        .when(hex_eq).then(pl.lit(MatchBasis.hex_reregistered.value))
        .when(pl.col("wl_icao24").is_null()).then(pl.lit(MatchBasis.reg_only.value))
        .otherwise(pl.lit(MatchBasis.reg_hex_conflict.value))
        .alias("basis")
    )
    if pairs.is_empty():
        return []
    pairs = pairs.with_columns(
        pl.col("basis").replace_strict({b.value: c for b, c in BASIS_CONFIDENCE.items()}, return_dtype=pl.Float64)
        .alias("conf")
    ).sort(["conf", "wl_reg", "wl_icao24"], descending=[True, False, False], nulls_last=True)
    keys = pairs.group_by(["entity_id", "icao24"], maintain_order=True).agg(
        pl.col("basis").first(), pl.col("_wl").first(), pl.col("_row").unique().alias("rows")
    )

    out: list[Sighting] = []
    for k in keys.iter_rows(named=True):
        grp = (
            df.filter(pl.col("_row").is_in(k["rows"]))
            .sort(["t", "source"], nulls_last=True)
            .unique(subset=["icao24", "t"], keep="first", maintain_order=True)
        )
        grp = grp.with_columns(
            (pl.col("t").diff() > config.gap).fill_null(False).cum_sum().alias("_seg")
        )
        wl_row = wl_small.filter(pl.col("_wl") == k["_wl"]).drop("_wl").row(0, named=True)
        for seg in grp.partition_by("_seg", maintain_order=True):
            if seg.height < config.min_samples:
                continue
            rows = seg.drop(*_HELPER_COLS, "_seg")
            out.append(Sighting(
                entity_id=k["entity_id"],
                icao24=k["icao24"],
                basis=MatchBasis(k["basis"]),
                wl=wl_row,
                start=seg["t"].min().astimezone(UTC),
                end=seg["t"].max().astimezone(UTC),
                n=seg.height,
                n_airborne=int((seg["on_ground"] == False).sum()),  # noqa: E712
                rows=rows,
            ))
    out.sort(key=lambda s: (s.start, s.icao24, s.entity_id))
    return out


# --------------------------------------------------------------------------- guard

def suppress_continuations(
    sightings: Sequence[Sighting], store: EventStore, gap: timedelta = timedelta(hours=2)
) -> tuple[list[Sighting], int]:
    existing: dict[str, list[Event]] = {}
    for icao24 in {s.icao24 for s in sightings}:
        existing[icao24] = store.query(
            EventFilter(type=[EventType.watchlist_flight], icao24=[icao24]), limit=MAX_LIMIT
        ).items
    kept: list[Sighting] = []
    for s in sightings:
        if any(x.time.start - gap <= s.end and s.start <= x.time.end + gap for x in existing[s.icao24]):
            continue
        kept.append(s)
    return kept, len(sightings) - len(kept)


# --------------------------------------------------------------------------- build_event

def _score(s: Sighting, config: DetectorConfig) -> float:
    programs = list(s.wl.get("programs") or [])
    base = max((PROGRAM_WEIGHT.get(p, DEFAULT_PROGRAM_WEIGHT) for p in programs), default=DEFAULT_PROGRAM_WEIGHT)
    if s.n_airborne >= 1:
        base += config.airborne_bonus
    if s.end - s.start >= config.long_sighting:
        base += config.long_sighting_bonus
    return round(min(max(base, 0.0), 1.0), 3)


def _confidence(s: Sighting, config: DetectorConfig) -> float:
    c = BASIS_CONFIDENCE[s.basis]
    if s.n < config.few_samples_threshold:
        c -= config.few_samples_penalty
    if s.basis in _HEX_BASES:
        src = s.wl.get("icao24_source")
        if src == "opensanctions":
            c -= config.opensanctions_hex_penalty
        elif src == "tar1090-db-alias":
            c -= config.alias_hex_penalty
    return round(min(max(c, config.confidence_floor), config.confidence_cap), 3)


def _duration_text(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "< 1 min"
    if minutes < 60:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h" if m == 0 else f"{h} h {m} min"


def _most_common(values: list[Any]) -> Any:
    vals = [v for v in values if v]
    return Counter(vals).most_common(1)[0][0] if vals else None


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def build_event(
    sighting: Sighting,
    *,
    run_id: str,
    detected_at: datetime | None = None,
    evidence: EvidenceWriter | None = None,
    watchlist_meta: Mapping[str, Any] | None = None,
    config: DetectorConfig = DetectorConfig(),
    synthetic: bool | None = None,
) -> Event:
    detected_at = detected_at or utcnow()
    wl, rows = sighting.wl, sighting.rows.sort("t")
    if synthetic is None:
        synthetic = bool(wl.get("synthetic")) or run_id.startswith(SYNTHETIC_RUN_PREFIX)

    state_regs = rows["registration"].to_list() if "registration" in rows.columns else []
    callsigns = [c for c in (rows["callsign"].to_list() if "callsign" in rows.columns else []) if c]
    type_codes = rows["type_code"].to_list() if "type_code" in rows.columns else []
    sources = rows["source"].to_list() if "source" in rows.columns else []
    subject = Subject(
        kind=SubjectKind.aircraft,
        icao24=sighting.icao24,
        registration=_most_common(state_regs) or wl.get("registration_raw"),
        callsign=callsigns[-1] if callsigns else None,
        type_code=_most_common(type_codes) or wl.get("type_code"),
        operator=wl.get("operator"),
    )
    first = rows.row(0, named=True)
    lon, lat = first["lon"], first["lat"]
    label = subject.registration or sighting.icao24
    typ = subject.type_code or wl.get("model") or "aircraft"
    count = f"{sighting.n} position{'s' if sighting.n != 1 else ''}"
    where = f"first near {lat:.2f}N {lon:.2f}E"
    duration = _duration_text(sighting.end - sighting.start)
    basis_text = _BASIS_TEXT[sighting.basis]

    if synthetic:
        text = (
            f"{SYNTHETIC_SUMMARY_PREFIX}{label} ({typ}; synthetic demo operator) fictitious aircraft, "
            f"not a real sighting: {count} over {duration}, {where}; matched by {basis_text}"
        )
    else:
        programs = "/".join(wl.get("programs") or [])
        where_seen = "seen on the ground in Europe" if sighting.n_airborne == 0 else "seen in European airspace"
        text = (
            f"{label} ({typ}; {programs}) on the sanctions watchlist {where_seen}: "
            f"{count} over {duration}, {where}; matched by {basis_text}"
        )
        if sighting.basis == MatchBasis.hex_reregistered:
            text += f"; re-registered: listed as {wl.get('registration_raw')}, now {subject.registration}"
        if wl.get("icao24_source") == "tar1090-db-alias":
            text += "; hex inferred via RA/RF alias"
        reg_norm = normalize_registration(subject.registration) or ""
        if wl.get("ru_registration") or reg_norm.startswith(("RA", "RF")):
            text += "; Russian-registered"
        if wl.get("icao24_source") == "opensanctions":
            text += "; hex taken from the sanctions record, not verified"
    if len(text) > 500:
        text = text[:499] + "…"

    main_source = SYNTHETIC_SOURCE if synthetic else (_most_common(sources) or "unknown")
    meta = watchlist_meta or {}
    items: list[Evidence] = []
    if evidence is not None:
        try:
            items.append(evidence.put_track_geojson(
                rows, source=main_source, captured_at=detected_at, evidence_id="ev1"))
        except EmptyTrackError:
            log.warning("no usable track points for %s; track evidence omitted", sighting.icao24)
        payload: dict[str, Any] = {
            "basis": sighting.basis.value,
            "entity_id": sighting.entity_id,
            "icao24": sighting.icao24,
            "icao24_source": wl.get("icao24_source"),
            "match": {
                "samples": sighting.n,
                "samples_airborne": sighting.n_airborne,
                "state_registration": _most_common(state_regs),
                "first_seen": _iso(sighting.start),
                "last_seen": _iso(sighting.end),
            },
            "name": wl.get("name"),
            "programs": list(wl.get("programs") or []),
            "registration_norm": wl.get("registration_norm"),
            "registration_raw": wl.get("registration_raw"),
            "source_url": wl.get("source_url"),
        }
        if synthetic:
            payload["synthetic"] = True
        elif watchlist_meta is not None:
            payload["versions"] = {
                "opensanctions": meta.get("opensanctions_version"),
                "aircraft_db_sha256": meta.get("aircraft_db_sha256"),
            }
            payload["licenses"] = {
                "opensanctions": meta.get("opensanctions_license"),
                "aircraft_db": meta.get("aircraft_db_license"),
            }
        items.append(evidence.put_json(
            payload, kind=EvidenceKind.watchlist_hit,
            source=SYNTHETIC_SOURCE if synthetic else "opensanctions",
            captured_at=detected_at, evidence_id="ev2"))
        items = number_evidence(items)

    prov: dict[str, Source] = {}
    if synthetic:
        prov[SYNTHETIC_SOURCE] = Source(
            name=SYNTHETIC_SOURCE, license=SOURCE_LICENSES[SYNTHETIC_SOURCE], retrieved_at=detected_at)
    else:
        for name in sorted({s for s in sources if s} or {"unknown"}):
            prov[name] = Source(name=name, license=SOURCE_LICENSES.get(name, "unstated"), retrieved_at=detected_at)
        os_at = _parse_dt(meta.get("opensanctions_retrieved_at")) or wl.get("retrieved_at") or detected_at
        prov["opensanctions"] = Source(name="opensanctions", license=OPENSANCTIONS_LICENSE, retrieved_at=os_at)
        if wl.get("icao24_source") in ("tar1090-db", "tar1090-db-alias"):
            prov["tar1090-db"] = Source(
                name="tar1090-db", license=AIRCRAFT_DB_LICENSE,
                retrieved_at=_parse_dt(meta.get("built_at")) or detected_at)

    return Event(
        id=new_event_id(detected_at),
        type=EventType.watchlist_flight,
        time=TimeInfo(start=sighting.start, end=sighting.end, detected_at=detected_at),
        location=Location.from_point(lon, lat),
        subject=subject,
        score=_score(sighting, config),
        confidence=_confidence(sighting, config),
        baseline=None,
        summary=text,
        evidence=items,
        provenance=Provenance(
            detector=f"{DETECTOR_NAME}@{DETECTOR_VERSION}", run_id=run_id, sources=list(prov.values())),
        related=[],
    )


def detect_watchlist_flights(
    states: pl.LazyFrame | pl.DataFrame,
    watchlist: pl.DataFrame,
    *,
    run_id: str,
    detected_at: datetime | None = None,
    config: DetectorConfig = DetectorConfig(),
    evidence: EvidenceWriter | None = None,
    watchlist_meta: Mapping[str, Any] | None = None,
) -> list[Event]:
    """find_sightings + build_event for every sighting. No guard, no store."""
    detected_at = detected_at or utcnow()
    return [
        build_event(s, run_id=run_id, detected_at=detected_at, evidence=evidence,
                    watchlist_meta=watchlist_meta, config=config)
        for s in find_sightings(states, watchlist, config)
    ]


@dataclass
class RunReport:
    candidates: int
    suppressed_by_guard: int
    inserted: int
    events: list[Event]


def run_detection(
    states: pl.LazyFrame | pl.DataFrame,
    watchlist: pl.DataFrame,
    store: EventStore,
    *,
    run_id: str,
    evidence: EvidenceWriter | None = None,
    detected_at: datetime | None = None,
    config: DetectorConfig = DetectorConfig(),
    watchlist_meta: Mapping[str, Any] | None = None,
    max_related: int = 5,
    bypass_guard: bool = False,
) -> RunReport:
    """find -> guard -> build (evidence only for kept sightings) -> related -> append. Single process only.

    `related` comes from the store only; two sightings of one icao24 in the same batch do not reference each other.
    """
    detected_at = detected_at or utcnow()
    sightings = find_sightings(states, watchlist, config)
    kept, dropped = (sightings, 0) if bypass_guard else suppress_continuations(sightings, store, config.gap)
    events: list[Event] = []
    for s in kept:
        ev = build_event(s, run_id=run_id, detected_at=detected_at, evidence=evidence,
                         watchlist_meta=watchlist_meta, config=config)
        prior = store.query(
            EventFilter(type=[EventType.watchlist_flight], icao24=[s.icao24]), limit=max_related
        ).items
        events.append(ev.model_copy(update={"related": [x.id for x in prior]}))
    inserted = store.append(events)
    return RunReport(len(sightings), dropped, inserted, events)


# --------------------------------------------------------------------------- synthetic replay

def synthetic_replay_states(now: datetime, *, n: int = 20) -> pl.DataFrame:
    """In-memory fictitious track (never written to data/states): n samples 15 s apart, the last at `now`."""
    now = now.astimezone(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)  # state rows are ms precision
    steps = max(n - 1, 1)
    df = pl.DataFrame({
        "icao24": [SYNTHETIC_ICAO24] * n,
        "t": [now - timedelta(seconds=15 * (n - 1 - i)) for i in range(n)],
        "lat": [54.40 + 0.40 * i / steps for i in range(n)],
        "lon": [25.00 + 0.50 * i / steps for i in range(n)],
        "alt_baro_ft": [31000] * n,
        "gs_kt": [430.0] * n,
        "registration": [SYNTHETIC_REGISTRATION] * n,
        "type_code": [SYNTHETIC_TYPE_CODE] * n,
        "on_ground": [False] * n,
        "source": [SYNTHETIC_SOURCE] * n,
    })
    return conform(df)


def synthetic_watchlist(now: datetime) -> pl.DataFrame:
    """One-row in-memory watchlist for the replay. Never written to data/watchlist.parquet."""
    row = {
        "entity_id": "synthetic-demo-1",
        "registration_norm": "XXSYN01",
        "registration_raw": SYNTHETIC_REGISTRATION,
        "icao24": SYNTHETIC_ICAO24,
        "icao24_source": "synthetic",
        "name": "Synthetic demo aircraft",
        "operator": SYNTHETIC_OPERATOR,
        "model": None,
        "type_code": SYNTHETIC_TYPE_CODE,
        "programs": ["SYNTHETIC"],
        "countries": [],
        "ru_registration": False,
        "source_url": None,
        "retrieved_at": now,
        "synthetic": True,
    }
    return pl.DataFrame([row], schema=WATCHLIST_SCHEMA)


# --------------------------------------------------------------------------- CLI

def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _print_report(report: RunReport) -> None:
    print(f"candidates={report.candidates} suppressed={report.suppressed_by_guard} inserted={report.inserted}")
    for e in report.events:
        print(f"event id={e.id} score={e.score} confidence={e.confidence}\n  summary: {e.summary}")


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m seclayer.detectors.watchlist_flight")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scan", help="scan recorded state vectors")
    grp = sc.add_mutually_exclusive_group(required=True)
    grp.add_argument("--start", help="ISO start (with --end)")
    grp.add_argument("--states-glob", help="Parquet glob of state vectors")
    sc.add_argument("--end", help="ISO end (with --start)")
    sc.add_argument("--data-dir", type=Path, default=None)
    sc.add_argument("--run-id", default=None)
    sc.add_argument("--no-evidence", action="store_true")
    sc.add_argument("--dry-run", action="store_true")
    rp = sub.add_parser("replay", help="inject a labelled synthetic event for demo rehearsal")
    rp.add_argument("--data-dir", type=Path, default=None)
    rp.add_argument("--allow-repeat", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(levelname)s %(message)s")
    data_dir = (args.data_dir or get_settings().data_dir).expanduser().resolve()

    from seclayer.evidence import EvidenceStore

    if args.cmd == "replay":
        now = utcnow()
        store, ev_store = EventStore(data_dir / "events"), EvidenceStore(data_dir / "evidence")
        report = run_detection(
            synthetic_replay_states(now), synthetic_watchlist(now), store,
            run_id=f"{SYNTHETIC_RUN_PREFIX}{now:%Y%m%dT%H%M%S}", evidence=ev_store,
            detected_at=now, bypass_guard=args.allow_repeat)
        _print_report(report)
        return 0

    # scan
    if args.start and not args.end:
        ap.error("--start needs --end")
    try:
        wl = load_watchlist(data_dir)
    except FileNotFoundError as e:
        print(f"watchlist: {e}", file=sys.stderr)
        return 3
    meta = load_watchlist_meta(data_dir)
    try:
        if args.states_glob:
            states: pl.LazyFrame | pl.DataFrame = conform(pl.scan_parquet(args.states_glob).collect())
        else:
            from seclayer.ingest.writer import scan_states

            states = scan_states(data_dir, _parse_iso(args.start), _parse_iso(args.end))
    except ValueError as e:
        ap.error(str(e))
    now = utcnow()
    run_id = args.run_id or f"backtest-{now:%Y%m%dT%H%M%S}"
    if args.dry_run:
        for e in detect_watchlist_flights(states, wl, run_id=run_id, detected_at=now, watchlist_meta=meta):
            print(e.model_dump_json())
        return 0
    store = EventStore(data_dir / "events")
    ev_store = None if args.no_evidence else EvidenceStore(data_dir / "evidence")
    report = run_detection(states, wl, store, run_id=run_id, evidence=ev_store, detected_at=now,
                           watchlist_meta=meta)
    _print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
