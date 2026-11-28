"""Port status: who is inside each monitored port zone right now (pure function, no I/O)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from seclayer.detectors.watchlist_vessel import (
    PortLike,
    VesselDetectorConfig,
    _clean_positions,
    _normalise_states,
    haversine_nm_expr,
    primary_match,
    static_lookup,
)
from seclayer.watchlist.vessels import build_vessel_index, match_vessel

NOW_WINDOW = timedelta(minutes=15)
UNDERWAY_STATUSES = frozenset({0, 2, 3, 4, 7, 8})
ANCHOR_STATUSES = frozenset({1})
MOORED_STATUSES = frozenset({5})


@dataclass(frozen=True)
class PortStatus:
    locode: str
    name: str
    vessels_now: int
    underway: int
    at_anchor: int
    moored: int
    watchlisted_now: list[dict[str, str | None]]
    last_position_at: datetime | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "locode": self.locode,
            "name": self.name,
            "vessels_now": self.vessels_now,
            "underway": self.underway,
            "at_anchor": self.at_anchor,
            "moored": self.moored,
            "watchlisted_now": [dict(w) for w in self.watchlisted_now],
            "last_position_at": (
                None if self.last_position_at is None
                else self.last_position_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
            ),
        }


def port_status(
    states_recent: pl.DataFrame | pl.LazyFrame,
    static: pl.DataFrame,
    watchlist: pl.DataFrame,
    ports: Sequence[PortLike],
    now: datetime,
    *,
    window: timedelta = NOW_WINDOW,
) -> list[PortStatus]:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not ports:
        return []
    df = _clean_positions(_normalise_states(states_recent)).filter(pl.col("t") <= now).collect()
    info = static_lookup(static)
    index = build_vessel_index(watchlist) if watchlist is not None and not watchlist.is_empty() else None
    config = VesselDetectorConfig()
    out: list[PortStatus] = []
    for port in ports:
        z = df.with_columns(haversine_nm_expr(port.lat, port.lon).alias("dist_nm")).filter(
            pl.col("dist_nm") <= port.radius_nm)
        last_at = z["t"].max() if not z.is_empty() else None
        cur = z.filter(pl.col("t") > now - window).sort("t").group_by("mmsi", maintain_order=True).last()
        statuses = cur["nav_status"].to_list()
        watched: list[dict[str, str | None]] = []
        if index is not None:
            for mmsi in cur["mmsi"].to_list():
                st = info.get(mmsi, {})
                matches = match_vessel(index, mmsi, st.get("imo"))
                if matches:
                    p = primary_match(matches, config)
                    watched.append({"mmsi": mmsi, "name": st.get("name") or p.name, "risk": p.risk_class})
        watched.sort(key=lambda w: w["mmsi"] or "")
        out.append(PortStatus(
            locode=port.locode, name=port.name, vessels_now=cur.height,
            underway=sum(1 for s in statuses if s in UNDERWAY_STATUSES),
            at_anchor=sum(1 for s in statuses if s in ANCHOR_STATUSES),
            moored=sum(1 for s in statuses if s in MOORED_STATUSES),
            watchlisted_now=watched,
            last_position_at=last_at.astimezone(UTC) if last_at is not None else None,
        ))
    return out
