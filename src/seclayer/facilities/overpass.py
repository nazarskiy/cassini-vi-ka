"""Overpass API client (mirror rotation, backoff, resumable raw cache) and query builders.

Data comes from OpenStreetMap (ODbL). The client is used only by the offline build and the T28b
background ring fetch, never on a request path.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("seclayer.facilities.overpass")

Kind = Literal["hospital", "police", "fire_station"]

MIRRORS = (
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
USER_AGENT = "seclayer-facilities/0.1 (open data build; contact via repository)"
MAXSIZE = 1073741824
COOLDOWN_S = 60.0
RETRY_AFTER_CAP_S = 120.0
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_REMARK_RE = re.compile(r"runtime error|timed out|out of memory", re.I)
_HEADER_RE = re.compile(r"^(\[out:json\]\[timeout:\d+\])")

# (url, ql, timeout_s) -> (status, body) or (status, body, headers); headers are only used for Retry-After.
Transport = Callable[[str, str, float], tuple]


class OverpassError(Exception):
    """All mirrors failed, or the query was rejected."""


class PartialResponse(OverpassError):
    """Attempts exhausted, but the last response carried elements together with a runtime remark.

    ``data`` is the parsed JSON. It is never cached; callers may use it for this run only.
    """

    def __init__(self, message: str, data: dict) -> None:
        super().__init__(message)
        self.data = data


# ---------------------------------------------------------------------------- query builders

_SELECTORS: dict[str, tuple[str, ...]] = {
    "hospital": ('nwr["amenity"="hospital"]',),
    "police": ('nwr["amenity"="police"]',),
    "fire_station": ('nwr["amenity"="fire_station"]',),
    "helipad": ('nwr["aeroway"="helipad"]', 'nwr["emergency"="landing_site"]'),
}


def _selectors(kind: str) -> tuple[str, ...]:
    try:
        return _SELECTORS[kind]
    except KeyError:
        raise ValueError(f"unknown facility kind: {kind!r}") from None


def _body(kind: str, flt: str, timeout_s: int, prefix: str = "") -> str:
    lines = "".join(f"  {s}{flt};\n" for s in _selectors(kind))
    return f"[out:json][timeout:{timeout_s}];\n{prefix}(\n{lines});\nout tags center;\n"


def _area_prefix(area_iso: str) -> str:
    if not re.fullmatch(r"[A-Za-z]{2}", area_iso):
        raise ValueError(f"area_iso must be 2 letters: {area_iso!r}")
    return f'area["ISO3166-1"="{area_iso.upper()}"][admin_level=2]->.a;\n'


def kind_query_area(area_iso: str, kind: Kind, timeout_s: int = 180) -> str:
    return _body(kind, "(area.a)", timeout_s, _area_prefix(area_iso))


def kind_query_around(lat: float, lon: float, radius_m: int, kind: Kind, timeout_s: int = 180) -> str:
    return _body(kind, f"(around:{int(radius_m)},{lat:.5f},{lon:.5f})", timeout_s)


def helipad_query_area(area_iso: str, timeout_s: int = 180) -> str:
    return _body("helipad", "(area.a)", timeout_s, _area_prefix(area_iso))


def helipad_query_around(lat: float, lon: float, radius_m: int, timeout_s: int = 180) -> str:
    return _body("helipad", f"(around:{int(radius_m)},{lat:.5f},{lon:.5f})", timeout_s)


# ---------------------------------------------------------------------------- atomic files

def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via a unique tmp name in the same directory, fsync, os.replace; tmp removed on error."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def sanitise_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", key)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def default_transport(url: str, ql: str, timeout_s: float) -> tuple[int, bytes, dict[str, str]]:
    import httpx

    timeout = httpx.Timeout(connect=15.0, read=timeout_s, write=30.0, pool=15.0)
    with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as c:
        r = c.post(url, data={"data": ql})
    return r.status_code, r.content, {k.lower(): v for k, v in r.headers.items()}


# ---------------------------------------------------------------------------- client

class OverpassClient:
    def __init__(
        self,
        *,
        mirrors: Sequence[str] = MIRRORS,
        transport: Transport | None = None,
        sleep: Callable[[float], None] | None = None,
        cache_dir: Path | None = None,
        timeout_s: float = 180.0,
        max_attempts: int = 6,
        backoff: Sequence[float] = (5, 15, 45, 90, 180),
        jitter: float = 0.2,
        rng: random.Random | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not mirrors:
            raise ValueError("at least one mirror is required")
        self.mirrors = tuple(mirrors)
        self._transport: Transport = transport or default_transport
        self._sleep = sleep or time.sleep
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.timeout_s = timeout_s
        self.max_attempts = max_attempts
        self.backoff = tuple(backoff)
        self.jitter = jitter
        self._rng = rng or random.Random()
        self._mono = monotonic
        self._now = now
        self._start = 0
        self._cool_until: dict[int, float] = {}

    # -- cache
    def _cache_path(self, key: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / f"{sanitise_key(key)}.json"

    def read_cache(self, cache_key: str, ql: str) -> tuple[dict, str] | None:
        """Return (response, fetched_at) when a valid cache entry for this exact query exists."""
        path = self._cache_path(cache_key)
        if not path or not path.exists():
            return None
        try:
            entry = json.loads(path.read_text("utf-8"))
            if entry["query_sha256"] != _sha(ql) or not isinstance(entry["response"], dict):
                return None
            return entry["response"], str(entry["fetched_at"])
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("corrupt cache file %s ignored", path)
            return None

    def _write_cache(self, cache_key: str, ql: str, mirror: str, response: dict, fetched_at: datetime) -> None:
        path = self._cache_path(cache_key)
        if not path:
            return
        entry = {
            "fetched_at": _iso_z(fetched_at),
            "mirror": mirror,
            "query_sha256": _sha(ql),
            "response": response,
        }
        atomic_write_bytes(path, json.dumps(entry, ensure_ascii=False).encode("utf-8"))

    # -- run
    def run(self, ql: str, *, cache_key: str | None = None, refresh: bool = False) -> dict:
        return self.run_with_meta(ql, cache_key=cache_key, refresh=refresh)[0]

    def run_with_meta(self, ql: str, *, cache_key: str | None = None, refresh: bool = False) -> tuple[dict, str]:
        """Like ``run`` but also returns ``fetched_at`` (ISO Z) of the data (cache entry or now)."""
        if cache_key and not refresh:
            hit = self.read_cache(cache_key, ql)
            if hit:
                return hit
        data, mirror, fetched = self._fetch(ql, cache_key or "query")
        if cache_key:
            self._write_cache(cache_key, ql, mirror, data, fetched)
        return data, _iso_z(fetched)

    def _pick(self, i: int) -> int:
        n = len(self.mirrors)
        idx = (self._start + i) % n
        now = self._mono()
        cooling = [self._cool_until.get(j, 0.0) > now for j in range(n)]
        if all(cooling):
            return idx
        for k in range(n):
            j = (idx + k) % n
            if not cooling[j]:
                return j
        return idx

    def _fetch(self, ql: str, label: str) -> tuple[dict, str, datetime]:
        sent = _HEADER_RE.sub(lambda m: f"{m.group(1)}[maxsize:{MAXSIZE}]", ql, count=1)
        n_sleeps = 0
        last = "no attempt"
        partial: dict | None = None
        for i in range(self.max_attempts):
            idx = self._pick(i)
            url = self.mirrors[idx]
            status: int | None = None
            retry_after: float | None = None
            try:
                res = self._transport(url, sent, self.timeout_s)
                status, body = res[0], res[1]
                if len(res) > 2 and res[2]:
                    retry_after = _parse_retry_after({str(k).lower(): v for k, v in res[2].items()}.get("retry-after"))
            except Exception as exc:  # timeouts, resets: a failed attempt
                last = f"{type(exc).__name__}: {exc}"
                log.warning("overpass %s attempt %d on %s failed: %s", label, i, url, last)
            else:
                if status == 200:
                    try:
                        data = json.loads(body)
                        if not isinstance(data, dict):
                            raise ValueError("not an object")
                    except ValueError:
                        last = "200 with invalid JSON"
                        partial = None
                    else:
                        remark = str(data.get("remark") or "")
                        if remark and _REMARK_RE.search(remark):
                            last = f"200 remark: {remark[:120]}"
                            partial = data if data.get("elements") else None
                        else:
                            self._start = idx
                            return data, url, self._now()
                elif status in _RETRYABLE_STATUS:
                    last = f"HTTP {status}"
                    partial = None
                    if status in (429, 504):
                        self._cool_until[idx] = self._mono() + COOLDOWN_S
                else:
                    text = body[:300].decode("utf-8", "replace")
                    raise OverpassError(f"overpass rejected the query for {label} (HTTP {status}): {text}")
            if i + 1 >= self.max_attempts:
                break
            n = len(self.mirrors)
            if status == 429 or (i + 1) % n == 0:
                delay = self._delay(n_sleeps, status, retry_after)
                n_sleeps += 1
                log.info("overpass %s: sleeping %.1fs", label, delay)
                self._sleep(delay)
        if partial is not None:
            raise PartialResponse(f"partial response for {label}: {last}", partial)
        raise OverpassError(f"all mirrors failed for {label}: {last}")

    def _delay(self, n_sleeps: int, status: int | None, retry_after: float | None) -> float:
        if status == 429 and retry_after is not None:
            return min(retry_after, RETRY_AFTER_CAP_S)
        base = self.backoff[min(n_sleeps, len(self.backoff) - 1)]
        return base * (1 + self._rng.uniform(-self.jitter, self.jitter))


def _sha(ql: str) -> str:
    return hashlib.sha256(ql.encode("utf-8")).hexdigest()


def _parse_retry_after(v: Any) -> float | None:
    """Retry-After as an integer number of seconds; an HTTP-date (or anything else) is ignored."""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return float(n) if n >= 0 else None
