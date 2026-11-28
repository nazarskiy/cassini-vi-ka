"""Helpers for tests of T28/T29/T30: fixture facilities and a Parquet writer (same one `build` uses)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import h3

from seclayer.facilities.model import Facility
from seclayer.facilities.store import write_parquet

_HOSPITAL_ONLY = ("specialities", "speciality_source", "emergency", "beds", "helipad")
_RETRIEVED_AT = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
_DEFAULT_NAME = {"hospital": "Test Hospital", "police": "Test Police Station", "fire_station": "Test Fire Station"}
_DEFAULT_SUBTYPE = {"hospital": "general", "police": "state", "fire_station": "professional"}


def write_facilities_parquet(path: Path, facilities: list[Facility]) -> None:
    """Atomically write `facilities` (region_ids = ["test"]) in the store's flattened schema."""
    write_parquet(path, facilities, region_ids=None)


def make_facility(**overrides: Any) -> Facility:
    """A valid Facility (default: general hospital in Praha). Hospital-only fields are None for other kinds."""
    kind = overrides.get("kind", "hospital")
    point = tuple(overrides.get("point", (14.42, 50.08)))
    fid = overrides.get("id", "osm-way-1")
    num = fid.rsplit("-", 2)
    osm_id = f"{num[-2]}/{num[-1]}" if fid.startswith("osm-") and len(num) >= 3 else fid
    data: dict[str, Any] = {
        "id": fid,
        "kind": kind,
        "name": _DEFAULT_NAME[kind],
        "name_en": None,
        "point": point,
        "h3": h3.latlng_to_cell(point[1], point[0], 7),
        "country": "CZ",
        "address": {"city": "Praha"},
        "subtype": _DEFAULT_SUBTYPE[kind],
        "description": f"{_DEFAULT_NAME[kind]} in Praha.",
        "source": {"osm_id": osm_id, "retrieved_at": _RETRIEVED_AT},
    }
    if kind == "hospital":
        data.update(
            specialities=["emergency", "trauma"],
            speciality_source="osm",
            emergency=True,
            beds=500,
            helipad=False,
        )
    data.update(overrides)
    data["point"] = point
    if "h3" not in overrides:
        data["h3"] = h3.latlng_to_cell(point[1], point[0], 7)
    if kind != "hospital":
        for k in _HOSPITAL_ONLY:
            data[k] = None
    return Facility.model_validate(data)
