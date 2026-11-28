# T10 Copernicus image chips as evidence
Status: done
Brief: `seclayer.evidence.copernicus`: for an event's airfield (or a point) and a time, find the best Sentinel-2 L2A scene near that time over a 5.12 km box, render a 512x512 PNG chip through the CDSE Sentinel Hub Process API, and store it through the T09 `EvidenceStore` as an `image_chip` `Evidence`, plus one small JSON sidecar evidence item (also kind `image_chip`, ext `json`) with the scene's own date, cloud cover and product type.

## Goal
- Give an event a picture of "the airfield at the best clear pass near the event". It is **context, not proof**: Sentinel-2 passes at about 10:20 UTC and sees neither a drone nor a balloon. The scene's real acquisition time, its cloud cover and the gap to the event are recorded in the evidence, never hidden.
- Use only `httpx` (declared) against the CDSE token endpoint, the Sentinel Hub Catalog API and the Process API. No `sentinelhub`, no Pillow, no new dependency.
- Spend no CDSE quota on re-runs, and **serve cached chips offline with no credentials** (a demo laptop with a warm `data/cache` must work without network or secrets).
- Never break the event pipeline: no scene, no credentials (and a cold cache) or any API error gives `[]` and a log line; the caller still emits the event.
- Chips are fetched BEFORE `EventStore.append`, because events are immutable (T09 decision). The caller adds the evidence items to the `Event` it is about to append.

### Phase split (decision of the orchestrator)
- **Phase 1 (this task, at most 2 h):** S2 single best chip, sidecar, token cache, catalog and chip disk caches, offline cache serving, graceful degradation, minimal CLI (`--airfield` / `--point` / `--time`), the T09 one-line change. Estimated 400-450 lines of module plus about 14 tests.
- **Phase 2 (not this task, see Out of scope):** Sentinel-1 GRD, before/after pair mode, CLI flags `--product --pair --days --max-cloud --refresh --out`. The verified S1 facts are kept below so phase 2 does not need new research.

### Verified facts (28 Nov 2026, real requests with the project's CDSE client)
- **Token** (`client_credentials`) returns HTTP 200, `expires_in = 1800` s, `token_type = Bearer`. Verified.
- **Catalog** `POST https://sh.dataspace.copernicus.eu/api/v1/catalog/1.0.0/search` (Bearer token) with `collections`, `bbox`, `datetime: "<from>/<to>"`, `limit` returns 200 and features with `id`, `properties.datetime`, `properties.eo:cloud_cover`, `properties.platform`. Verified for EKCH, bbox `[12.61528, 55.5949, 12.69672, 55.6409]`, 20-26 Sep 2025, S2 L2A: 4 scenes:
  - `S2C_MSIL2A_20250925T102811_N0511_R108_T33UUB_20250925T154059.SAFE`, 2025-09-25T10:35:39.667Z, 29.75 %
  - `S2A_MSIL2A_20250924T102041_N0511_R065_T33UUB_20250924T160513.SAFE`, 2025-09-24T10:25:43.342Z, 5.47 %
  - `S2C_MSIL2A_20250922T101741_N0511_R065_T33UUB_20250922T155314.SAFE`, 2025-09-22T10:25:41.977Z, 87.96 %
  - `S2B_MSIL2A_20250920T102619_N0511_R108_T33UUB_20250920T142941.SAFE`, 2025-09-20T10:35:22.875Z, 51.23 %
- **Process API S2** (`POST https://sh.dataspace.copernicus.eu/api/v1/process`, `Accept: image/png`): body in "Request bodies" returned 200, `image/png`, **512x512, 628,898 bytes**, `x-processingunits-spent: 1.0`. Visually checked: a clear true-colour view of Kastrup, runways and terminal visible.
- **Phase 2 facts (verified, S1):** catalog features for 22-23 Sep 2025 carry `sar:polarizations` (`["VV","VH"]`), `sar:instrument_mode` (`IW`), `sar:product_type` (`GRD`), `platform` (`sentinel-1c`); the catalog time is the acquisition start (e.g. `S1C_IW_GRDH_1SDV_20250922T170038_..._COG.SAFE` at 17:00:38Z). The S1 Process request in "Phase 2 sketch" returned 200, 512x512, 295,825 bytes, 0.667 PU (speckled VV view of the airfield).
- Test PNGs (not in the repo): `/private/tmp/claude-501/-Users-nazarskiy-Workspace-souteze-cassini-vi-ka/f53be8fb-721c-4994-a162-7345680a7582/scratchpad/t10/ekch_s2_20250924.png` and `.../ekch_s1_20250922.png`. 2 of the 3 allowed Process requests were used.
- **Not verified:** the Copernicus data licence wording; behaviour of 429 and `Retry-After` on the Process API; whether a catalog `next` page ever appears for a 10-day window.
- Cloud cover is **tile-wide** (100x100 km tile), not over the chip: a chip from a 5 % tile can still hold a cloud. Near a tile overlap the catalog can return two tiles for one acquisition; the Process API then mosaics them while the sidecar records one tile's cloud cover. Both go into the sidecar caveat (`cloud_cover_scope: "tile"`).

