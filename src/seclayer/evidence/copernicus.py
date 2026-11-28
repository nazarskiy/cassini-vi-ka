"""Sentinel-2 image chips from Copernicus (CDSE) as event evidence.

Context, not proof: Sentinel-2 passes at about 10:20 UTC and sees neither a drone nor a balloon.
The scene's own time, cloud cover and the gap to the event go into a JSON sidecar.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from seclayer.airfields import Airfield
from seclayer.config import Settings, get_settings
from seclayer.evidence.canonical import canonical_json_bytes, iso_ms
from seclayer.evidence.store import EvidenceStore
from seclayer.models import Evidence, EvidenceKind, Source, utcnow
from seclayer.sites import lookup_airfield

log = logging.getLogger("seclayer.evidence.copernicus")

SOURCE_NAME = "copernicus-cdse"  # Evidence.source AND Source.name (consumers join on it)
TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
CATALOG_URL = "https://sh.dataspace.copernicus.eu/api/v1/catalog/1.0.0/search"
PROCESS_URL = "https://sh.dataspace.copernicus.eu/api/v1/process"
CHIP_SIZE_M = 5120  # box edge, metres
CHIP_PX = 512  # output width = height, about 10 m per pixel (native S2 pixel)
TOKEN_SKEW_S = 60  # refresh this many seconds before expiry
CATALOG_TTL_S = 6 * 3600  # reuse an "incomplete" catalog answer for this long
CATALOG_COMPLETE_AFTER = timedelta(days=7)
CATALOG_LIMIT = 50
LICENSE = "Copernicus Sentinel data (free, full and open)"
CRS_URL = "http://www.opengis.net/def/crs/EPSG/0/4326"
RENDERING_ID = "s2_truecolor@1"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

BBox = tuple[float, float, float, float]  # (west, south, east, north), degrees, WGS84

S2_TRUECOLOR = """//VERSION=3
function setup(){return{input:[{bands:["B04","B03","B02","dataMask"]}],output:{bands:4,sampleType:"AUTO"}};}
function evaluatePixel(s){const g=2.5;return [g*s.B04,g*s.B03,g*s.B02,s.dataMask];}
"""


class Product(StrEnum):
    s2_l2a = "sentinel-2-l2a"  # phase 2 adds s1_grd = "sentinel-1-grd"


class Role(StrEnum):
    best = "best"  # phase 2 adds before / after


class CopernicusError(Exception):
    """Internal; never escapes fetch_chips."""


class AuthError(CopernicusError):
    """Token endpoint failed, or 401 after one refresh."""


class MissingCredentials(AuthError):
    """Raised only when a network call is actually needed."""


class ApiError(CopernicusError):
    """Non-2xx after retries, timeout, bad payload."""


class BudgetExceeded(ApiError):
    """total_budget_s used up."""


@dataclass(frozen=True)
class Scene:
    id: str  # catalog feature id
    product: Product
    time: datetime  # properties.datetime, tz-aware UTC
    cloud_cover: float | None  # eo:cloud_cover, percent, tile-wide
    platform: str | None


@dataclass(frozen=True)
class SelectionPolicy:
    s2_window_days: float = 5.0  # scenes within event_time +/- N days (edges inclusive)
    cloud_good: float = 25.0  # percent; bucket 0
    cloud_max: float = 60.0  # percent; above this a scene is rejected


@dataclass(frozen=True)
class ChipConfig:
    size_m: int = CHIP_SIZE_M
    px: int = CHIP_PX
    policy: SelectionPolicy = field(default_factory=SelectionPolicy)
    total_budget_s: float = 120.0  # wall-clock cap for one fetch_chips call
    http_timeout_s: float = 60.0  # catalog and token; the Process call uses 2x; capped by the remaining budget


@dataclass(frozen=True)
class Chip:
    scene: Scene
    role: Role
    bbox: BBox
    gap_hours: float  # scene.time - event time, hours, 2 decimals; negative = before the event
    image: Evidence  # kind image_chip, ext png
    sidecar: Evidence  # kind image_chip, ext json
    retrieved_at: datetime  # when CDSE was queried for this chip (stable across re-runs)
    cache_hit: bool  # True if the PNG came from the disk cache


def bbox_around(lat: float, lon: float, size_m: int = CHIP_SIZE_M) -> BBox:
    """Square box centred on (lat, lon), 5-decimal bounds. ValueError if abs(lat) > 80."""
    if abs(lat) > 80:
        raise ValueError(f"latitude out of range for a chip box: {lat}")
    dlat = (size_m / 2) / 111_320
    dlon = dlat / math.cos(math.radians(lat))
    return (
        round(lon - dlon, 5),
        round(lat - dlat, 5),
        round(lon + dlon, 5),
        round(lat + dlat, 5),
    )


def select_scene(
    scenes: Sequence[Scene], event_time: datetime, policy: SelectionPolicy = SelectionPolicy()
) -> Scene | None:
    """Best clear pass: clear bucket first, then before the event, then least cloud, then closest."""
    n = timedelta(days=policy.s2_window_days)
    ok = [
        s
        for s in scenes
        if event_time - n <= s.time <= event_time + n
        and s.cloud_cover is not None
        and s.cloud_cover <= policy.cloud_max
    ]

    def key(s: Scene) -> tuple[int, bool, float, timedelta]:
        cc = s.cloud_cover or 0.0
        return (0 if cc <= policy.cloud_good else 1, s.time > event_time, cc, abs(s.time - event_time))

    return min(ok, key=key, default=None)


def _utc_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _floor_hour(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _ceil_hour(dt: datetime) -> datetime:
    f = _floor_hour(dt)
    return f if f == dt.astimezone(UTC) else f + timedelta(hours=1)


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _retry_delay(resp: httpx.Response) -> float:
    try:
        return max(0.0, min(float(resp.headers["Retry-After"]), 10.0))
    except (KeyError, ValueError):
        return 1.0


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.stem}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _time_range(t: datetime) -> dict[str, str]:
    """Whole seconds, floor for `from` and ceil for `to`, so the scene time is always inside."""
    lo = (t - timedelta(seconds=60)).astimezone(UTC).replace(microsecond=0)
    hi_raw = (t + timedelta(seconds=60)).astimezone(UTC)
    hi = hi_raw.replace(microsecond=0) + (timedelta(seconds=1) if hi_raw.microsecond else timedelta())
    return {"from": _utc_z(lo), "to": _utc_z(hi)}


class CopernicusClient:
    def __init__(
        self,
        client_id: str | None,
        client_secret: str | None,
        *,
        http: httpx.Client | None = None,
        cache_dir: Path | None = None,
        refresh: bool = False,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        config: ChipConfig = ChipConfig(),
    ) -> None:
        """Empty credentials are allowed: the client then serves only from the disk cache."""
        self._id = client_id or ""
        self._secret = client_secret or ""
        self._owns_http = http is None
        self._http = http if http is not None else httpx.Client()
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.refresh = refresh
        self.clock = clock or utcnow
        self._sleep = sleep or time.sleep
        self.config = config
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: datetime | None = None

    def __repr__(self) -> str:
        return f"CopernicusClient(cache_dir={self.cache_dir!r}, refresh={self.refresh!r})"

    @classmethod
    def from_settings(cls, settings: Settings | None = None, **kw: Any) -> CopernicusClient:
        s = settings or get_settings()
        secret = s.cdse_client_secret.get_secret_value() if s.cdse_client_secret else None
        kw.setdefault("cache_dir", s.data_dir / "cache" / "copernicus")
        return cls(s.cdse_client_id, secret, **kw)

    def __enter__(self) -> CopernicusClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    # --- HTTP plumbing -------------------------------------------------------------------------

    def _check_budget(self, deadline: float | None) -> float | None:
        """Raise when the budget is used up, else return the remaining seconds (None = unlimited)."""
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BudgetExceeded(f"chip budget of {self.config.total_budget_s:g} s exhausted")
        return remaining

    def _post(
        self,
        url: str,
        *,
        deadline: float | None,
        timeout: float,
        auth: bool = True,
        json_body: Any = None,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        err: type[CopernicusError] = ApiError,
    ) -> httpx.Response:
        """POST with a budget check and capped timeout per attempt, one retry for 429/5xx/transport
        errors, and (auth) one token refresh on 401. Returns a 2xx response."""
        retried = refreshed = False
        while True:
            remaining = self._check_budget(deadline)
            hdrs = dict(headers or {})
            token: str | None = None
            if auth:
                token = self.get_token(deadline)
                hdrs["Authorization"] = f"Bearer {token}"
            t = timeout if remaining is None else min(timeout, remaining)
            try:
                resp = self._http.post(url, json=json_body, data=data, headers=hdrs, timeout=t)
            except httpx.TransportError as e:
                if retried:
                    raise err(type(e).__name__) from None
                retried = True
                self._sleep(1)
                continue
            sc = resp.status_code
            if sc == 401 and auth:
                if refreshed:
                    raise AuthError("HTTP 401 after token refresh")
                refreshed = True
                self._drop_token(token)
                continue
            if sc == 429 or sc >= 500:
                if retried:
                    raise err(f"HTTP {sc}")
                retried = True
                self._sleep(_retry_delay(resp))
                continue
            if sc != 200:
                detail = f"HTTP {sc}" if err is AuthError else f"HTTP {sc}: {resp.text[:200]}"
                raise err(detail)
            return resp

    def _drop_token(self, failed: str | None) -> None:
        with self._lock:
            if self._token is not None and self._token == failed:  # another thread may have refreshed
                self._token = None
                self._expires_at = None

    def get_token(self, deadline: float | None = None) -> str:
        with self._lock:
            if self._token and self._expires_at and self.clock() < self._expires_at:
                return self._token
            if not self._id or not self._secret:
                raise MissingCredentials("CDSE credentials not set")
            resp = self._post(
                TOKEN_URL,
                deadline=deadline,
                timeout=self.config.http_timeout_s,
                auth=False,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._id,
                    "client_secret": self._secret,
                },
                err=AuthError,
            )
            try:
                payload = resp.json()
                token = payload["access_token"]
            except (ValueError, KeyError, TypeError):
                raise AuthError("token response has no access_token") from None
            try:
                ttl = float(payload.get("expires_in", 300))
            except (TypeError, ValueError):
                ttl = 300.0
            self._token = token
            self._expires_at = self.clock() + timedelta(seconds=ttl - TOKEN_SKEW_S)
            return token

    # --- catalog -------------------------------------------------------------------------------

    def _catalog_path(self, product: Product, bbox: BBox, start: datetime, end: datetime) -> Path | None:
        if self.cache_dir is None:
            return None
        raw = f"{product.value}|{','.join(f'{x:.5f}' for x in bbox)}|{iso_ms(start)}|{iso_ms(end)}"
        return self.cache_dir / "catalog" / f"{hashlib.sha256(raw.encode()).hexdigest()}.json"

    @staticmethod
    def _scene_to_json(s: Scene) -> dict[str, Any]:
        return {
            "id": s.id,
            "product": s.product.value,
            "time": iso_ms(s.time),
            "cloud_cover": s.cloud_cover,
            "platform": s.platform,
        }

    @staticmethod
    def _scene_from_json(d: dict[str, Any]) -> Scene:
        return Scene(d["id"], Product(d["product"]), _parse_dt(d["time"]), d["cloud_cover"], d["platform"])

    def _read_catalog_cache(self, path: Path | None) -> list[Scene] | None:
        if path is None or self.refresh:
            return None
        try:
            doc = json.loads(path.read_text("utf-8"))
            fetched_at = _parse_dt(doc["fetched_at"])
            scenes = [self._scene_from_json(d) for d in doc["scenes"]]
            complete = bool(doc["complete"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if complete or (self.clock() - fetched_at).total_seconds() < CATALOG_TTL_S:
            return scenes
        return None

    def search_scenes(
        self,
        product: Product,
        bbox: BBox,
        start: datetime,
        end: datetime,
        *,
        deadline: float | None = None,
    ) -> list[Scene]:
        path = self._catalog_path(product, bbox, start, end)
        cached = self._read_catalog_cache(path)
        if cached is not None:  # cache first: no token, no network
            return cached
        body = {
            "collections": [product.value],
            "bbox": list(bbox),
            "datetime": f"{_utc_z(start)}/{_utc_z(end)}",
            "limit": CATALOG_LIMIT,
        }
        resp = self._post(
            CATALOG_URL, deadline=deadline, timeout=self.config.http_timeout_s, json_body=body
        )
        try:
            doc = resp.json()
            features = doc["features"]
        except (ValueError, KeyError, TypeError):
            raise ApiError("bad catalog payload") from None
        ctx = doc.get("context") if isinstance(doc.get("context"), dict) else {}
        links = doc.get("links") if isinstance(doc.get("links"), list) else []
        if (
            doc.get("next")
            or ctx.get("next")
            or any(isinstance(x, dict) and x.get("rel") == "next" for x in links)
        ):
            log.warning("catalog returned a next page; scenes beyond the first %d ignored", CATALOG_LIMIT)
        scenes: list[Scene] = []
        for f in features:
            try:
                props = f["properties"]
                cc = props.get("eo:cloud_cover")
                scenes.append(
                    Scene(
                        id=f["id"],
                        product=product,
                        time=_parse_dt(props["datetime"]),
                        cloud_cover=float(cc) if cc is not None else None,
                        platform=props.get("platform"),
                    )
                )
            except (KeyError, TypeError, ValueError):
                log.debug("dropping catalog feature without id or datetime")
        if path is not None:
            now = self.clock()
            doc_out = {
                "fetched_at": iso_ms(now),
                "complete": now >= end + CATALOG_COMPLETE_AFTER,
                "scenes": [self._scene_to_json(s) for s in scenes],
            }
            try:
                _atomic_write(path, canonical_json_bytes(doc_out))
            except OSError as e:
                log.warning("catalog cache write failed: %s", type(e).__name__)
        return scenes

    # --- chip rendering ------------------------------------------------------------------------

    def _process_body(self, scene: Scene, bbox: BBox) -> dict[str, Any]:
        px = self.config.px
        return {
            "input": {
                "bounds": {"bbox": list(bbox), "properties": {"crs": CRS_URL}},
                "data": [
                    {
                        "type": scene.product.value,
                        "dataFilter": {"timeRange": _time_range(scene.time)},
                    }
                ],
            },
            "output": {
                "width": px,
                "height": px,
                "responses": [{"identifier": "default", "format": {"type": "image/png"}}],
            },
            "evalscript": S2_TRUECOLOR,
        }

    def render_chip(
        self, scene: Scene, bbox: BBox, *, deadline: float | None = None
    ) -> tuple[bytes, datetime, bool]:
        """(PNG bytes, retrieved_at, cache_hit)."""
        body = self._process_body(scene, bbox)
        key = hashlib.sha256(
            canonical_json_bytes({"product": scene.product.value, "scene_id": scene.id, "request": body})
        ).hexdigest()
        png_path = meta_path = None
        if self.cache_dir is not None:
            png_path = self.cache_dir / "chips" / f"{key}.png"
            meta_path = self.cache_dir / "chips" / f"{key}.json"
        if png_path is not None and meta_path is not None and not self.refresh:
            try:
                png = png_path.read_bytes()
                retrieved_at = _parse_dt(json.loads(meta_path.read_text("utf-8"))["retrieved_at"])
                if png.startswith(_PNG_MAGIC):
                    return png, retrieved_at, True
            except (OSError, ValueError, KeyError, TypeError):
                pass  # corrupt or half-written pair: fetch again
        resp = self._post(
            PROCESS_URL,
            deadline=deadline,
            timeout=2 * self.config.http_timeout_s,
            json_body=body,
            headers={"Accept": "image/png"},
        )
        png = resp.content
        if not resp.headers.get("content-type", "").startswith("image/png"):
            raise ApiError("Process API did not return image/png")
        if not png.startswith(_PNG_MAGIC):
            raise ApiError("Process API body is not a PNG")
        pu = resp.headers.get("x-processingunits-spent")
        log.debug("process api spent %s processing units", pu)
        retrieved_at = self.clock()
        if png_path is not None and meta_path is not None:
            meta: dict[str, Any] = {"retrieved_at": iso_ms(retrieved_at), "processing_units": None}
            try:
                meta["processing_units"] = float(pu) if pu is not None else None
            except ValueError:
                pass
            try:
                _atomic_write(png_path, png)
                _atomic_write(meta_path, canonical_json_bytes(meta))  # last: the "complete" marker
            except OSError as e:
                log.warning("chip cache write failed: %s", type(e).__name__)
        return png, retrieved_at, False


def fetch_chips(
    store: EvidenceStore,
    *,
    when: datetime,
    airfield: str | None = None,
    point: tuple[float, float] | None = None,
    client: CopernicusClient | None = None,
    site: Airfield | None = None,
) -> list[Chip]:
    """Phase 1: zero or one chip (S2). Never raises for network, auth, API or no-scene problems."""
    if (airfield is None) == (point is None):
        raise ValueError("give exactly one of airfield or point")
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("when must be timezone-aware")
    if airfield is not None:
        af = site or lookup_airfield(airfield)
        if af is None:
            raise ValueError(f"unknown airfield: {airfield!r}")
        lat, lon = af.lat, af.lon
        place = airfield
    else:
        assert point is not None
        lon, lat = point
        place = f"{lon},{lat}"

    owns = client is None
    cl = client if client is not None else CopernicusClient.from_settings()
    try:
        cfg = cl.config
        bbox = bbox_around(lat, lon, cfg.size_m)  # ValueError is raised, not swallowed
        deadline = time.monotonic() + cfg.total_budget_s
        product = Product.s2_l2a
        try:
            n = timedelta(days=cfg.policy.s2_window_days)
            scenes = cl.search_scenes(
                product, bbox, _floor_hour(when - n), _ceil_hour(when + n), deadline=deadline
            )
            scene = select_scene(scenes, when, cfg.policy)
            if scene is None:
                clouds = [s.cloud_cover for s in scenes if s.cloud_cover is not None]
                best = f"{min(clouds):g}" if clouds else "n/a"
                log.info(
                    "no usable %s scene for %s within +/-%g d of %s; scenes seen=%d, best cloud=%s",
                    product.value,
                    place,
                    cfg.policy.s2_window_days,
                    iso_ms(when),
                    len(scenes),
                    best,
                )
                return []
            png, retrieved_at, cache_hit = cl.render_chip(scene, bbox, deadline=deadline)
            image = store.put_png(png, source=SOURCE_NAME, captured_at=scene.time, evidence_id="ev1")
            gap = round((scene.time - when).total_seconds() / 3600, 2)
            sidecar_doc = {
                "schema": "copernicus_chip@1",
                "image_sha256": image.sha256,
                "product": scene.product.value,
                "scene_id": scene.id,
                "platform": scene.platform,
                "scene_time": iso_ms(scene.time),
                "cloud_cover_pct": scene.cloud_cover,
                "cloud_cover_scope": "tile",
                "role": Role.best.value,
                "event_time": iso_ms(when),
                "gap_hours": gap,
                "airfield": airfield,
                "point": [lon, lat],
                "bbox": list(bbox),
                "bbox_size_m": cfg.size_m,
                "width": cfg.px,
                "height": cfg.px,
                "nominal_resolution_m": 10,
                "crs": "EPSG:4326",
                "rendering": RENDERING_ID,
                "retrieved_at": iso_ms(retrieved_at),
                "attribution": (
                    f"Contains modified Copernicus Sentinel data {scene.time.year}, "
                    "processed via the Copernicus Data Space Ecosystem."
                ),
                "caveat": (
                    "Context imagery from the scene time above, not from the event time. "
                    "It does not show or prove the event. Cloud cover is for the whole tile, "
                    "not this chip; near a tile overlap the chip can mix two tiles."
                ),
            }
            sidecar = store.put_json(
                sidecar_doc,
                kind=EvidenceKind.image_chip,
                source=SOURCE_NAME,
                captured_at=scene.time,
                evidence_id="ev2",
            )
            return [Chip(scene, Role.best, bbox, gap, image, sidecar, retrieved_at, cache_hit)]
        except BudgetExceeded:
            log.warning("chip budget of %g s exhausted", cfg.total_budget_s)
        except MissingCredentials:
            log.warning(
                "CDSE credentials not set (CDSE_CLIENT_ID/CDSE_CLIENT_SECRET) "
                "and no cached imagery; skipping"
            )
        except (CopernicusError, httpx.HTTPError, OSError, ValueError) as e:
            log.warning("%s chip skipped: %s: %s", product.value, type(e).__name__, e)
        return []
    finally:
        if owns:
            cl.close()


def chips_to_evidence(chips: Sequence[Chip]) -> list[Evidence]:
    """[chip1.image, chip1.sidecar, chip2.image, ...], ready for number_evidence()."""
    return [e for c in chips for e in (c.image, c.sidecar)]


def copernicus_source(chips: Sequence[Chip]) -> Source | None:
    if not chips:
        return None
    return Source(name=SOURCE_NAME, license=LICENSE, retrieved_at=max(c.retrieved_at for c in chips))


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m seclayer.evidence.copernicus",
        description="Fetch a Sentinel-2 context chip for an airfield or point near a time.",
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--airfield", metavar="ICAO")
    g.add_argument("--point", metavar="LON,LAT")
    p.add_argument("--time", required=True, metavar="ISO", help="timezone required, e.g. 2025-09-22T19:00Z")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        ns = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2

    def usage(msg: str) -> int:
        print(f"{parser.prog}: error: {msg}", file=sys.stderr)
        return 2

    try:
        when = datetime.fromisoformat(ns.time)
    except ValueError:
        return usage(f"bad --time: {ns.time!r}")
    if when.tzinfo is None or when.utcoffset() is None:
        return usage("--time must carry a zone or Z")
    point: tuple[float, float] | None = None
    if ns.airfield is not None:
        if lookup_airfield(ns.airfield) is None:
            return usage(f"unknown airfield: {ns.airfield!r}")
    else:
        try:
            lon_s, lat_s = ns.point.split(",")
            point = (float(lon_s), float(lat_s))
        except ValueError:
            return usage(f"bad --point (want LON,LAT): {ns.point!r}")
        if abs(point[1]) > 80:
            return usage("latitude out of range")

    settings = get_settings()
    logging.basicConfig(level=settings.log_level, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    store = EvidenceStore.from_settings(settings)
    with CopernicusClient.from_settings(settings) as client:
        chips = fetch_chips(store, when=when, airfield=ns.airfield, point=point, client=client)
    out = {
        "chips": [
            {
                "product": c.scene.product.value,
                "scene_id": c.scene.id,
                "scene_time": iso_ms(c.scene.time),
                "cloud_cover_pct": c.scene.cloud_cover,
                "role": c.role.value,
                "gap_hours": c.gap_hours,
                "image_uri": c.image.uri,
                "image_path": str(store.resolve(c.image.uri)),
                "sidecar_uri": c.sidecar.uri,
                "cache_hit": c.cache_hit,
            }
            for c in chips
        ]
    }
    print(json.dumps(out))
    return 0 if chips else 1


if __name__ == "__main__":
    raise SystemExit(main())
