"""Test helpers shared by every task."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from .models import (
    Baseline,
    Event,
    Evidence,
    EvidenceKind,
    EventType,
    Location,
    Provenance,
    Source,
    Subject,
    SubjectKind,
    new_event_id,
)

_SHA256 = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def make_event(
    *,
    id: str | None = None,
    type: EventType = EventType.airport_disruption,
    start: datetime | None = None,
    end: datetime | None = None,
    detected_at: datetime | None = None,
    lon: float = 12.656,
    lat: float = 55.6179,  # EKCH (OurAirports)
    airfield: str | None = "EKCH",
    icao24: str | None = None,
    kind: SubjectKind | None = None,
    score: float = 0.87,
    confidence: float = 0.6,
    **overrides: Any,
) -> Event:
    if start is None:
        start = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    if end is None:
        end = start
    if detected_at is None:
        detected_at = start + timedelta(minutes=5)
    if id is None:
        id = new_event_id(detected_at)
    if kind is None:
        kind = SubjectKind.airfield if (airfield and not icao24) else SubjectKind.aircraft
    type = EventType(type)
    baseline = (
        Baseline(metric="holds_per_hour", observed=14.0, expected=1.2, ratio=11.67, window_days=90)
        if type == EventType.airport_disruption
        else None
    )
    fields: dict[str, Any] = {
        "id": id,
        "type": type,
        "time": {"start": start, "end": end, "detected_at": detected_at},
        "location": Location.from_point(lon, lat),
        "subject": Subject(kind=kind, icao24=icao24, airfield=airfield),
        "score": score,
        "confidence": confidence,
        "baseline": baseline,
        "summary": "14 aircraft holding at EKCH, 11.7x the 90-day norm",
        "evidence": [
            Evidence(
                id="ev1",
                kind=EvidenceKind.track,
                uri=f"evidence/{id}/ev1.geojson",
                sha256=_SHA256,
                source="adsb.lol",
                captured_at=detected_at,
            )
        ],
        "provenance": Provenance(
            detector=f"{type.value}@0.1",
            run_id="test-run",
            sources=[Source(name="adsb.lol", license="ODbL", retrieved_at=detected_at)],
        ),
    }
    fields.update(overrides)
    return Event(**fields)


def make_vessel_event(
    *,
    id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    detected_at: datetime | None = None,
    lon: float = 27.183,
    lat: float = 60.564,  # Hamina
    mmsi: str | None = "273272850",
    imo: str | None = "9302139",
    name: str | None = "GEFEST",
    flag: str | None = "RU",
    port: str | None = "FIHMN",
    score: float = 0.75,
    confidence: float = 0.9,
    **overrides: Any,
) -> Event:
    if start is None:
        start = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    if end is None:
        end = start
    if detected_at is None:
        detected_at = start + timedelta(minutes=5)
    if id is None:
        id = new_event_id(detected_at)
    kind = overrides.pop("kind", SubjectKind.vessel)
    fields: dict[str, Any] = {
        "id": id,
        "type": EventType.watchlist_vessel,
        "domain": "maritime",
        "time": {"start": start, "end": end, "detected_at": detected_at},
        "location": Location.from_point(lon, lat),
        "subject": Subject(kind=kind, mmsi=mmsi, imo=imo, name=name, flag=flag, port=port),
        "score": score,
        "confidence": confidence,
        "baseline": None,
        "summary": f"Listed vessel {name} (MMSI {mmsi}) in port {port}",
        "evidence": [
            Evidence(
                id="ev1",
                kind=EvidenceKind.track,
                uri=f"evidence/{id}/ev1.geojson",
                sha256=_SHA256,
                source="Digitraffic Marine",
                captured_at=detected_at,
            )
        ],
        "provenance": Provenance(
            detector="watchlist_vessel@0.1",
            run_id="test-run",
            sources=[Source(name="Digitraffic Marine", license="CC BY 4.0", retrieved_at=detected_at)],
        ),
    }
    fields.update(overrides)
    return Event(**fields)