## Files
- create: `src/seclayer/evidence/copernicus.py` (everything below, including `main()` and `if __name__ == "__main__": raise SystemExit(main())`)
- create: `tests/evidence/test_copernicus.py` (unique basename; no `__init__.py`, see T09)
- modify: `src/seclayer/evidence/store.py`: **exactly one line**, in `ALLOWED_EXT_BY_KIND`: `EvidenceKind.image_chip: frozenset({"png"})` becomes `EvidenceKind.image_chip: frozenset({"png", "json"})`. Reason: the sidecar is stored with `put_json(..., kind=EvidenceKind.image_chip)` (orchestrator decision; no new Contract value, the Contract's `kind` list is unchanged). `put_png` keeps working unchanged; `.json` vs `.png` in the URI tells the sidecar from the image.
- modify: `tests/evidence/test_evidence_store.py`: this change makes the parametrized row `(b"{}", EvidenceKind.image_chip, "json", {}, ValueError)` (about line 108) FAIL. Replace that row with `(b"{}", EvidenceKind.track, "json", {}, ValueError)`, which keeps the kind/ext-mismatch coverage. This is a second file outside "one line in store.py"; the implementer must run the whole `uv run pytest`, not only the T10 tests. T09 spec text (lines 62, 99, 243) is superseded by this change; the implementer notes it under Deviations, nobody edits the T09 spec.
- not touched: `pyproject.toml`, `uv.lock`, `config.py`, `src/seclayer/evidence/__init__.py`. Do NOT re-export `copernicus` from `evidence/__init__.py` (`python -m seclayer.evidence.copernicus` would print a runpy `RuntimeWarning`). Callers import `from seclayer.evidence.copernicus import fetch_chips`.
- Depends on committed T01/T09 code: `seclayer.config` (`Settings`, `get_settings`; `Settings.cdse_client_id: str | None` and `cdse_client_secret: SecretStr | None`, both with `validation_alias` `CDSE_CLIENT_ID` / `CDSE_CLIENT_SECRET`, no `populate_by_name`; `data_dir`), `seclayer.airfields.MONITORED`, `seclayer.models` (`Evidence`, `EvidenceKind`, `Source`, `utcnow`), `seclayer.evidence.store` (`EvidenceStore.put_png`, `put_json`, `verify`, `open`, `resolve`), `seclayer.evidence.canonical` (`canonical_json_bytes`, `iso_ms`).
- Cache location (derived inside this module; `Settings` unchanged): `<data_dir>/cache/copernicus/{catalog,chips}/`. `data/` is git-ignored.

## Interfaces
```python
from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from seclayer.airfields import MONITORED
from seclayer.config import Settings, get_settings
from seclayer.evidence.canonical import canonical_json_bytes, iso_ms
from seclayer.evidence.store import EvidenceStore
from seclayer.models import Evidence, EvidenceKind, Source, utcnow

log = logging.getLogger("seclayer.evidence.copernicus")

SOURCE_NAME = "copernicus-cdse"     # Evidence.source AND Source.name (consumers join on it)
TOKEN_URL   = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
CATALOG_URL = "https://sh.dataspace.copernicus.eu/api/v1/catalog/1.0.0/search"
PROCESS_URL = "https://sh.dataspace.copernicus.eu/api/v1/process"
CHIP_SIZE_M = 5120          # box edge, metres
CHIP_PX     = 512           # output width = height, so about 10 m per pixel (native S2 pixel)
TOKEN_SKEW_S = 60           # refresh this many seconds before expiry
CATALOG_TTL_S = 6 * 3600    # reuse an "incomplete" catalog answer for this long
CATALOG_COMPLETE_AFTER = timedelta(days=7)

BBox = tuple[float, float, float, float]        # (west, south, east, north), degrees, WGS84

class Product(StrEnum):
    s2_l2a = "sentinel-2-l2a"                    # phase 2 adds s1_grd = "sentinel-1-grd"

class Role(StrEnum):
    best = "best"                                # phase 2 adds before / after

class CopernicusError(Exception): ...            # internal; never escapes fetch_chips
class AuthError(CopernicusError): ...            # token endpoint failed, or 401 after one refresh
class MissingCredentials(AuthError): ...         # raised only when a network call is actually needed
class ApiError(CopernicusError): ...             # non-2xx after retries, timeout, bad payload
class BudgetExceeded(ApiError): ...              # total_budget_s used up

@dataclass(frozen=True)
class Scene:
    id: str                           # catalog feature id, e.g. "S2A_MSIL2A_20250924T102041_..._.SAFE"
    product: Product
    time: datetime                    # properties.datetime, tz-aware UTC (becomes Evidence.captured_at)
    cloud_cover: float | None         # eo:cloud_cover, percent, tile-wide
    platform: str | None              # "sentinel-2a", ...

@dataclass(frozen=True)
class SelectionPolicy:
    s2_window_days: float = 5.0       # N: scenes within event_time +/- N days (edges inclusive)
    cloud_good: float = 25.0          # percent; bucket 0
    cloud_max: float = 60.0           # percent; above this a scene is rejected

@dataclass(frozen=True)
class ChipConfig:                      # owned by the client; fetch_chips has no config parameter
    size_m: int = CHIP_SIZE_M
    px: int = CHIP_PX
    policy: SelectionPolicy = field(default_factory=SelectionPolicy)
    total_budget_s: float = 120.0     # wall-clock cap for one fetch_chips call; exhausted means elapsed >= total
    http_timeout_s: float = 60.0      # catalog and token; the Process call uses 2x; every call is capped by the remaining budget

@dataclass(frozen=True)
class Chip:
    scene: Scene
    role: Role
    bbox: BBox
    gap_hours: float                  # scene.time - event time in hours, 2 decimals; negative = before the event
    image: Evidence                   # kind image_chip, ext png, source "copernicus-cdse", captured_at = scene.time
    sidecar: Evidence                 # kind image_chip, ext json (see Sidecar), same source and captured_at
    retrieved_at: datetime            # when CDSE was queried for this chip (from the chip cache meta; stable across re-runs)
    cache_hit: bool                   # True if the PNG came from the disk cache

def bbox_around(lat: float, lon: float, size_m: int = CHIP_SIZE_M) -> BBox:
    """Square box centred on (lat, lon). dlat = (size_m/2)/111_320; dlon = dlat / cos(radians(lat)); each bound rounded to 5 decimals.
    bbox_around(55.6179, 12.656) == (12.61528, 55.5949, 12.69672, 55.6409) (the verified request box). ValueError if abs(lat) > 80."""

def select_scene(scenes: Sequence[Scene], event_time: datetime, policy: SelectionPolicy = SelectionPolicy()) -> Scene | None:
    """Pure. Rules in Behaviour 3. None if nothing qualifies."""

class CopernicusClient:
    def __init__(self, client_id: str | None, client_secret: str | None, *, http: httpx.Client | None = None,
                 cache_dir: Path | None = None, refresh: bool = False,
                 clock: Callable[[], datetime] | None = None, sleep: Callable[[float], None] | None = None,
                 config: ChipConfig = ChipConfig()) -> None:
        """Empty/None credentials are allowed: the client then serves only from the disk cache.
        http (default a new httpx.Client), clock (default utcnow) and sleep (default time.sleep) are injectable.
        cache_dir None = no disk cache. refresh=True ignores existing cache entries and overwrites them.
        The secret is kept in a private attribute; __repr__ omits it. An injected `http` is not closed by close()."""
    @classmethod
    def from_settings(cls, settings: Settings | None = None, **kw: Any) -> "CopernicusClient":
        """ALWAYS returns a client (never None). Credentials from settings (cdse_client_id, cdse_client_secret.get_secret_value());
        cache_dir = settings.data_dir / "cache" / "copernicus"."""
    def __enter__(self) -> "CopernicusClient": ...
    def __exit__(self, *exc: object) -> None: ...      # close()
    def close(self) -> None: ...
    def get_token(self, deadline: float | None = None) -> str:
        """Behaviour 1. Raises MissingCredentials (no id or secret), AuthError, BudgetExceeded."""
    def search_scenes(self, product: Product, bbox: BBox, start: datetime, end: datetime, *, deadline: float | None = None) -> list[Scene]:
        """Catalog search with disk cache (Behaviour 2). start/end are used as given (fetch_chips snaps them to whole hours)."""
    def render_chip(self, scene: Scene, bbox: BBox, *, deadline: float | None = None) -> tuple[bytes, datetime, bool]:
        """(PNG bytes, retrieved_at, cache_hit). Process API with disk cache (Behaviour 4)."""

def fetch_chips(
    store: EvidenceStore,
    *,
    when: datetime,                              # event time (tz-aware); normally event.time.start
    airfield: str | None = None,                 # ICAO key of MONITORED; or ...
    point: tuple[float, float] | None = None,    # ... (lon, lat); exactly one of the two
    client: CopernicusClient | None = None,      # None = CopernicusClient.from_settings(), closed by fetch_chips when it created it
) -> list[Chip]:
    """Phase 1: zero or one chip (S2). Behaviour 5-7. Never raises for network, auth, API or no-scene problems."""

def chips_to_evidence(chips: Sequence[Chip]) -> list[Evidence]:
    """[chip1.image, chip1.sidecar, chip2.image, chip2.sidecar, ...], ready for number_evidence()."""

def copernicus_source(chips: Sequence[Chip]) -> Source | None:
    """Source(name=SOURCE_NAME, license="Copernicus Sentinel data (free, full and open)", retrieved_at=max(c.retrieved_at)). None if no chips."""

def main(argv: Sequence[str] | None = None) -> int: ...      # CLI, Behaviour 9
```

### Request bodies (shapes verified on 28 Nov 2026)
Catalog:
```json
{"collections": ["sentinel-2-l2a"], "bbox": [12.61528, 55.5949, 12.69672, 55.6409],
 "datetime": "2025-09-17T19:00:00Z/2025-09-27T19:00:00Z", "limit": 50}
```
Process, Sentinel-2 L2A (header `Accept: image/png`, `Authorization: Bearer <token>`):
```json
{"input": {"bounds": {"bbox": [12.61528, 55.5949, 12.69672, 55.6409],
                      "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
           "data": [{"type": "sentinel-2-l2a",
                     "dataFilter": {"timeRange": {"from": "2025-09-24T10:24:43Z", "to": "2025-09-24T10:26:44Z"}}}]},
 "output": {"width": 512, "height": 512, "responses": [{"identifier": "default", "format": {"type": "image/png"}}]},
 "evalscript": "<S2_TRUECOLOR>"}
```
`timeRange`: `from = floor(scene.time - 60 s)`, `to = ceil(scene.time + 60 s)`, whole seconds, so the scene time is always inside (the example scene time is 10:25:43.342).

S2 evalscript (module constant `S2_TRUECOLOR`, id `s2_truecolor@1` goes into the sidecar; verified):
```js
//VERSION=3
function setup(){return{input:[{bands:["B04","B03","B02","dataMask"]}],output:{bands:4,sampleType:"AUTO"}};}
function evaluatePixel(s){const g=2.5;return [g*s.B04,g*s.B03,g*s.B02,s.dataMask];}
```

## Behaviour

### 1. Token cache
1. `get_token()`: if a cached token exists and `clock() < expires_at`, return it (no HTTP). Else if the id or the secret is empty: raise `MissingCredentials`. Else `POST TOKEN_URL`, form `grant_type=client_credentials&client_id=...&client_secret=...`, timeout `min(30, remaining budget)`.
2. `expires_at = clock() + timedelta(seconds=expires_in - TOKEN_SKEW_S)` (verified `expires_in = 1800`, so cached until 1740 s). Missing `expires_in`: assume 300.
3. In memory only, guarded by a `threading.Lock`. The token and secret are never written to disk, never logged (not even at DEBUG; the token POST body is never logged) and never put in an exception message (log the status code only). `httpx` logs request lines at INFO; that is acceptable because the form body is not part of them.
4. Non-200: one retry on 5xx, 429 or a transport error (after `sleep(1)`), then `AuthError`.
5. A 401 from the catalog or Process API: drop the cached token **only if it still equals the token that failed** (another thread may already have refreshed it), fetch a token, retry that call once; a second 401 raises `AuthError`.

### 2. Scene search (`search_scenes`; the window is computed by `fetch_chips`)
1. `fetch_chips` computes `N = policy.s2_window_days` (5), `start = floor_hour(when - N d)`, `end = ceil_hour(when + N d)` (UTC whole hours; this makes events a few seconds apart at one airfield share a cache entry). It passes them to `search_scenes`; `select_scene` later applies the exact `when +/- N d` bounds.
   - Why 5 days: at 55 N the two satellites give a scene every 2-3 days (4 scenes in 7 days at EKCH, verified); the window must be wide enough to find a clear one in autumn.
2. `POST CATALOG_URL` with the body above (`limit: 50`). If the answer has a `next` link: log **WARNING** `"catalog returned a next page; scenes beyond the first 50 ignored"`.
3. Map features to `Scene` (id, `properties.datetime` as UTC, `eo:cloud_cover`, `platform`). Drop features without id or datetime (log DEBUG).
4. Disk cache `catalog/<sha256(product|bbox 5dp|start|end)>.json` = `{"fetched_at", "complete", "scenes": [...]}`. `complete` is decided **at fetch time**: `fetched_at >= end + 7 days` (the archive is final; a search made while the window was recent or in the future is never "complete", even if read much later). A cached entry is used if `complete` is true, or `clock() - fetched_at < 6 h`; else re-queried and rewritten. An empty `scenes` list follows the same rule. `refresh=True` skips reading.
5. Cache read happens before any token request, so a warm cache needs no credentials and no network.

### 3. Scene choice rule (`select_scene`)
Candidates: scenes with `event_time - N d <= time <= event_time + N d`, `N = policy.s2_window_days` (5, inclusive edges; one second outside is out). Reject `cloud_cover is None` or `cloud_cover > cloud_max` (60). Sort the rest by
`(bucket, is_after, cloud_cover, abs(time - event_time))`,
`bucket = 0 if cloud_cover <= cloud_good (25) else 1`, `is_after = time > event_time`; the first wins. In words: a reasonably clear scene beats a hazy one; among equals a scene before the event beats one after (the "before" picture is what the airfield normally looks like, "after" may show aftermath); then the least cloud; then the closest in time. The role is `best` (not "nearest": a clear scene 4 days before can beat a hazier one 1 hour after, on purpose). Pitch wording: "best clear pass near the event".
Example, event EKCH 2025-09-22T19:00Z: the 22 Sep scene (88 %) is rejected; 20 Sep (51 %, before) is bucket 1; 24 Sep (5.47 %, after) and 25 Sep (29.75 %, bucket 1) follow; the winner is **24 Sep 10:25 UTC, 5.47 %**.

### 4. Chip rendering (`render_chip`)
1. Build the Process request body (the shape above) for the scene. Chip key `K = sha256(canonical_json_bytes({"product": ..., "scene_id": ..., "request": body}))`. The body already contains bbox, pixel size, the evalscript text and the time padding, so editing the evalscript or any parameter changes the key and old chips are never served for a new rendering.
2. Files `chips/<K>.png` and `chips/<K>.json` (meta: `retrieved_at`, `processing_units` from the `x-processingunits-spent` header if present). If both exist, the PNG starts with the 8-byte PNG signature and `refresh` is False: cache hit, no HTTP, no token. A corrupt or half-written pair is ignored and re-fetched.
3. Otherwise check the budget, then `POST PROCESS_URL`, timeout `min(2 * http_timeout_s, remaining)`, body as above.
4. Require status 200, `Content-Type` starting `image/png` and the PNG signature, else `ApiError`.
5. Cache writes: PNG first, JSON last (the "complete" marker); each through a tmp file with a unique name (`.<K>.<uuid4 hex[:8]>.tmp`) and `os.replace`; tmp unlinked in `finally`. Cache write errors: log WARNING and continue uncached.
6. Retry helper (shared with the token and catalog calls): 429, 5xx or `httpx.TransportError`: one retry after `sleep(delay)`, `delay = min(parsed Retry-After, 10)`. `Retry-After` is parsed with `float()` in a try/except (an HTTP date or garbage falls back to 1). Other 4xx (not 401/429): no retry, `ApiError` with the status and the first 200 characters of the response text.
7. Log `x-processingunits-spent` at DEBUG. Expected spend: 1 request and 1.0 PU per chip (verified) against 10,000 requests and 10,000 PU a month.

### 5. `fetch_chips`
1. **Validate first, outside the try/except of step 7**: exactly one of `airfield` and `point` else `ValueError`; `when` naive else `ValueError`; unknown airfield key: catch `KeyError` from `MONITORED[...]` and raise `ValueError`; resolve `(lat, lon)` (from `MONITORED[airfield]` or `point = (lon, lat)`) and compute `bbox = bbox_around(lat, lon, config.size_m)` here too, so its `ValueError` (abs(lat) > 80) is also raised, not swallowed. Programming errors are never swallowed.
2. `deadline = time.monotonic() + config.total_budget_s`.
3. Window and search (Behaviour 2), `select_scene` (Behaviour 3). None: log and return `[]`.
4. `png, retrieved_at, cache_hit = client.render_chip(scene, bbox, deadline=deadline)`.
5. Store: `image = store.put_png(png, source=SOURCE_NAME, captured_at=scene.time, evidence_id="ev1")`; `sidecar = store.put_json(meta, kind=EvidenceKind.image_chip, source=SOURCE_NAME, captured_at=scene.time, evidence_id="ev2")`. `captured_at` is the scene's own time, never the fetch time or the event time. The sidecar has kind `image_chip` and ext `json` (needs the one-line T09 change in Files); the URI extension tells it apart from the picture.
6. Evidence ids are provisional ("ev1", "ev2"); the caller renumbers the whole event with `number_evidence(...)`; files are untouched by renumbering.
7. Sidecar bytes are deterministic: `retrieved_at` is read from the chip cache meta (the first fetch), not from `clock()`, so a re-run gives identical bytes and a single file. With `cache_dir=None` (no cache) it is `clock()` at fetch time.
8. If `fetch_chips` created the client, it closes it in `finally`.

### 6. Caller integration (implemented in the detector/backtest tasks)
```python
chips = fetch_chips(store, when=ev_start, airfield="EKCH")             # before EventStore.append
evidence = number_evidence([track_ev, *chips_to_evidence(chips)])      # ev1 track, ev2 picture, ev3 sidecar
sources = [adsb_source, *filter(None, [copernicus_source(chips)])]
```
Recommended wording for a summary: neutral ("Sentinel-2 context image of EKCH, scene 2025-09-24 10:25 UTC, 5 % tile cloud"), never "confirmed".

### 7. Graceful degradation
The pipeline of steps 2-5 runs inside `try/except (CopernicusError, httpx.HTTPError, OSError, ValueError)` (the `ValueError` covers `store.put_*` rejecting a non-PNG; argument validation already happened in step 1). Before each HTTP call (token, catalog, Process) check the budget: `BudgetExceeded` if `time.monotonic() - start >= total_budget_s` (so `total_budget_s=0` is deterministic), and pass `timeout=min(configured, remaining)` to the call. Log lines (logger `seclayer.evidence.copernicus`, one per failure, no secrets):
- `MissingCredentials` on a cache miss: WARNING `"CDSE credentials not set (CDSE_CLIENT_ID/CDSE_CLIENT_SECRET) and no cached imagery; skipping"`. With a warm cache there is no warning and the chip is returned.
- no scene: INFO `"no usable sentinel-2-l2a scene for <airfield|lon,lat> within +/-<N> d of <time>; scenes seen=<n>, best cloud=<x>"`;
- budget: WARNING `"chip budget of <n> s exhausted"`;
- other failures: WARNING `"sentinel-2-l2a chip skipped: <ExceptionClass>: <status or short reason>"`.
A caller only checks `if chips:`.

### 8. Sidecar JSON (kind `image_chip`, ext `json`, via `canonical_json_bytes`)
```json
{
  "schema": "copernicus_chip@1",
  "image_sha256": "<sha256 of the PNG>",
  "product": "sentinel-2-l2a",
  "scene_id": "S2A_MSIL2A_20250924T102041_N0511_R065_T33UUB_20250924T160513.SAFE",
  "platform": "sentinel-2a",
  "scene_time": "2025-09-24T10:25:43.342Z",
  "cloud_cover_pct": 5.47,
  "cloud_cover_scope": "tile",
  "role": "best",
  "event_time": "2025-09-22T19:00:00.000Z",
  "gap_hours": 39.43,
  "airfield": "EKCH",
  "point": [12.656, 55.6179],
  "bbox": [12.61528, 55.5949, 12.69672, 55.6409],
  "bbox_size_m": 5120,
  "width": 512, "height": 512, "nominal_resolution_m": 10, "crs": "EPSG:4326",
  "rendering": "s2_truecolor@1",
  "retrieved_at": "2026-11-28T00:30:12.000Z",
  "attribution": "Contains modified Copernicus Sentinel data 2025, processed via the Copernicus Data Space Ecosystem.",
  "caveat": "Context imagery from the scene time above, not from the event time. It does not show or prove the event. Cloud cover is for the whole tile, not this chip; near a tile overlap the chip can mix two tiles."
}
```
`airfield` is `null` for a point; times use `iso_ms`; the `attribution` year is the scene year.

### 9. CLI (phase 1)
`python -m seclayer.evidence.copernicus --airfield EKCH --time 2025-09-22T19:00Z`
- Args: exactly one of `--airfield ICAO` / `--point LON,LAT`; `--time ISO` (required; must carry a zone or `Z`; `datetime.fromisoformat`; a naive time is a usage error).
- Builds `EvidenceStore.from_settings()` and `CopernicusClient.from_settings()`; logging configured from `get_settings().log_level` and sent to **stderr** (stdout carries only the JSON).
- Prints one JSON object to stdout: `{"chips": [{"product", "scene_id", "scene_time", "cloud_cover_pct", "role", "gap_hours", "image_uri", "image_path", "sidecar_uri", "cache_hit"}]}`.
- Exit codes: 0 at least one chip; 1 no chip (reason in the log on stderr); 2 usage error (unknown airfield, bad or naive time, both/neither location).

## Data examples
Input: `fetch_chips(store, when=datetime(2025,9,22,19,0,tzinfo=UTC), airfield="EKCH")`; catalog answer = the 4 verified scenes.
Output: one `Chip`: `scene.id = "S2A_MSIL2A_20250924T102041_N0511_R065_T33UUB_20250924T160513.SAFE"`, `role = best`, `gap_hours = 39.43`, `image = Evidence(id="ev1", kind="image_chip", uri="evidence:sha256/<hex>.png", sha256="<hex>", source="copernicus-cdse", captured_at=2025-09-24T10:25:43.342Z)`, `sidecar = Evidence(id="ev2", kind="image_chip", uri="evidence:sha256/<hex2>.json", ..., captured_at=2025-09-24T10:25:43.342Z)`. The second call with the same arguments, even with no credentials set and no network, makes 0 HTTP requests (the 2025 window ended more than 7 days before it was fetched, so the catalog entry is `complete`; the chip is cached; no token is requested) and returns identical hashes. Pitch line: "best clear Sentinel-2 pass near the closure: 24 Sep 10:25 UTC, 5 % tile cloud, 1.6 days after the closure start; context, not proof".

## Errors and edge cases
- Cache-first order: catalog cached and chip cached means no token request and no credentials needed.
- Event time in the future or "now" (live events): the window end is in the future, so the catalog entry is incomplete and uses the 6 h TTL; a scene that does not exist yet is simply absent.
- An empty search is "no scene", not an error.
- `bbox_around` raises `ValueError` for `abs(lat) > 80` (Europe first; this is the single bound; it is raised in the validation of Behaviour 5.1, before the try block); the antimeridian is out of scope.
- S2 scene with `eo:cloud_cover` missing: rejected. A chip can still contain cloud or no-data (alpha 0 at a tile edge); nothing more is done.
- Disk errors writing the cache: WARNING, continue uncached.
- `store.put_png` raising `ValueError` (not a PNG, over 20 MB): treated as an API failure, chip skipped.
- Secrets: `CopernicusClient.__repr__`, log lines (including DEBUG and the `httpx` logger), and exception messages never contain the client secret or the token. A test asserts this.
- Thread safety: only the token cache is locked; cache files are written atomically with unique tmp names, so concurrent writers of one key are harmless.

## Tests
`tests/evidence/test_copernicus.py`, about 14 functions for phase 1.

**Isolation (required, so the suite can never use the real credentials in `.env` or reach CDSE):**
- an autouse fixture: `monkeypatch.delenv` of `CDSE_CLIENT_ID`, `CDSE_CLIENT_SECRET` and every `SECLAYER_*` variable; `monkeypatch.chdir(tmp_path)` (so no repo `.env` is found); `get_settings.cache_clear()` before and after (`get_settings` is `lru_cache`d); the tests use constant fake credentials (`"test-id"`, `"test-secret-xyz"`) and a fake token string;
- `Settings` in tests is built as `Settings(_env_file=None)` (missing credentials) or `Settings(_env_file=None, CDSE_CLIENT_ID="test-id", CDSE_CLIENT_SECRET="test-secret-xyz")` (the alias names; `cdse_client_id=...` would be ignored and would fall back to `.env`);
- every test runs inside `respx.mock(assert_all_mocked=True, assert_all_called=False)` (a fixture yielding the router; `assert_all_called=False` because cache-hit tests never call the token route). Any unmocked request fails the test, so "no real CDSE request" is a property of the suite;
- the client gets a fake `clock` and a recording `sleep`; `EvidenceStore(tmp_path / "evidence")`; `cache_dir=tmp_path / "cache"`; PNG fixture = the 8 signature bytes + 64 filler bytes; catalog fixture = the 4 verified S2 features (id, datetime, cloud, platform).

Tests (P2 = phase 2 only, skip in phase 1):
1. `test_bbox_around`: EKCH gives `(12.61528, 55.5949, 12.69672, 55.6409)`; east-west and north-south extents are both 5120 m within 1 %; `abs(lat) > 80` raises.
2. `test_select_scene_s2`: the EKCH example returns the 24 Sep scene and never the 88 % one; only scenes over 60 % cloud, or at exactly event + 5 d + 1 s, give `None`; a scene at exactly +5 d is accepted; a before scene at 10 % beats an after scene at 2 % (both <= 25); a before scene at 40 % loses to an after scene at 2 % (bucket); a before scene 4 d away at 24 % beats an after scene 1 h away at 2 %.
3. `test_token_cache`: two `get_token()` calls make one request; clock +1739 s still cached, +1741 s a second request; a Process 401 followed by 200 refreshes the token (token route called twice) and returns the chip; a stale 401 does not drop a token that was already replaced.
4. `test_search_scenes`: request body has `collections`, `bbox`, `datetime` snapped to whole hours (`when -/+ 5 d`, floor/ceil), `limit 50`, a `Bearer` header; 4 features parse to 4 `Scene` objects with the verified ids, times (ms kept) and clouds; an answer with `next` logs the WARNING.
5. `test_process_request_body`: the captured body has `bbox`, the EPSG:4326 crs URL, `timeRange` with floor/ceil (scene 10:25:43.342 gives `10:24:43Z`..`10:26:44Z`), `width = height = 512`, `Accept: image/png`, `Bearer`, evalscript containing `B04`; parametrized with an S1 row (`VV`, `orthorectify`, `SIGMA0_ELLIPSOID`, `polarization "DV"`, +/-90 s): **P2**.
6. `test_fetch_chips_happy_path`: 1 chip; `image.kind == image_chip`, `source == "copernicus-cdse"`, `captured_at == scene.time`; `store.verify` true for image and sidecar; sidecar JSON has `scene_id`, `cloud_cover_pct 5.47`, `cloud_cover_scope "tile"`, `role "best"`, `gap_hours 39.43`, `image_sha256 == image.sha256`, `caveat`; image uri ends `.png`, sidecar uri ends `.json`; `chips_to_evidence` order; `copernicus_source` has `name == "copernicus-cdse"`.
7. `test_disk_cache`: rerun makes no extra token, catalog or Process calls (`call_count` unchanged), identical `sha256`s, `cache_hit True`; catalog entry fetched while the window was recent is re-queried after 6 h and also when read 8 days later; an entry fetched after `end + 7 d` is never re-queried; a truncated cached PNG is refetched and rewritten; `refresh=True` re-queries; a changed evalscript constant (monkeypatch) changes the chip key.
8. `test_api_errors_degrade` (parametrized): token 401, token 500, catalog 500, catalog 401 twice, Process 500, Process 400, Process 200 `text/html`, Process 200 non-PNG body, `httpx.ConnectTimeout` on Process, `total_budget_s=0`, empty catalog (no scene): each gives `[]`, no exception, the right log line (budget: `"chip budget of 0 s exhausted"`; no scene: INFO "no usable"), and no file in the evidence store.
9. `test_retry_after`: Process 429 with `Retry-After: 2` then 200: `sleep` recorded `[2]`, one chip; with `Retry-After: Wed, 21 Oct 2026 07:28:00 GMT` the recorded sleep is `[1]`.
10. `test_secrets_not_leaked`: with `caplog.set_level(logging.DEBUG)` on the root logger, after a failing and a succeeding run, `caplog.text`, `repr(client)` and `str(exc)` contain neither the secret, the token nor the token POST body.
11. `test_credentials_and_arguments`: `from_settings(Settings(_env_file=None))` returns a client (not None); cold cache with no credentials gives `[]`, the WARNING and zero HTTP calls; **warm cache with no credentials** (warmed by a first run with credentials) returns the chip with zero HTTP calls and no warning; `fetch_chips` with neither/both of `airfield`/`point`, a naive `when`, or `airfield="XXXX"` each raise `ValueError`.
12. `test_cli`: with `monkeypatch.chdir(tmp_path)`, `setenv` of `SECLAYER_DATA_DIR`, `CDSE_CLIENT_ID`, `CDSE_CLIENT_SECRET`, and `get_settings.cache_clear()` before and after: `main(["--airfield","EKCH","--time","2025-09-22T19:00Z"])` returns 0 and prints JSON with `chips[0].scene_id`, `cloud_cover_pct 5.47` and an existing `image_path`; stdout contains only the JSON (logs on stderr); an empty catalog returns 1; unknown airfield, naive `--time`, and both `--airfield` and `--point` return 2.
13. `test_image_chip_allows_json_sidecar`: `store.put_json(obj, kind=EvidenceKind.image_chip, ...)` succeeds and `store.verify` is true; `store.put_bytes(b"{}", kind=EvidenceKind.track, ext="json", ...)` still raises `ValueError`.
14. `test_select_s1_and_pair`: **P2**. S1 key `(is_after, abs gap)` with the S1 filters; `select_pair`.
15. `test_products_pair_and_partial_failure`: **P2**. S2+S1 with `pair=True` give chips in the order s2-before, s2-after, s1-before, s1-after (existing ones); S2 Process 500 with S1 OK keeps the S1 chip.

Also run the whole suite: `uv run pytest` must stay green, because of the changed T09 test row.

## Out of scope
- Any claim that imagery shows, confirms or detects a drone, balloon or aircraft; no object or change detection, no image analysis (Pillow is not a dependency).
- Chip-level cloud estimation (for example from the `SCL` band); only the tile-wide `eo:cloud_cover` is recorded. A known limit.
- Sentinel-2 L1C, other bands, indices, composites; downloading full scenes (S3/OData/STAC); `sentinelhub`, `openeo`.
- Rendering or serving chips over REST/MCP (T11/T12 read them through T09 `open`); wiring `fetch_chips` into detectors or the backtest (those tasks use Behaviour 6).
- A global quota counter or rate limiter.
- **Phase 2 (own task later):** Sentinel-1 GRD, before/after pair mode, CLI flags `--product --pair --days --max-cloud --refresh --out`, tests 14-15 and the S1 row of test 5.

### Phase 2 sketch (kept so that nothing verified is lost)
- `Product.s1_grd = "sentinel-1-grd"`; `Role.before/after`; `Scene` gains `instrument_mode: str | None` and `polarizations: tuple[str, ...]` (compare as a sorted tuple, so `["VH","VV"]` also maps to `DV`; skip scenes that are not `IW`/`GRD` with `("VH","VV")` or `("VV",)`). Window N = 3 days for S1.
- S1 rule: no cloud term, key `(is_after, abs gap)`; pair mode applies the product's key separately to the `time <= event` and `time > event` subsets and returns up to two chips per product.
- S1 Process data block (verified): `[{"type": "sentinel-1-grd", "dataFilter": {"timeRange": {"from": "<t-90s>", "to": "<t+90s>"}, "acquisitionMode": "IW", "polarization": "DV", "resolution": "HIGH"}, "processing": {"orthorectify": true, "backCoeff": "SIGMA0_ELLIPSOID", "demInstance": "COPERNICUS_30"}}]`; `polarization` is `"SV"` for `("VV",)`.
- S1 evalscript (verified, id `s1_vv_db@1`): `//VERSION=3 function setup(){return{input:[{bands:["VV","dataMask"]}],output:{bands:2,sampleType:"AUTO"}};} function toDb(x){return 10*Math.log(Math.max(x,1e-6))/Math.LN10;} function evaluatePixel(s){const v=Math.min(1,Math.max(0,(toDb(s.VV)+25)/30));return [v,s.dataMask];}` (VV in dB, -25..+5 dB stretched to 0..1, grey plus alpha).
- Phase 2 sidecar has `cloud_cover_pct: null` and the role `before`/`after`.

## Open questions
1. Licence wording `"Copernicus Sentinel data (free, full and open)"` and the attribution sentence are not checked against the CDSE legal notice; check before the pitch.
2. Thresholds (N = 5 d, cloud 25 %/60 %, prefer-before) are judgement calls from one airfield; all in `SelectionPolicy`, revisit with the four backtest closures.
3. The 5.12 km box (whole of Kastrup at native 10 m); say if another size is wanted.
4. Interface is synchronous; asyncio callers use `asyncio.to_thread`.

## Review
Verdict: CHANGES

Checked and correct (no action): Process API bodies and evalscripts (S2 true colour B04/B03/B02, gain 2.5, `dataMask` alpha; S1 VV in dB with `orthorectify`, `SIGMA0_ELLIPSOID`, `COPERNICUS_30`, `IW`, `HIGH`, `DV`/`SV`; collection ids; `responses[].identifier`), token expiry arithmetic (1800 - 60 gives the 1739/1741 test points), `bbox_around` worked example (dlon = 0.040722, matches the verified box), `gap_hours = 39.43` and "1.6 days", `put_png` / `put_json` keyword signatures against the committed `store.py`, evidence ids vs the `Evidence.id` pattern.

Issues, ranked by severity:

1. **Orchestrator decision 1 is not in the spec, and the change breaks an existing T09 test.** Replace `coverage` with `EvidenceKind.image_chip` (ext `json`) in: the `Chip.sidecar` comment, Behaviour 5.3, the Behaviour 8 heading, Data examples, Out of scope/Open question 1 (delete it, it is decided), and the tests. Files must say: `modify: src/seclayer/evidence/store.py`, exactly one line, `EvidenceKind.image_chip: frozenset({"png"})` becomes `frozenset({"png", "json"})`. Also required: `tests/evidence/test_evidence_store.py` line 108, the parametrized row `(b"{}", EvidenceKind.image_chip, "json", {}, ValueError)`, will FAIL after that change. List this test file as a second `modify` (replace the row with `(b"{}", EvidenceKind.track, "json", {}, ValueError)`, which keeps the kind/ext-mismatch coverage), and tell the orchestrator it is outside "one line in store.py". Add to `test_copernicus.py`: `test_image_chip_allows_json_sidecar` (`put_json(..., kind=image_chip)` succeeds and `store.verify` is True; `put_bytes(b"{}", kind=track, ext="json")` still raises). Optional: note in T09 spec lines 62, 99 and 243 that they are superseded.
2. **Permanent catalog cache can freeze a stale answer.** Behaviour 2.4 uses `end <= clock() - 7 d`. A search made while the window was recent (or still in the future) and cached with the 6 h TTL becomes "permanent" once the clock passes `end + 7 d`, although it was fetched before late scenes were ingested. Fix: permanent only if `fetched_at >= end + 7 d` (decide at fetch time, store `"complete": true` in the cache JSON); otherwise the 6 h TTL. Adjust `test_catalog_cache_ttl` to cover "fetched early, read 8 days later: re-queried".
3. **The credential tests will not work as written, and could pick up the real credentials in `.env`.** `Settings.cdse_client_id` has `validation_alias="CDSE_CLIENT_ID"` and no `populate_by_name`; I ran it: `Settings(cdse_client_id=None)` ignores the kwarg and reads the repo's `.env`, which holds real CDSE credentials, so `from_settings` would NOT return None. Fix the spec: use `monkeypatch.delenv("CDSE_CLIENT_ID"/"CDSE_CLIENT_SECRET")` plus `Settings(_env_file=None)` for the missing case, and `Settings(_env_file=None, CDSE_CLIENT_ID="id", CDSE_CLIENT_SECRET="s")` (alias names) for the happy case. The CLI test must `monkeypatch.chdir(tmp_path)`, `setenv` the three variables, and call `get_settings.cache_clear()` before and after (it is `lru_cache`d). Add an autouse fixture that scrubs `CDSE_*` and sets a fake secret, and say that every test runs inside `respx.mock(assert_all_mocked=True, assert_all_called=False)` (default `assert_all_called=True` fails the cache-hit tests, where the token route is never called). That makes "no real CDSE request" a property of the suite.
4. **Interfaces do not hold together or match what the behaviour needs.**
   - `copernicus_source` needs `retrieved_at` but `Chip` has no such field (`Evidence` has only `captured_at`). Add `Chip.retrieved_at: datetime` (from the chip cache meta).
   - Behaviour 3 filters S1 on `instrument_mode IW` and `product_type GRD`, but `Scene` carries neither. Add `instrument_mode: str | None` (or filter inside `search_scenes` and say so). Compare polarizations as a sorted tuple or set, so `["VH","VV"]` also maps to `DV`.
   - `--refresh` has no parameter anywhere. Add `refresh: bool = False` to `CopernicusClient.__init__`.
   - Two `ChipConfig` instances (client and `fetch_chips`) conflict: `bbox_around` uses `config.size_m` from one, `render_chip` uses `px` from the other. Keep one: the client owns it and `fetch_chips` has no `config` parameter, or `render_chip(scene, bbox, px)` takes it explicitly.
   - Behaviour 2.1 says `search_scenes` computes the window from the event time, but its signature takes `start, end`. State that `fetch_chips` computes the window.
   - Add the missing imports to the code block (`EvidenceKind`, `utcnow`, `MONITORED`, `canonical_json_bytes`, `iso_ms`, `threading`, `hashlib`). Use `collections.abc.Callable, Sequence` (as `store.py` does). Type `**kw: Any`. Give `CopernicusClient` `__enter__/__exit__` and say `fetch_chips` closes a client it created itself (today it leaks an `httpx.Client`).
   - `Source.name` should equal `SOURCE_NAME` (`"copernicus-cdse"`); the Contract example and `testing.py` use the same string for `evidence.source` and `provenance.sources[].name`, and consumers will join on it.
   - Argument validation (`ValueError` for both/neither, naive `when`, unknown airfield; map `KeyError` to `ValueError`) must run BEFORE the `try/except (..., ValueError)` of Behaviour 7, otherwise it is swallowed. Say so.
5. **Scene rule contradicts the role name and the pitch line.** Key `(bucket, is_after, cloud, abs gap)` means a "before" scene 4.9 d away at 24 % beats an "after" scene 1 h away at 2 %, and for S1 a scene at -2.9 d beats one at +1 h. Yet the role is `nearest` and the Data example says "nearest clear Sentinel-2 pass". Pick one: (a) rename the role to `best` and change the pitch wording to "best clear pass within +/-5 d" (keeps the "before = normal state" idea); or (b, recommended) key `(bucket, abs gap, cloud)` for S2 and `abs gap` for S1, with before/after kept only for `select_pair`. The EKCH example still returns 24 Sep. Update `test_select_prefers_before_when_equally_clear` and `test_select_s1_nearest_before` accordingly.
6. **Cache-only operation is blocked without credentials.** `from_settings` returns None without credentials, so a demo laptop with a warm `data/cache` (the backtest) cannot serve cached chips offline, although Behaviour "cache-first, token lazy" allows it. Let `from_settings` return a client with empty credentials; `get_token` raises `AuthError` only when a network call is actually needed (log the WARNING then). Adjust `test_missing_credentials` (cached run returns chips with zero HTTP calls; uncached run returns `[]` and the WARNING).
7. **Tests: 25 functions plus 7 parametrized cases, far above the agreed 12-15.** Consolidate to about 15: (1) bbox_around; (2) select_scene S2 (EKCH example, rejections, window edge +5 d inclusive / +5 d 1 s out, rule from issue 5); (3) select S1 and select_pair; (4) token cache expiry (1739 s cached / 1741 s refetch) plus 401-refresh; (5) search_scenes request body and parse; (6) process request bodies, parametrized S2/S1 (bbox, crs, timeRange +/-60/90 s, 512, `Accept`, `Bearer`, evalscript markers); (7) fetch_chips happy path S2 (sidecar fields, `store.verify` both, `chips_to_evidence`, `copernicus_source`); (8) disk cache: zero extra calls on rerun, identical sha256, catalog TTL/permanence (issue 2), corrupt PNG refetched; (9) api_errors parametrized (token failure, catalog 500, catalog 401 x2, Process 500/400/html/non-PNG/ConnectTimeout, budget, no scene); (10) 429 with `Retry-After: 2` records `[2]`; (11) both products plus pair ordering plus one product failing keeps the other; (12) secrets not leaked; (13) credentials and argument errors; (14) CLI (exit 0 with JSON, exit 1 empty, exit 2 usage); (15) `image_chip` allows json (issue 1). Drop the rest or fold them in as assertions.
8. **Budget and logging are inconsistent.** `test_api_errors_degrade` expects a WARNING for an exhausted budget, but Behaviour 7 defines none: add `WARNING "chip budget of <n> s exhausted"` and define exhausted as `elapsed >= total_budget_s` (so `total_budget_s=0` is deterministic). The check is only "before each HTTP call"; a Process call can still block 2 x 60 s plus a retry, so pass `timeout=min(timeout, remaining)` to every call. `test_secrets_not_leaked` must run with `caplog.set_level(logging.DEBUG)` (root) so DEBUG lines and the `httpx` logger are covered; assert the token POST body is not logged.
9. **Cache-key hygiene.** The chip key uses `evalscript_id`, a hand-bumped label; an edit to the evalscript text, S1 polarization, resolution or time padding would silently serve old chips. Hash the canonical Process request body instead (it already contains bbox, size, evalscript text, data filter, scene time), plus the product. The catalog key uses second-precision `start/end`, so live or backtest events at the same airfield a few seconds apart never share an entry; snap `start` down and `end` up to the whole hour (or UTC day) for the request and the key.
10. **Small robustness points.**
    - `Retry-After` may be an HTTP date or garbage: parse with a float try/except, fall back to 1.
    - A 401 refresh should drop the cached token only if it still equals the token that failed (a second thread may already have refreshed).
    - Cache tmp files need unique names (pid or uuid), like `store.py`.
    - `timeRange` formatting: say floor for `from`, ceil for `to` (whole seconds), so the scene time is always inside.
    - Log a WARNING, not DEBUG, if the catalog returns `next` (scenes silently dropped).
    - The catalog can return two tiles for one acquisition near a tile overlap; the Process mosaic then mixes them while the sidecar records one tile's cloud cover. Add one line to the caveat or the known limits.
    - The Edge-case section says lat bound "about 85" but `bbox_around` raises above 80; make them agree.
    - CLI logging must go to stderr (stdout is the JSON).
    - Sidecar `resolution_m: 10` is nominal for an EPSG:4326 box; write `"nominal_resolution_m"`.
11. **Scope and size.** "Roughly 350 lines" is not credible for token cache, catalog cache with TTL, S2+S1, pair mode, budget, retries, sidecar, a 7-flag CLI and `copernicus_source`; expect 500-600. Keep the stated cut order, but mark S1, pair mode and the CLI flags other than `--airfield/--point/--time/--product` explicitly as phase 2 and mark which of the 15 tests belong to them, so an implementer can stop at "S2, nearest, cache, degrade, store, minimal CLI" and still be done inside 2 h.
12. **Minor/leave as is.** Open question 2 (licence wording) can stay open; the attribution sentence matches the standard "Contains modified Copernicus Sentinel data [year]" form. Open questions 3-5 are covered by the orchestrator decisions; shorten them to one line each.

### Round 2
Verdict: APPROVE

Issues 1-12 are resolved. I checked: the `image_chip`+`json` change and the second modified file (Files, interfaces, Behaviour 5, 8, Data example, test 13); `complete` decided at fetch time; one client-owned `ChipConfig`, `Chip.retrieved_at`, `refresh`, `MissingCredentials` and an offline warm cache, validation before the `try`; role `best` with matching pitch wording and test 2; budget WARNING, `elapsed >= total` and capped timeouts; request-body cache key and hour-snapped window; Retry-After fallback, token drop only if unchanged, unique tmp names, floor/ceil `timeRange`, `next` WARNING, lat bound 80, stderr logging, `nominal_resolution_m`. Phase 1 has 13 tests (1-13), and the 400-450 line estimate for S2 + caches + degradation + minimal CLI fits 2 h. The revision broke nothing.

Implementer notes (no further spec round needed):
1. **Correction of my Round 1 issue 3.** I ran it again: `Settings(cdse_client_id=...)` field-name kwargs ARE honoured by this `Settings` (`Settings(cdse_client_id="kw")` gives `"kw"`, `Settings(cdse_client_id=None)` gives None). The alias-name kwargs also work. The spec's Files/test text "`cdse_client_id=...` would be ignored and would fall back to `.env`" is therefore wrong; use either form. The isolation block (delenv, chdir, `_env_file=None`, `cache_clear`) is still required, because `get_settings()` in the CLI reads the repo `.env`, which has real values.
2. Behaviour 5.1 says `config.size_m`, but `fetch_chips` has no `config` parameter: read it from `client.config`. This means the client is built before `bbox_around` runs; the `ValueError` validations still run before the `try`.
3. Behaviour 7 says `time.monotonic() - start >= total_budget_s` while the interfaces pass `deadline`: implement as `time.monotonic() >= deadline` with `deadline = monotonic() + total_budget_s` (same result, `total_budget_s=0` is exhausted at once). Format the log with `{:g}` so the message reads "chip budget of 0 s exhausted" (a float would print "0.0").
4. The token timeout is `min(30, remaining)` in Behaviour 1 but `http_timeout_s` in `ChipConfig`; use `min(http_timeout_s, remaining)` and ignore the 30.
5. The CLI should use the client as a context manager (`with CopernicusClient.from_settings() as c`) and pass it to `fetch_chips`, so it is closed once.
6. The test count is 13 in phase 1; "about 14" in the Tests heading is fine.

## Deviations
- Phase 1 implemented as specified, 13 test functions (24 test cases with parametrization; the budget/empty-catalog and next-page checks are separate small functions). No change to the Contract.
- T09 spec lines 62, 99 and 243 are superseded: `image_chip` now allows ext `json` (one line in `store.py`); the T09 test row was changed to `EvidenceKind.track` + `json`. The T09 spec text was not edited.
- Round 2 implementer notes applied: `client.config` is used for `size_m`; budget is `time.monotonic() >= deadline`, logged with `{:g}`; token timeout is `min(http_timeout_s, remaining)`; the CLI uses the client as a context manager.
- Catalog `next` detection checks top-level `next`, `context.next` and a `links[rel=next]` entry (the exact Sentinel Hub shape is unverified).
- Token, catalog and Process calls share one `_post` helper (budget check, capped timeout, one retry, one 401 refresh). The token endpoint error message carries only the HTTP status.
- `main()` maps argparse `SystemExit` to a return code, so usage errors return 2 instead of exiting.
- Smoke run (real CDSE, EKCH, 2025-09-22T19:00Z): scene 2025-09-24T10:25:43.342Z, 5.47 % tile cloud, PNG 628,898 bytes (same as the spec's verified size), 3 HTTP calls on run 1 and 0 on run 2 (cache hit).
