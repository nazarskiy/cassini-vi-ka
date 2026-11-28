"""Small offline FacilityStore for the T29 tests (8 facilities around EKCH, LKPR and FIHEL)."""

from pathlib import Path

from seclayer.facilities.store import FacilityStore
from seclayer.facilities.testing import make_facility, write_facilities_parquet

EKCH = (12.656, 55.6179)
LKPR = (14.26, 50.10)
FIHEL = (24.9591, 60.1699)  # approx; the seed port point is within a few km

HOSP_NEAR_NONEM = "osm-way-102"  # closest to EKCH but not emergency
HOSP_EM_A = "osm-way-101"
HOSP_EM_B = "osm-way-103"
HOSP_CZ = "osm-way-104"
POLICE_EKCH = "osm-node-201"
POLICE_FI = "osm-node-202"
FIRE_EKCH = "osm-node-301"
FIRE_FI = "osm-node-302"


def facilities():
    return [
        make_facility(id=HOSP_EM_A, name="Hvidovre Hospital", point=(12.70, 55.65), country="DK",
                      emergency=True, specialities=["trauma", "cardiology"], phone="+45 3862 3862",
                      address={"city": "Hvidovre"}),
        make_facility(id=HOSP_NEAR_NONEM, name="Klinik Amager", point=(12.66, 55.60), country="DK",
                      emergency=False, specialities=None, speciality_source=None, phone=None,
                      address={"city": "Kobenhavn"}),
        make_facility(id=HOSP_EM_B, name="Roskilde Sygehus", point=(12.85, 55.50), country="DK",
                      emergency=True, specialities=["emergency"], address={"city": "Roskilde"}),
        make_facility(id=HOSP_CZ, name="Nemocnice Na Homolce", point=(14.3712, 50.0745), country="CZ",
                      emergency=True, specialities=["trauma", "cardiology"], phone="+420 257 271 111",
                      address={"city": "Praha"}),
        make_facility(id=POLICE_EKCH, kind="police", name="Taarnby Politi", point=(12.62, 55.63), country="DK",
                      subtype="state", phone=None, address={"city": "Taarnby"}),
        make_facility(id=POLICE_FI, kind="police", name="Helsinki Police", point=(24.95, 60.17), country="FI",
                      subtype="state", address={"city": "Helsinki"}),
        make_facility(id=FIRE_EKCH, kind="fire_station", name="Station Amager", point=(12.64, 55.62), country="DK",
                      subtype="professional", address={"city": "Kobenhavn"}),
        make_facility(id=FIRE_FI, kind="fire_station", name="Helsinki Fire", point=(24.96, 60.16), country="FI",
                      subtype="professional", address={"city": "Helsinki"}),
    ]


def build_store(tmp_path: Path, name: str = "facilities.parquet") -> FacilityStore:
    path = tmp_path / name
    write_facilities_parquet(path, facilities())
    return FacilityStore(path)


def empty_store(tmp_path: Path) -> FacilityStore:
    return FacilityStore(tmp_path / "missing.parquet")
