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
