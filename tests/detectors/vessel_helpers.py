"""Shared builders for the vessel detector tests."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import polars as pl

from seclayer.ingest.ais.normalize import POSITION_SCHEMA, STATIC_SCHEMA
from seclayer.watchlist.vessels import VESSEL_WATCHLIST_SCHEMA

NM = 1 / 60.04  # degrees of latitude per nautical mile
D0 = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
IMO_A, IMO_B = "9074729", "9176187"


@dataclass(frozen=True)
class Port:
    locode: str
    name: str
    lat: float
    lon: float
    radius_nm: float


HAMINA = Port("FIHMN", "Hamina", 60.5636, 27.1789, 12.0)
HELSINKI = Port("FIHEL", "Helsinki", 60.1699, 24.9384, 12.0)


def make_states(rows):
    n = len(rows)
    return pl.DataFrame(
        {
            "mmsi": [r[0] for r in rows], "t": [r[1] for r in rows], "lat": [r[2] for r in rows],
            "lon": [r[3] for r in rows], "sog": [r[6] for r in rows], "cog": [None] * n, "heading": [None] * n,
            "nav_status": [r[4] for r in rows], "source": [r[5] for r in rows], "retrieved_at": [D0] * n,
        },
        schema=POSITION_SCHEMA,
    )


def pos(port: Port, nm: float, t: datetime, mmsi: str = "273272850", nav=0, source="digitraffic", sog=1.0):
    return (mmsi, t, port.lat + nm * NM, port.lon, nav, source, sog)


def make_static(*rows):
    """rows: (mmsi, imo, name, callsign, ship_type, updated_at)"""
    return pl.DataFrame(
        [{"mmsi": r[0], "imo": r[1], "name": r[2], "callsign": r[3], "ship_type": r[4], "destination": None,
          "draught_m": None, "updated_at": r[5]} for r in rows],
        schema=STATIC_SCHEMA,
    )


def make_watchlist(*rows):
    """rows: dicts with entity_id, name, imo, mmsi, flag, risk_class (+ optional risk_tags, datasets)."""
    full = []
    for r in rows:
        full.append({
            "entity_id": r["entity_id"], "name": r.get("name", "X"), "aliases": [], "imo": r.get("imo"),
            "mmsi": r.get("mmsi"), "flag": r.get("flag"), "countries": [],
            "risk_tags": r.get("risk_tags", ["mare.shadow"]), "risk_class": r.get("risk_class", "shadow_fleet"),
            "datasets": r.get("datasets", ["ds1"]), "source_url": r.get("source_url", "https://example.org/x"),
            "retrieved_at": D0, "synthetic": False,
        })
    return pl.DataFrame(full, schema=VESSEL_WATCHLIST_SCHEMA)


def minutes(m: int) -> timedelta:
    return timedelta(minutes=m)
