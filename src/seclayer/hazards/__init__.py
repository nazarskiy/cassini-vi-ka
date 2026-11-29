"""Hazard zones (fires, floods) from EFFIS, GDACS and CEMS Rapid Mapping, and the read-only store (T35)."""

from seclayer.hazards.model import (
    Hazard,
    HazardHit,
    HazardQuery,
    HazardRecord,
    Kind,
    Status,
)
from seclayer.hazards.store import HazardStore

__all__ = ["Hazard", "HazardHit", "HazardQuery", "HazardRecord", "HazardStore", "Kind", "Status"]
