"""Runtime-editable registry of monitored airfields and ports, plus the bundled catalogs (T19)."""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

import h3
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from seclayer.airfields import MONITORED, Airfield
from seclayer.config import Settings
from seclayer.models import UtcDatetime, utcnow

logger = logging.getLogger(__name__)

Source = Literal["seed", "catalog", "custom"]
DEFAULT_AIRFIELD_RADIUS_NM = 40.0
DEFAULT_PORT_RADIUS_NM = 12.0
AIRFIELD_RADIUS_RANGE = (5.0, 100.0)
PORT_RADIUS_RANGE = (1.0, 60.0)
SITES_VERSION = 1
H3_RES = 7
SEED_PORTS = ("FIHEL", "FIVUO", "FIKTK", "FIHMN", "FISKV", "EETLL", "EEMUG", "EESLM")


@dataclass(frozen=True)
class AirfieldSite:
    icao: str
    name: str
    lat: float
    lon: float
    h3: str
    radius_nm: float
    added_at: datetime
    source: Source

    def as_airfield(self) -> Airfield:
        known = lookup_airfield(self.icao)
        return Airfield(self.icao, self.name, self.lat, self.lon, known.elev_ft if known else 0, self.h3)


@dataclass(frozen=True)
class PortSite:
    locode: str
    name: str
    lat: float
    lon: float
    h3: str
    radius_nm: float
    added_at: datetime
    source: Source


@dataclass(frozen=True)
class CatalogAirfield:
    icao: str
    name: str
    country: str
    lat: float
    lon: float
    elev_ft: int
    type: str


@dataclass(frozen=True)
class CatalogPort:
    locode: str
    name: str
    country: str
    lat: float
    lon: float
    radius_nm: float


class SiteRegistryError(Exception):
    pass


class SiteExists(SiteRegistryError):
    pass


class SiteNotFound(SiteRegistryError):
    pass


class CapReached(SiteRegistryError):
    pass


class SitesFileCorrupt(SiteRegistryError):
    pass


# --- catalogs ---------------------------------------------------------------------------------


def _read_catalog(name: str) -> list[dict[str, str]]:
    text = (resources.files("seclayer.catalogs") / name).read_text(encoding="utf-8")
    return list(csv.DictReader(text.splitlines()))


@cache
def load_airfield_catalog() -> dict[str, CatalogAirfield]:
    return {
        r["icao"]: CatalogAirfield(
            r["icao"], r["name"], r["country"], float(r["lat"]), float(r["lon"]), int(r["elev_ft"]), r["type"]
        )
        for r in _read_catalog("airfields_catalog.csv")
    }


@cache
def load_port_catalog() -> dict[str, CatalogPort]:
    return {
        r["locode"]: CatalogPort(
            r["locode"], r["name"], r["country"], float(r["lat"]), float(r["lon"]), float(r["radius_nm"])
        )
        for r in _read_catalog("ports_catalog.csv")
    }


def lookup_airfield(icao: str) -> Airfield | None:
    """MONITORED first, then the catalog. Registry independent; never raises."""
    try:
        key = icao.strip().upper()
    except AttributeError:
        return None
    if key in MONITORED:
        return MONITORED[key]
    c = load_airfield_catalog().get(key)
    if c is None:
        return None
    lat, lon = round(c.lat, 4), round(c.lon, 4)
    return Airfield(c.icao, c.name, lat, lon, c.elev_ft, h3.latlng_to_cell(lat, lon, H3_RES))


def _search(items, code_attr: str, q: str | None, country: str | None, limit: int) -> list:
    needle = (q or "").strip().casefold()
    cc = (country or "").strip().upper()
    prefix, rest = [], []
    for it in items:
        if cc and it.country.upper() != cc:
            continue
        if not needle:
            prefix.append(it)
        elif getattr(it, code_attr).casefold().startswith(needle):
            prefix.append(it)
        elif needle in it.name.casefold():
            rest.append(it)
    return (prefix + rest)[: max(limit, 0)]


def search_airfields(q: str | None, country: str | None, limit: int = 20) -> list[CatalogAirfield]:
    return _search(load_airfield_catalog().values(), "icao", q, country, limit)


def search_ports(q: str | None, country: str | None, limit: int = 20) -> list[CatalogPort]:
    return _search(load_port_catalog().values(), "locode", q, country, limit)


# --- file format ------------------------------------------------------------------------------


def _finite(v: float) -> float:
    if not math.isfinite(v):
        raise ValueError("must be finite")
    return v


def _h3_res7(v: str) -> str:
    if not h3.is_valid_cell(v) or h3.get_resolution(v) != H3_RES:
        raise ValueError("not a valid H3 resolution 7 cell")
    return v


