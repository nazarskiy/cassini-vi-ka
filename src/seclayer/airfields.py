"""Monitored airfields: one source of truth (OurAirports, public domain)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Airfield:
    icao: str  # 4-char ICAO, uppercase (== the dict key)
    name: str  # OurAirports `name`, verbatim
    lat: float  # degrees, rounded to 4 decimals
    lon: float
    elev_ft: int  # field elevation, feet
    h3: str  # H3 res-7 cell of (lat, lon), lowercase


MONITORED: dict[str, Airfield] = {
    a.icao: a
    for a in (
        Airfield("EKCH", "Copenhagen Kastrup Airport", 55.6179, 12.656, 17, "871f05818ffffff"),
        Airfield("ENGM", "Oslo-Gardermoen International Airport", 60.1939, 11.1004, 681, "87099924bffffff"),
        Airfield("EDDM", "Munich Airport", 48.3538, 11.7861, 1487, "871f8d0f1ffffff"),
        Airfield("EBBR", "Brussels Airport", 50.9014, 4.4844, 175, "871fa4454ffffff"),
        Airfield("EBLG", "Liège Airport", 50.6386, 5.4439, 659, "871fa089cffffff"),
        Airfield("EYVI", "Vilnius International Airport", 54.6341, 25.2858, 648, "871f40226ffffff"),
        Airfield("LKPR", "Václav Havel Airport Prague", 50.1009, 14.2599, 1247, "871e3558affffff"),
    )
}
