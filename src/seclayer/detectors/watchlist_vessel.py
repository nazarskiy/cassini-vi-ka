"""watchlist_vessel detector: sanctioned / shadow-fleet vessels inside a monitored port zone (CLAUDE.md 4.5).

Pure functions over AIS vessel-state frames (T21), the vessel watchlist (T22) and port sites (T19).
One event per (vessel, port) visit. Store guard trade-off: the stored event's `time.end` is never
extended and a live run only sees a short lookback window, so a visit is folded into a stored event of the
same (mmsi, port) when it starts less than `reach = max(visit_gap, continuation_horizon)` (24 h by default)
after that event's end. A genuine revisit within 24 h of the last stored event is therefore not announced
again, and a continuous stay re-alerts at most about once per 24 h. Single process only.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, Protocol

import polars as pl

from seclayer.evidence import MAX_POINTS_PER_TRACK, canonical_json_bytes, iso_ms, number_evidence
from seclayer.filters import EventFilter
from seclayer.ingest.ais.normalize import POSITION_SCHEMA, STATIC_SCHEMA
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
from seclayer.store import MAX_LIMIT, EventStore
from seclayer.watchlist.build import OPENSANCTIONS_LICENSE
from seclayer.watchlist.vessels import (
    SYNTHETIC_IMO,
    SYNTHETIC_MMSI,
    VesselMatch,
    build_vessel_index,
    match_vessel,
    normalize_imo,
)

DETECTOR_NAME, DETECTOR_VERSION = "watchlist_vessel", "0.1"
SYNTHETIC_RUN_PREFIX, SYNTHETIC_SOURCE, SYNTHETIC_SUMMARY_PREFIX = "synthetic-", "synthetic-replay", "SYNTHETIC: "
EARTH_RADIUS_NM = 3440.065
SOURCE_LICENSES: dict[str, str] = {"digitraffic": "CC BY 4.0", "synthetic-replay": "synthetic",
    "aisstream": "AISStream.io terms of use (free API key)"}
OPENSANCTIONS_SOURCE = "opensanctions-maritime"
MAX_TRACK_POINTS_DEFAULT = MAX_POINTS_PER_TRACK
NM_PER_DEG = 60.04

_DT = pl.Datetime("us", "UTC")
_REQUIRED = ("mmsi", "t", "lat", "lon")


class PortLike(Protocol):
    locode: str
    name: str
    lat: float
    lon: float
    radius_nm: float


@dataclass(frozen=True)
class VesselDetectorConfig:
    visit_gap: timedelta = timedelta(hours=6)
    min_samples: int = 1
    continuation_horizon: timedelta = timedelta(hours=24)
    score_by_risk: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType({"sanction": 0.9, "shadow_fleet": 0.75}))
    confidence_by_kind: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType({"mmsi+imo": 0.9, "imo": 0.75, "mmsi": 0.6}))
    max_track_points: int = MAX_TRACK_POINTS_DEFAULT

    def __post_init__(self) -> None:
        if self.max_track_points < 2:
            raise ValueError("max_track_points must be >= 2")
        if self.min_samples < 1:
            raise ValueError("min_samples must be >= 1")
        if self.visit_gap <= timedelta(0) or self.continuation_horizon <= timedelta(0):
            raise ValueError("visit_gap and continuation_horizon must be positive")


@dataclass(frozen=True)
class Visit:
    mmsi: str
    port: PortLike
    start: datetime
    end: datetime
    n: int
    matches: tuple[VesselMatch, ...]
    static: Mapping[str, Any]
    entities: Mapping[str, Mapping[str, Any]]
    rows: pl.DataFrame = field(repr=False)


class EvidenceWriter(Protocol):
    def put_bytes(self, data: bytes, *, kind: EvidenceKind, ext: str, source: str, captured_at: datetime,
                  evidence_id: str = "ev1") -> Evidence: ...

    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime,
                 evidence_id: str = "ev1", ext: str = "json") -> Evidence: ...


@dataclass
class RunReport:
    candidates: int
    suppressed_by_guard: int
    inserted: int
    events: list[Event]


# --------------------------------------------------------------------------- shared helpers

def haversine_nm_expr(lat0: float, lon0: float) -> pl.Expr:
    """Great-circle distance in nautical miles from (lat0, lon0) to the `lat` / `lon` columns."""
    r = math.pi / 180.0
    dlat = (pl.col("lat") - lat0) * r
    dlon = (pl.col("lon") - lon0) * r
    a = (dlat / 2).sin() ** 2 + math.cos(lat0 * r) * (pl.col("lat") * r).cos() * (dlon / 2).sin() ** 2
    return 2 * EARTH_RADIUS_NM * a.clip(0.0, 1.0).sqrt().arcsin()


def static_lookup(static: pl.DataFrame | None) -> dict[str, dict[str, Any]]:
    """mmsi -> latest static row (by updated_at) as dict; imo normalised (invalid -> None)."""
    if static is None or static.is_empty() or "mmsi" not in static.columns:
        return {}
    df = static
    for col, dtype in STATIC_SCHEMA.items():
        if col not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=dtype).alias(col))
    df = df.filter(pl.col("mmsi").is_not_null()).sort("updated_at", nulls_last=False, maintain_order=True)
    out: dict[str, dict[str, Any]] = {}
    for row in df.iter_rows(named=True):  # ascending: later rows overwrite earlier ones
        row = dict(row)
        row["imo"] = normalize_imo(row.get("imo"))
        out[row["mmsi"]] = row
    return out


def primary_match(matches: Sequence[VesselMatch], config: VesselDetectorConfig | None = None) -> VesselMatch:
    config = config or VesselDetectorConfig()
    return min(matches, key=lambda m: (
        -config.score_by_risk.get(m.risk_class, 0.75),
        -config.confidence_by_kind.get(m.match_kind, 0.6),
        m.entity_id,
    ))


_NAV_TEXT = {
    0: "underway", 1: "at anchor", 2: "not under command", 3: "restricted manoeuvrability",
    4: "constrained by draught", 5: "moored", 6: "aground", 7: "fishing", 8: "sailing",
}


def nav_text(nav_status: int | None) -> str | None:
    return _NAV_TEXT.get(nav_status) if nav_status is not None else None


def _normalise_states(states: pl.LazyFrame | pl.DataFrame | None) -> pl.LazyFrame:
    """Validate required columns/tz and fill missing optional columns. A column-less frame counts as empty."""
    if states is None or (isinstance(states, pl.DataFrame) and states.width == 0):
        return pl.DataFrame(schema=POSITION_SCHEMA).lazy()
    lf = states.lazy() if isinstance(states, pl.DataFrame) else states
    schema = lf.collect_schema()
    for col in _REQUIRED:
        if col not in schema.names():
            raise ValueError(f"states missing required column: {col}")
    t_dtype = schema["t"]
    if not isinstance(t_dtype, pl.Datetime) or t_dtype.time_zone is None:
        raise ValueError("states column t must be a timezone-aware Datetime")
    fills: dict[str, pl.Expr] = {
        "sog": pl.lit(None, dtype=pl.Float64),
        "cog": pl.lit(None, dtype=pl.Float64),
        "heading": pl.lit(None, dtype=pl.Float64),
        "nav_status": pl.lit(None, dtype=pl.Int8),
        "source": pl.lit("unknown"),
        "retrieved_at": pl.lit(None, dtype=_DT),
    }
    return lf.with_columns([e.alias(c) for c, e in fills.items() if c not in schema.names()])


def _clean_positions(lf: pl.LazyFrame) -> pl.LazyFrame:
    return lf.filter(
        pl.col("lat").is_not_null() & pl.col("lon").is_not_null()
        & pl.col("lat").is_finite() & pl.col("lon").is_finite()
    )


def _most_common(values: Sequence[Any]) -> Any:
    vals = [v for v in values if v]
    return Counter(vals).most_common(1)[0][0] if vals else None


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- find_visits

def find_visits(
    states: pl.LazyFrame | pl.DataFrame,
    static: pl.DataFrame,
    watchlist: pl.DataFrame,
    ports: Sequence[PortLike],
    config: VesselDetectorConfig = VesselDetectorConfig(),
) -> list[Visit]:
    lf = _normalise_states(states)
    if watchlist is None or watchlist.is_empty() or not ports:
        return []
    info = static_lookup(static)
    index = build_vessel_index(watchlist)
    candidates = set(index.by_mmsi) | {m for m, s in info.items() if s.get("imo") in index.by_imo}
    if not candidates:
        return []
    df = (
        _clean_positions(lf.filter(pl.col("mmsi").is_in(sorted(candidates))))
        .sort(["mmsi", "t", "source"], nulls_last=True)
        .unique(subset=["mmsi", "t"], keep="first", maintain_order=True)
        .collect()
    )
    if df.is_empty():
        return []
    entity_info: dict[str, dict[str, Any]] = {}
    for row in index.rows:
        entity_info.setdefault(
            row["entity_id"], {"datasets": list(row["datasets"] or []), "source_url": row["source_url"]})

    out: list[Visit] = []
    for g in df.partition_by("mmsi", maintain_order=True):
        mmsi = g["mmsi"][0]
        st = info.get(mmsi, {})
        matches = match_vessel(index, mmsi, st.get("imo"))
        if not matches:
            continue
        for port in ports:
            z = g.with_columns(haversine_nm_expr(port.lat, port.lon).alias("dist_nm")).filter(
                pl.col("dist_nm") <= port.radius_nm).sort("t")
            if z.is_empty():
                continue
            z = z.with_columns(
                (pl.col("t").diff() >= config.visit_gap).fill_null(False).cum_sum().alias("_seg"))
            for seg in z.partition_by("_seg", maintain_order=True):
                if seg.height < config.min_samples:
                    continue
                out.append(Visit(
                    mmsi=mmsi, port=port,
                    start=seg["t"].min().astimezone(UTC), end=seg["t"].max().astimezone(UTC),
                    n=seg.height, matches=tuple(matches), static=st,
                    entities={m.entity_id: entity_info[m.entity_id] for m in matches},
                    rows=seg.drop("_seg"),
                ))
    out.sort(key=lambda v: (v.start, v.mmsi, v.port.locode))
    return out


# --------------------------------------------------------------------------- guard

def suppress_continuations(
    visits: Sequence[Visit], store: EventStore, config: VesselDetectorConfig = VesselDetectorConfig()
) -> tuple[list[Visit], int]:
    if not visits:
        return [], 0
    reach = max(config.visit_gap, config.continuation_horizon)
    flt = EventFilter(
        type=[EventType.watchlist_vessel],
        mmsi=sorted({v.mmsi for v in visits}),
        port=sorted({v.port.locode for v in visits}),
        since=min(v.start for v in visits) - reach,
    )
    grouped: dict[tuple[str | None, str | None], list[Event]] = {}
    for x in store.query(flt, limit=MAX_LIMIT).items:
        grouped.setdefault((x.subject.mmsi, x.subject.port), []).append(x)
    kept = [
        v for v in visits
        if not any(
            v.start - x.time.end < reach and x.time.start - v.end < reach
            for x in grouped.get((v.mmsi, v.port.locode), ())
        )
    ]
    return kept, len(visits) - len(kept)


# --------------------------------------------------------------------------- build_event

def _indices(n: int, m: int) -> list[int]:
    if n <= m:
        return list(range(n))
    return sorted({round(i * (n - 1) / (m - 1)) for i in range(m)})


def _track_geojson(visit: Visit, rows: pl.DataFrame, config: VesselDetectorConfig) -> dict[str, Any]:
    n = rows.height
    idx = _indices(n, config.max_track_points)
    lons, lats = rows["lon"].to_list(), rows["lat"].to_list()
    dists = rows["dist_nm"].to_list()
    ts, sogs, navs = rows["t"].to_list(), rows["sog"].to_list(), rows["nav_status"].to_list()
    coords = [[round(lons[i], 5), round(lats[i], 5)] for i in idx]
    geometry: dict[str, Any] = (
        {"type": "Point", "coordinates": coords[0]} if len(coords) == 1
        else {"type": "LineString", "coordinates": coords}
    )
    st = visit.static
    return {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "geometry": geometry,
            "properties": {
                "mmsi": visit.mmsi,
                "imo": st.get("imo"),
                "name": st.get("name") or primary_match(visit.matches).name,
                "callsign": st.get("callsign"),
                "port": visit.port.locode,
                "points_in": n,
                "points_out": len(idx),
                "times": [iso_ms(ts[i]) for i in idx],
                "sog_kn": [None if sogs[i] is None else round(sogs[i], 1) for i in idx],
                "nav_status": [None if navs[i] is None else int(navs[i]) for i in idx],
                "dist_nm": [round(dists[i], 2) for i in idx],
            },
        }],
        "seclayer": {"version": 1, "downsampled": len(idx) < n, "tracks_in": 1, "tracks_out": 1},
    }


def _kind_word(ship_type: Any) -> str:
    if isinstance(ship_type, int):
        if 80 <= ship_type <= 89:
            return "tanker"
        if 70 <= ship_type <= 79:
            return "cargo ship"
    return "vessel"


def build_event(
    visit: Visit,
    *,
    run_id: str,
    detected_at: datetime | None = None,
    evidence: EvidenceWriter | None = None,
    watchlist_meta: Mapping[str, Any] | None = None,
    config: VesselDetectorConfig = VesselDetectorConfig(),
    synthetic: bool | None = None,
) -> Event:
    detected_at = detected_at or utcnow()
    rows = visit.rows.sort("t")
    last = rows.row(-1, named=True)
    if synthetic is None:
        synthetic = any(m.synthetic for m in visit.matches) or run_id.startswith(SYNTHETIC_RUN_PREFIX)
    primary = primary_match(visit.matches, config)
    st = visit.static
    port = visit.port
    name = st.get("name") or primary.name
    flag = primary.flag or next((m.flag for m in visit.matches if m.flag), None)  # orchestrator fix: flag from any match

    score = round(max(config.score_by_risk.get(m.risk_class, 0.75) for m in visit.matches), 3)
    confidence = round(max(config.confidence_by_kind.get(m.match_kind, 0.6) for m in visit.matches), 3)
    best_kind = max(visit.matches, key=lambda m: config.confidence_by_kind.get(m.match_kind, 0.6)).match_kind

    subject = Subject(
        kind=SubjectKind.vessel, mmsi=visit.mmsi, imo=st.get("imo"), name=name, flag=flag,
        callsign=st.get("callsign"), port=port.locode,
    )
    dist = last["dist_nm"]
    upper = (name or "").upper()
    if synthetic:
        text = (
            f"{SYNTHETIC_SUMMARY_PREFIX}{upper} (fictitious vessel, not a real sighting) inside {port.name} "
            f"port zone ({port.locode}), {dist:.1f} nm from port, matched by {best_kind}"
        )
    else:
        risk_word = "Sanctioned" if primary.risk_class == "sanction" else "Shadow-fleet"
        text = f"{risk_word} {_kind_word(st.get('ship_type'))} {upper}"
        if flag:
            text += f" ({flag})"
        text += f" inside {port.name} port zone ({port.locode}), {dist:.1f} nm from port"
        nav = nav_text(last["nav_status"])
        if nav:
            text += f", {nav}"
    if len(text) > 500:
        text = text[:499] + "…"

    meta = watchlist_meta or {}
    items: list[Evidence] = []
    if evidence is not None:
        track_source = SYNTHETIC_SOURCE if synthetic else (_most_common(rows["source"].to_list()) or "unknown")
        items.append(evidence.put_bytes(
            canonical_json_bytes(_track_geojson(visit, rows, config)),
            kind=EvidenceKind.track, ext="geojson", source=track_source,
            captured_at=detected_at, evidence_id="ev1"))
        matches_json = []
        for m in visit.matches:
            ent = visit.entities.get(m.entity_id, {})
            matches_json.append({
                "entity_id": m.entity_id, "name": m.name, "imo": m.imo, "mmsi": m.mmsi, "flag": m.flag,
                "risk_class": m.risk_class, "risk_tags": list(m.risk_tags), "match_kind": m.match_kind,
                "datasets": list(ent.get("datasets") or []), "source_url": ent.get("source_url"),
                "imo_conflict": bool(st.get("imo") and m.imo and st["imo"] != m.imo),
            })
        payload: dict[str, Any] = {
            "mmsi": visit.mmsi, "static_imo": st.get("imo"), "match_kind": best_kind, "samples": visit.n,
            "first_seen": _iso(visit.start), "last_seen": _iso(visit.end), "port": port.locode,
            "matches": matches_json,
        }
        if watchlist_meta is not None:
            payload["watchlist"] = {
                "dataset_version": meta.get("dataset_version"),
                "retrieved_at": meta.get("retrieved_at"),
                "license": meta.get("license"),
            }
        if synthetic:
            payload["synthetic"] = True
        items.append(evidence.put_json(
            payload, kind=EvidenceKind.watchlist_hit,
            source=SYNTHETIC_SOURCE if synthetic else OPENSANCTIONS_SOURCE,
            captured_at=detected_at, evidence_id="ev2"))
        items = number_evidence(items)

    prov: dict[str, Source] = {}
    if synthetic:
        prov[SYNTHETIC_SOURCE] = Source(
            name=SYNTHETIC_SOURCE, license=SOURCE_LICENSES[SYNTHETIC_SOURCE], retrieved_at=detected_at)
    else:
        retr = [r for r in rows["retrieved_at"].to_list() if r is not None]
        row_retrieved = max(retr) if retr else detected_at
        for src in sorted({s for s in rows["source"].to_list() if s}):
            prov[src] = Source(name=src, license=SOURCE_LICENSES.get(src, "unstated"), retrieved_at=row_retrieved)
        wl_at = _parse_dt(meta.get("retrieved_at")) or detected_at
        prov[OPENSANCTIONS_SOURCE] = Source(
            name=OPENSANCTIONS_SOURCE, license=OPENSANCTIONS_LICENSE, retrieved_at=wl_at)

    return Event(
        id=new_event_id(detected_at),
        type=EventType.watchlist_vessel,
        domain="maritime",
        time=TimeInfo(start=visit.start, end=visit.end, detected_at=detected_at),
        location=Location.from_point(last["lon"], last["lat"]),
        subject=subject,
        score=score,
        confidence=confidence,
        baseline=None,
        summary=text,
        evidence=items,
        provenance=Provenance(
            detector=f"{DETECTOR_NAME}@{DETECTOR_VERSION}", run_id=run_id, sources=list(prov.values())),
        related=[],
    )


def detect_watchlist_vessels(
    states: pl.LazyFrame | pl.DataFrame,
    static: pl.DataFrame,
    watchlist: pl.DataFrame,
    ports: Sequence[PortLike],
    *,
    run_id: str,
    detected_at: datetime | None = None,
    config: VesselDetectorConfig = VesselDetectorConfig(),
    evidence: EvidenceWriter | None = None,
    watchlist_meta: Mapping[str, Any] | None = None,
) -> list[Event]:
    """find_visits + build_event for every visit. No guard, no store."""
    detected_at = detected_at or utcnow()
    return [
        build_event(v, run_id=run_id, detected_at=detected_at, evidence=evidence,
                    watchlist_meta=watchlist_meta, config=config)
        for v in find_visits(states, static, watchlist, ports, config)
    ]


def run_detection(
    states: pl.LazyFrame | pl.DataFrame,
    static: pl.DataFrame,
    watchlist: pl.DataFrame,
    ports: Sequence[PortLike],
    store: EventStore,
    *,
    run_id: str,
    evidence: EvidenceWriter | None = None,
    detected_at: datetime | None = None,
    config: VesselDetectorConfig = VesselDetectorConfig(),
    watchlist_meta: Mapping[str, Any] | None = None,
    max_related: int = 5,
    bypass_guard: bool = False,
) -> RunReport:
    """find -> guard -> build (evidence only for kept visits) -> related (one query) -> append."""
    detected_at = detected_at or utcnow()
    visits = find_visits(states, static, watchlist, ports, config)
    kept, dropped = (visits, 0) if bypass_guard else suppress_continuations(visits, store, config)
    events = [
        build_event(v, run_id=run_id, detected_at=detected_at, evidence=evidence,
                    watchlist_meta=watchlist_meta, config=config)
        for v in kept
    ]
    if events:
        prior: dict[str | None, list[str]] = {}
        page = store.query(
            EventFilter(type=[EventType.watchlist_vessel], mmsi=sorted({v.mmsi for v in kept})), limit=MAX_LIMIT)
        for x in page.items:  # newest first
            prior.setdefault(x.subject.mmsi, []).append(x.id)
        events = [e.model_copy(update={"related": prior.get(e.subject.mmsi, [])[:max_related]}) for e in events]
    inserted = store.append(events)
    return RunReport(len(visits), dropped, inserted, events)


# --------------------------------------------------------------------------- synthetic replay

def synthetic_vessel_replay_states(now: datetime, port: PortLike, *, n: int = 12) -> pl.DataFrame:
    """In-memory fictitious approach (never written to disk): n positions 60 s apart, the last at `now`."""
    now = now.astimezone(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    steps = max(n - 1, 1)
    cos_lat = math.cos(math.radians(port.lat))
    dists = [port.radius_nm * (0.6 - 0.4 * i / steps) for i in range(n)]
    return pl.DataFrame(
        {
            "mmsi": [SYNTHETIC_MMSI] * n,
            "t": [now - timedelta(seconds=60 * (n - 1 - i)) for i in range(n)],
            "lat": [port.lat] * n,
            "lon": [port.lon + d / (NM_PER_DEG * cos_lat) for d in dists],
            "sog": [4.0 * (1 - i / steps) for i in range(n)],
            "cog": [270.0] * n,
            "heading": [270.0] * n,
            "nav_status": [0 if i < n - 2 else 1 for i in range(n)],
            "source": [SYNTHETIC_SOURCE] * n,
            "retrieved_at": [now] * n,
        },
        schema=POSITION_SCHEMA,
    )


def synthetic_vessel_static(now: datetime) -> pl.DataFrame:
    return pl.DataFrame(
        [{
            "mmsi": SYNTHETIC_MMSI, "imo": SYNTHETIC_IMO, "name": "SYNTHETIC SEC-DEMO", "callsign": "SYNTH",
            "ship_type": 80, "destination": None, "draught_m": None, "updated_at": now.astimezone(UTC),
        }],
        schema=STATIC_SCHEMA,
    )