_Lat = Annotated[float, Field(ge=-90, le=90), AfterValidator(_finite)]
_Lon = Annotated[float, Field(ge=-180, le=180), AfterValidator(_finite)]
_Name = Annotated[str, Field(min_length=1, max_length=100)]
_H3 = Annotated[str, AfterValidator(_h3_res7)]


class _Rec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: _Name
    lat: _Lat
    lon: _Lon
    h3: _H3
    added_at: UtcDatetime
    source: Source


class _AirfieldRec(_Rec):
    icao: Annotated[str, Field(pattern=r"^[A-Z]{4}$")]
    radius_nm: Annotated[float, Field(ge=AIRFIELD_RADIUS_RANGE[0], le=AIRFIELD_RADIUS_RANGE[1])]


class _PortRec(_Rec):
    locode: Annotated[str, Field(pattern=r"^[A-Z]{2}[A-Z0-9]{3}$")]
    radius_nm: Annotated[float, Field(ge=PORT_RADIUS_RANGE[0], le=PORT_RADIUS_RANGE[1])]


class _SitesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    airfields: list[_AirfieldRec]
    ports: list[_PortRec]


def _z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S") + (
        f".{dt.microsecond:06d}" if dt.microsecond else ""
    ) + "Z"




class SiteRegistry:
    def __init__(
        self,
        path: Path,
        *,
        max_airfields: int = 25,
        max_ports: int = 50,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.path = Path(path)
        self.max_airfields = max_airfields
        self.max_ports = max_ports
        self._now = now
        self._lock = threading.Lock()
        self.corrupt = False
        self._revision = 0
        self._airfields: list[AirfieldSite] = []
        self._ports: list[PortSite] = []
        with self._lock:
            self._load_or_seed()

    @classmethod
    def from_settings(cls, settings: Settings) -> SiteRegistry:
        return cls(
            settings.data_dir / "sites.json",
            max_airfields=settings.max_airfields,
            max_ports=settings.max_ports,
        )

    @property
    def revision(self) -> int:
        return self._revision

    # -- load / seed --

    def _seed_state(self) -> tuple[list[AirfieldSite], list[PortSite]]:
        now = self._now()
        airfields = [
            AirfieldSite(a.icao, a.name, a.lat, a.lon, a.h3, DEFAULT_AIRFIELD_RADIUS_NM, now, "seed")
            for a in MONITORED.values()
        ]
        cat = load_port_catalog()
        ports = [
            self._port_from_point(c.locode, c.name, c.lat, c.lon, c.radius_nm, now, "seed")
            for c in (cat[k] for k in SEED_PORTS)
        ]
        return airfields, ports

    @staticmethod
    def _port_from_point(locode, name, lat, lon, radius, now, source) -> PortSite:
        lat, lon = round(lat, 4), round(lon, 4)
        return PortSite(locode, name, lat, lon, h3.latlng_to_cell(lat, lon, H3_RES), float(radius), now, source)

    def _load_or_seed(self) -> None:
        if not self.path.exists():
            self._airfields, self._ports = self._seed_state()
            self._write(self._airfields, self._ports)
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            parsed = _SitesFile.model_validate(raw)
            for kind, ids in (("icao", [r.icao for r in parsed.airfields]), ("locode", [r.locode for r in parsed.ports])):
                if len(set(ids)) != len(ids):
                    raise ValueError(f"duplicate {kind}")
        except (ValueError, ValidationError, OSError, UnicodeDecodeError) as exc:
            logger.error("sites file %s is invalid (%s); read-only degraded mode, seed set in memory", self.path, exc)
            try:
                shutil.copy2(self.path, self.path.with_name(self.path.name + ".corrupt"))
            except OSError:
                logger.exception("could not copy the corrupt sites file")
            self.corrupt = True
            self._airfields, self._ports = self._seed_state()
            return
        self._airfields = [AirfieldSite(**r.model_dump()) for r in parsed.airfields]
        self._ports = [PortSite(**r.model_dump()) for r in parsed.ports]

    # -- persistence --

    def _write(self, airfields: list[AirfieldSite], ports: list[PortSite]) -> None:
        def rec(s, key: str) -> dict:
            return {
                key: getattr(s, key), "name": s.name, "lat": s.lat, "lon": s.lon, "h3": s.h3,
                "radius_nm": s.radius_nm, "added_at": _z(s.added_at), "source": s.source,
            }

        doc = {
            "version": SITES_VERSION,
            "airfields": [rec(a, "icao") for a in airfields],
            "ports": [rec(p, "locode") for p in ports],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            if self.path.exists():
                shutil.copy2(self.path, self.path.with_name(self.path.name + ".bak"))
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _commit(self, airfields: list[AirfieldSite], ports: list[PortSite]) -> None:
        self._write(airfields, ports)
        self._airfields, self._ports = airfields, ports
        self._revision += 1  # last step

    # -- reads --

    def list_airfields(self) -> list[AirfieldSite]:
        with self._lock:
            return list(self._airfields)

    def list_ports(self) -> list[PortSite]:
        with self._lock:
            return list(self._ports)

    def get_airfield(self, icao: str) -> AirfieldSite | None:
        key = icao.strip().upper()
        with self._lock:
            return next((a for a in self._airfields if a.icao == key), None)

    def get_port(self, locode: str) -> PortSite | None:
        key = locode.strip().upper()
        with self._lock:
            return next((p for p in self._ports if p.locode == key), None)

    # -- mutations --

    @staticmethod
    def _check_radius(radius: float, rng: tuple[float, float]) -> float:
        if not math.isfinite(radius) or not rng[0] <= radius <= rng[1]:
            raise ValueError(f"invalid_radius: radius_nm must be between {rng[0]:g} and {rng[1]:g}")
        return float(radius)

    def add_airfield(
        self,
        icao: str,
        *,
        name: str | None = None,
        point: tuple[float, float] | None = None,
        radius_nm: float | None = None,
    ) -> AirfieldSite:
        key = icao.strip().upper()
        with self._lock:
            if self.corrupt:
                raise SitesFileCorrupt("sites file is corrupt; fix or delete it and restart")
            if any(a.icao == key for a in self._airfields):
                raise SiteExists(key)
            if point is None:
                base = load_airfield_catalog().get(key) or MONITORED.get(key)
                if base is None:
                    raise SiteNotFound("airfield_not_in_catalog")
                lat, lon, final_name, source = base.lat, base.lon, name or base.name, "catalog"
            else:
                if not name:
                    raise ValueError("name_required: name is required for a custom site")
                lon, lat = point
                final_name, source = name, "custom"
            radius = self._check_radius(
                DEFAULT_AIRFIELD_RADIUS_NM if radius_nm is None else radius_nm, AIRFIELD_RADIUS_RANGE
            )
            if len(self._airfields) >= self.max_airfields:
                raise CapReached(f"at most {self.max_airfields} airfields can be monitored")
            lat, lon = round(lat, 4), round(lon, 4)
            site = AirfieldSite(
                key, final_name, lat, lon, h3.latlng_to_cell(lat, lon, H3_RES), radius, self._now(), source
            )
            self._commit([*self._airfields, site], self._ports)
            return site

    def add_port(
        self,
        locode: str,
        *,
        name: str | None = None,
        point: tuple[float, float] | None = None,
        radius_nm: float | None = None,
    ) -> PortSite:
        key = locode.strip().upper()
        with self._lock:
            if self.corrupt:
                raise SitesFileCorrupt("sites file is corrupt; fix or delete it and restart")
            if any(p.locode == key for p in self._ports):
                raise SiteExists(key)
            if point is None:
                base = load_port_catalog().get(key)
                if base is None:
                    raise SiteNotFound("port_not_in_catalog")
                lat, lon, final_name, source = base.lat, base.lon, name or base.name, "catalog"
                default_radius = base.radius_nm
            else:
                if not name:
                    raise ValueError("name_required: name is required for a custom site")
                lon, lat = point
                final_name, source, default_radius = name, "custom", DEFAULT_PORT_RADIUS_NM
            radius = self._check_radius(default_radius if radius_nm is None else radius_nm, PORT_RADIUS_RANGE)
            if len(self._ports) >= self.max_ports:
                raise CapReached(f"at most {self.max_ports} ports can be monitored")
            site = self._port_from_point(key, final_name, lat, lon, radius, self._now(), source)
            self._commit(self._airfields, [*self._ports, site])
            return site

    def remove_airfield(self, icao: str) -> None:
        key = icao.strip().upper()
        with self._lock:
            if self.corrupt:
                raise SitesFileCorrupt("sites file is corrupt; fix or delete it and restart")
            if not any(a.icao == key for a in self._airfields):
                raise SiteNotFound(key)
            self._commit([a for a in self._airfields if a.icao != key], self._ports)

    def remove_port(self, locode: str) -> None:
        key = locode.strip().upper()
        with self._lock:
            if self.corrupt:
                raise SitesFileCorrupt("sites file is corrupt; fix or delete it and restart")
            if not any(p.locode == key for p in self._ports):
                raise SiteNotFound(key)
            self._commit(self._airfields, [p for p in self._ports if p.locode != key])
