"""Read-only WeatherStore over data/weather.parquet and the single atomic writer (T39).

Same pattern as HazardStore: an immutable snapshot swapped by `reload_if_changed()` when the file's mtime or
size changes; a missing or corrupt file is an empty store and nothing here raises on a read path.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from seclayer.config import Settings
from seclayer.facilities.store import write_frame
from seclayer.models import utcnow
from seclayer.weather.model import WeatherRecord, WeatherSource

logger = logging.getLogger(__name__)

PARQUET_NAME = "weather.parquet"
META_NAME = "weather_meta.json"
OBSERVATION_RETENTION = timedelta(days=14)
_SOURCE_RANK = {"NOAA AWC METAR": 0, "Open-Meteo": 1, "Open-Meteo ERA5": 2}
_DT = pl.Datetime("us", "UTC")
SCHEMA: dict[str, Any] = {
    "id": pl.Utf8, "site": pl.Utf8, "site_kind": pl.Utf8, "lon": pl.Float64, "lat": pl.Float64,
    "observed_at": _DT, "kind": pl.Utf8, "temp_c": pl.Float64, "wind_dir_deg": pl.Int64,
    "wind_kt": pl.Float64, "gust_kt": pl.Float64, "visibility_m": pl.Float64, "ceiling_ft": pl.Float64,
    "cloud_cover_pct": pl.Float64, "precip_mm": pl.Float64, "weather_code": pl.Int64, "wx": pl.Utf8,
    "flight_category": pl.Utf8, "raw": pl.Utf8, "assessment": pl.Utf8, "assessment_reasons": pl.Utf8,
    "source_name": pl.Utf8, "source_license": pl.Utf8, "source_url": pl.Utf8, "source_retrieved_at": _DT,
}
_PLAIN = ("id", "site", "site_kind", "observed_at", "kind", "temp_c", "wind_dir_deg", "wind_kt", "gust_kt",
          "visibility_m", "ceiling_ft", "cloud_cover_pct", "precip_mm", "weather_code", "wx", "flight_category",
          "raw", "assessment")


def _rank(rec: WeatherRecord) -> int:
    return _SOURCE_RANK.get(rec.source.name, 9)


def record_to_row(rec: WeatherRecord) -> dict[str, Any]:
    row = {k: getattr(rec, k) for k in _PLAIN}
    row.update(lon=rec.point[0], lat=rec.point[1], assessment_reasons=json.dumps(rec.assessment_reasons),
               source_name=rec.source.name, source_license=rec.source.license, source_url=rec.source.url,
               source_retrieved_at=rec.source.retrieved_at)
    return row


def row_to_record(r: dict[str, Any]) -> WeatherRecord:
    data = {k: r.get(k) for k in _PLAIN}
    data["point"] = (r["lon"], r["lat"])
    data["assessment_reasons"] = json.loads(r.get("assessment_reasons") or "[]")
    data["source"] = WeatherSource(name=r["source_name"], license=r.get("source_license") or "",
                                   url=r.get("source_url") or "",
                                   retrieved_at=r.get("source_retrieved_at") or r["observed_at"])
    return WeatherRecord.model_validate(data)


def read_records(path: Path) -> list[WeatherRecord]:
    """All records of the file; missing or corrupt file gives []. Malformed rows are skipped. Never raises."""
    try:
        df = pl.read_parquet(Path(path))
        for col, dtype in SCHEMA.items():
            if col not in df.columns:
                df = df.with_columns(pl.lit(None, dtype=dtype).alias(col))
        rows = df.select(list(SCHEMA)).to_dicts()
    except Exception as exc:  # noqa: BLE001
        logger.debug("weather file %s unreadable (%s)", path, exc)
        return []
    out = []
    for r in rows:
        try:
            out.append(row_to_record(r))
        except Exception:  # noqa: BLE001
            logger.debug("weather: skipping malformed row %r", r.get("id"))
    return out


def write_records(path: Path, records: Sequence[WeatherRecord], *, now: Callable[[], datetime] = utcnow) -> None:
    """Merge with the existing rows, dedupe on id (new wins), drop observations older than 14 days (reanalysis
    rows are kept), write atomically (the only writer), sorted by (site, observed_at, id)."""
    path = Path(path)
    cutoff = now() - OBSERVATION_RETENTION
    merged: dict[str, WeatherRecord] = {r.id: r for r in read_records(path)}
    merged.update({r.id: r for r in records})
    kept = [r for r in merged.values() if r.kind == "reanalysis" or r.observed_at >= cutoff]
    kept.sort(key=lambda r: (r.site, r.observed_at, r.id))
    rows = [record_to_row(r) for r in kept]
    write_frame(path, pl.DataFrame(rows, schema=SCHEMA, orient="row") if rows else pl.DataFrame(schema=SCHEMA))


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


class WeatherStore:
    def __init__(self, path: Path, *, now: Callable[[], datetime] = utcnow) -> None:
        self._path = Path(path)
        self._now = now
        self._lock = threading.RLock()
        self._records: tuple[WeatherRecord, ...] = ()
        self._by_site: dict[str, tuple[WeatherRecord, ...]] = {}
        self._sig: tuple[int, int] | None = None
        self._warned_sig: tuple[int, int] | None = None
        self.reload_if_changed()

    @classmethod
    def from_settings(cls, settings: Settings) -> WeatherStore:
        return cls(settings.data_dir / PARQUET_NAME)

    @property
    def path(self) -> Path:
        return self._path

    def __len__(self) -> int:
        return len(self._records)

    def reload_if_changed(self) -> None:
        """One stat; swap the snapshot when mtime_ns/size changed. Never raises."""
        try:
            st = os.stat(self._path)
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig == self._sig:
            return
        with self._lock:
            if sig == self._sig:
                return
            records: list[WeatherRecord] = []
            if sig is not None:
                records = read_records(self._path)
                if not records and self._warned_sig != sig:
                    logger.debug("weather file %s empty or unreadable; using empty store", self._path)
                    self._warned_sig = sig
            by_site: dict[str, list[WeatherRecord]] = {}
            for r in records:
                by_site.setdefault(r.site, []).append(r)
            self._by_site = {k: tuple(v) for k, v in by_site.items()}
            self._records = tuple(records)
            self._sig = sig

    def meta(self) -> dict:
        try:
            data = json.loads((self._path.parent / META_NAME).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def sites(self) -> list[str]:
        return sorted(self._by_site)

    def latest(self, site: str | None = None) -> list[WeatherRecord]:
        """Newest observation per site (tie: source rank), sorted by site. `site` matches upper-case."""
        by_site = self._by_site
        keys = [site.upper()] if site else sorted(by_site)
        out = []
        for k in keys:
            obs = [r for r in by_site.get(k, ()) if r.kind == "observation"]
            if obs:
                out.append(min(obs, key=lambda r: (-r.observed_at.timestamp(), _rank(r))))
        return out

    def at(self, site: str, when: datetime, window_h: float = 3) -> WeatherRecord | None:
        """Record of any kind nearest `when` within `window_h` hours (tie: metar < openmeteo < era5)."""
        best = None
        best_key = None
        for r in self._by_site.get(site.upper(), ()):
            d = abs((r.observed_at - when).total_seconds())
            if d > window_h * 3600:
                continue
            key = (d, _rank(r))
            if best_key is None or key < best_key:
                best, best_key = r, key
        return best

    def nearest_site(self, point: tuple[float, float], radius_km: float = 25) -> tuple[str, float] | None:
        """(site, distance_km) of the nearest site with at least one record, within `radius_km`."""
        best: tuple[str, float] | None = None
        for site, recs in self._by_site.items():
            newest = max(recs, key=lambda r: r.observed_at)
            d = _haversine_km(point, newest.point)
            if d <= radius_km and (best is None or d < best[1]):
                best = (site, d)
        return best
