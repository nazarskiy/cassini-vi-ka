"""One generic client for readsb-style aggregator APIs (adsb.fi, adsb.lol, airplanes.live)."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import httpx

from seclayer.models import utcnow

from .normalize import parse_now_ms
from .settings import IngestSettings


@dataclass(frozen=True)
class Point:
    name: str  # airfield ICAO or user label
    lat: float
    lon: float
    radius_nm: float  # 1 <= r <= 250 (adsb.lol counts a bad radius against its quota)

    def __post_init__(self) -> None:
        if not 1 <= self.radius_nm <= 250:
            raise ValueError(f"radius_nm must be within 1..250, got {self.radius_nm}")


@dataclass(frozen=True)
class QuotaInfo:
    limit: int | None
    remaining: int | None
    reset_s: float | None  # seconds until the window resets


@dataclass(frozen=True)
class FetchResult:
    provider: str
    point: Point
    now_ms: int  # server snapshot time, ms since epoch
    aircraft: list[dict[str, Any]]  # raw readsb-style records, unmodified
    quota: QuotaInfo | None
    http_status: int
    elapsed_s: float
    retrieved_at: datetime  # UTC, client clock


class ProviderError(Exception):
    def __init__(self, provider: str, message: str = "") -> None:
        super().__init__(f"{provider}: {message}" if message else provider)
        self.provider = provider


class RateLimited(ProviderError):  # HTTP 429
    def __init__(self, provider: str, retry_after_s: float, message: str = "") -> None:
        super().__init__(provider, message or f"rate limited, retry after {retry_after_s:g}s")
        self.retry_after_s = retry_after_s


class Forbidden(ProviderError):  # HTTP 401/403 (blocked, bad key, "contact us")
    pass


class BadRequest(ProviderError):  # other 4xx: our request is wrong
    pass


class Unavailable(ProviderError):  # 5xx, timeout, transport error, invalid JSON, no list key
    pass


_INT_RE = re.compile(r"\d+")


def parse_quota(headers: httpx.Headers) -> QuotaInfo | None:
    """x-ratelimit-limit may look like '500, 500;w=86400' (take the first integer)."""
    if not any(k.lower().startswith("x-ratelimit-") for k in headers):
        return None

    def first_int(name: str) -> int | None:
        m = _INT_RE.search(headers.get(name, ""))
        return int(m.group()) if m else None

    reset = first_int("x-ratelimit-reset")
    return QuotaInfo(
        limit=first_int("x-ratelimit-limit"),
        remaining=first_int("x-ratelimit-remaining"),
        reset_s=float(reset) if reset is not None else None,
    )


@dataclass(frozen=True)
class ReadsbProvider:
    """One class for every readsb-style API."""

    name: str  # the `source` value and the provenance source name
    url_template: str  # placeholders {lat} {lon} {radius}; lat/lon formatted .4f, radius int(round())
    license: str  # copied to provenance.sources[].license (keep short)
    min_gap_s: float = 1.0  # minimum seconds between requests to this provider (WAIT, never skip)
    headers: dict[str, str] = field(default_factory=dict)  # e.g. {"x-api-key": "..."}
    list_keys: tuple[str, ...] = ("ac", "aircraft")  # first key whose value is a list wins

    def url(self, point: Point) -> str:
        return self.url_template.format(
            lat=f"{point.lat:.4f}", lon=f"{point.lon:.4f}", radius=int(round(point.radius_nm))
        )

    def fetch_point(self, point: Point, client: httpx.Client) -> FetchResult:
        started = time.monotonic()
        try:
            resp = client.get(self.url(point), headers=self.headers)
        except httpx.HTTPError as e:  # timeouts and transport errors
            raise Unavailable(self.name, f"{type(e).__name__}: {e}") from e
        elapsed = time.monotonic() - started
        quota = parse_quota(resp.headers)
        status = resp.status_code
        if status == 429:
            retry_after: float = 60.0
            ra = resp.headers.get("retry-after", "").strip()
            if ra.isdigit():
                retry_after = float(ra)
            elif quota is not None and quota.reset_s is not None:
                retry_after = quota.reset_s
            raise RateLimited(self.name, retry_after)
        if status in (401, 403):
            raise Forbidden(self.name, f"HTTP {status}: {resp.text[:200]}")
        if 400 <= status < 500:
            raise BadRequest(self.name, f"HTTP {status}: {resp.text[:200]}")
        if status != 200:
            raise Unavailable(self.name, f"HTTP {status}")
        try:
            body = resp.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as e:
            raise Unavailable(self.name, f"invalid JSON: {e}") from e
        if not isinstance(body, dict):
            raise Unavailable(self.name, "JSON body is not an object")
        aircraft = next((body[k] for k in self.list_keys if isinstance(body.get(k), list)), None)
        if aircraft is None:
            raise Unavailable(self.name, f"no list under any of {self.list_keys}")
        now = body.get("now")
        retrieved_at = utcnow()
        now_ms = (
            parse_now_ms(now)
            if isinstance(now, (int, float)) and not isinstance(now, bool)
            else int(retrieved_at.timestamp() * 1000)
        )
        return FetchResult(self.name, point, now_ms, aircraft, quota, status, elapsed, retrieved_at)


PROVIDER_PRESETS: dict[str, ReadsbProvider] = {
    "adsb.fi": ReadsbProvider(
        "adsb.fi",
        "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{radius}",
        "adsb.fi open data (non-commercial, attribution)",
        min_gap_s=1.1,
    ),
    "adsb.lol": ReadsbProvider(
        "adsb.lol", "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}", "ODbL-1.0", min_gap_s=1.0
    ),
    # Unverified: returned 403 "contact us" on 27 Nov. Not in the default list; same class if enabled.
    "airplanes.live": ReadsbProvider(
        "airplanes.live",
        "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius}",
        "unverified",
        min_gap_s=1.1,
    ),
}


def build_providers(settings: IngestSettings) -> list[ReadsbProvider]:
    """Split settings.providers on commas, look each up in PROVIDER_PRESETS (unknown, empty -> ValueError)."""
    names: list[str] = []
    for raw in settings.providers.split(","):
        name = raw.strip()
        if not name:
            continue
        if name not in PROVIDER_PRESETS:
            raise ValueError(f"unknown provider {name!r}; valid: {sorted(PROVIDER_PRESETS)}")
        if name not in names:
            names.append(name)
    if not names:
        raise ValueError("no providers configured")
    out = [PROVIDER_PRESETS[n] for n in names]
    if settings.adsblol_api_key is not None:
        key = settings.adsblol_api_key.get_secret_value()
        out = [
            replace(p, headers={**p.headers, "x-api-key": key}) if p.name == "adsb.lol" else p for p in out
        ]
    return out


def make_client(settings: IngestSettings, *, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=settings.request_timeout_s,
        headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
        follow_redirects=False,
        transport=transport,
    )
