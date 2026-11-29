"""Tiny retrying JSON GET client for the hazard sources (T35b).

The transport is injectable (`(url, params, timeout_s) -> (status, body)`) so tests never touch the network.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

log = logging.getLogger(__name__)

USER_AGENT = "seclayer-hazards/0.1 (open data fetch)"  # generic: no personal data in requests

Transport = Callable[[str, dict, float], tuple[int, bytes]]


class HttpError(Exception):
    """A request failed for good (retries used up, or a non-retryable status)."""


def _httpx_transport(url: str, params: dict, timeout_s: float) -> tuple[int, bytes]:
    timeout = httpx.Timeout(timeout_s, connect=15.0)
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        r = client.get(url, params=params or None)
        return r.status_code, r.content


class HttpClient:
    """GET + JSON. Retries (sleeping `backoff[i]` between attempts, never after the last) on a transport
    exception, 429, 5xx, and a 200 whose body is not JSON (EFFIS answers OGC ExceptionReport XML with 200).
    Other 4xx raise HttpError at once."""

    def __init__(self, *, transport: Transport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_attempts: int = 3, backoff: Sequence[float] = (2.0, 6.0), timeout_s: float = 60.0) -> None:
        self._transport = transport or _httpx_transport
        self._sleep = sleep
        self.max_attempts = max(1, max_attempts)
        self.backoff = tuple(backoff)
        self.timeout_s = timeout_s

    def get_json(self, url: str, params: dict[str, str] | None = None, *, timeout_s: float | None = None) -> Any:
        timeout = self.timeout_s if timeout_s is None else timeout_s
        last = "no attempt"
        for attempt in range(self.max_attempts):
            try:
                status, body = self._transport(url, dict(params or {}), timeout)
            except Exception as exc:  # noqa: BLE001  (any transport failure is retried)
                last = f"{type(exc).__name__}: {exc}"
            else:
                if status == 429 or status >= 500:
                    last = str(status)
                elif status >= 400:
                    raise HttpError(f"{url}: {status}")
                else:
                    try:
                        return json.loads(body)
                    except ValueError:
                        last = f"{status} non-JSON body"
            log.debug("GET %s attempt %d failed: %s", url, attempt + 1, last)
            if attempt < self.max_attempts - 1:
                idx = min(attempt, len(self.backoff) - 1) if self.backoff else -1
                self._sleep(self.backoff[idx] if idx >= 0 else 0.0)
        raise HttpError(f"{url}: {last}")

