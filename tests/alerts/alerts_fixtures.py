"""Alert-specific event factories, named to avoid other suite conftests."""

from typing import Any

from ulid import ULID


def make_event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "id": f"evt_{ULID()}",
        "type": "airport_disruption",
        "time": {
            "start": "2026-11-28T14:20:00Z",
            "end": "2026-11-28T14:24:00Z",
            "detected_at": "2026-11-28T14:24:05Z",
        },
        "location": {"h3": "871f05818ffffff", "point": [12.65, 55.62]},
        "subject": {
            "kind": "airfield",
            "airfield": "EKCH",
            "registration": None,
            "icao24": None,
            "operator": "Copenhagen Airport",
        },
        "score": 0.87,
        "confidence": 0.6,
        "baseline": {
            "metric": "holds_per_hour",
            "observed": 14,
            "expected": 1.2,
            "ratio": 11.7,
            "window_days": 90,
        },
        "summary": "14 aircraft holding at EKCH",
        "evidence": [],
        "provenance": {"detector": "test"},
    }
    event.update(overrides)
    return event


def make_vessel_event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "id": f"evt_{ULID()}",
        "type": "watchlist_vessel",
        "domain": "maritime",
        "time": {
            "start": "2026-11-28T14:20:00Z",
            "end": "2026-11-28T14:24:00Z",
            "detected_at": "2026-11-28T14:24:05Z",
        },
        "location": {"h3": "871126b2affffff", "point": [24.95, 60.16]},
        "subject": {
            "kind": "vessel",
            "mmsi": "273123456",
            "imo": "9074729",
            "name": "EXAMPLE TANKER",
            "flag": "RU",
            "port": "FIHEL",
        },
        "score": 0.9,
        "confidence": 0.8,
        "baseline": None,
        "summary": "Sanctioned tanker EXAMPLE TANKER (IMO 9074729) entered Helsinki port zone",
        "evidence": [
            {"id": "ev1", "kind": "track", "sha256": "a" * 64, "source": "digitraffic"},
            {"id": "ev2", "kind": "watchlist_hit", "sha256": "b" * 64, "source": "opensanctions"},
        ],
        "provenance": {"detector": "test"},
    }
    event.update(overrides)
    return event
