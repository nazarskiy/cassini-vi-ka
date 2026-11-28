"""Digitraffic Marine HTTP client (gzip is mandatory, otherwise HTTP 406)."""

from __future__ import annotations

import json

import httpx

from .settings import AisSettings


class AisHttpError(Exception):
    def __init__(self, message: str, *, status: int | None = None, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after_s = retry_after_s  # delta-seconds only; HTTP-date -> None


def make_client(settings: AisSettings, *, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        base_url=settings.base_url,
        timeout=settings.request_timeout_s,
        transport=transport,
        headers={
            "Digitraffic-User": settings.user_agent,
            "User-Agent": settings.user_agent,
            "Accept-Encoding": "gzip",
        },
    )


def _retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        v = float(raw.strip())
    except ValueError:
        return None
    return v if v >= 0 and v == v and v != float("inf") else None


class DigitrafficClient:
    def __init__(self, client: httpx.Client, settings: AisSettings) -> None:
        self._client = client
        self._settings = settings

    def _get_json(self, path: str, params: dict[str, int] | None = None) -> tuple[object, httpx.Headers]:
        try:
            resp = self._client.get(path.lstrip("/"), params=params)
        except httpx.HTTPError as exc:  # TransportError, timeouts, decoding errors
            raise AisHttpError(f"{path}: {type(exc).__name__}: {exc}") from exc
        if resp.status_code < 200 or resp.status_code >= 300:
            raise AisHttpError(
                f"{path}: HTTP {resp.status_code}", status=resp.status_code, retry_after_s=_retry_after(resp.headers)
            )
        try:
            return json.loads(resp.content), resp.headers
        except ValueError as exc:
            raise AisHttpError(f"{path}: invalid JSON", status=resp.status_code) from exc

    def fetch_locations(self, from_ms: int | None = None) -> tuple[dict, httpx.Headers]:
        data, headers = self._get_json("locations", {"from": from_ms} if from_ms is not None else None)
        if not isinstance(data, dict) or not isinstance(data.get("features"), list):
            raise AisHttpError("locations: unexpected response shape")
        return data, headers

    def fetch_vessels(self) -> tuple[list[dict], httpx.Headers]:
        data, headers = self._get_json("vessels")
        if not isinstance(data, list):
            raise AisHttpError("vessels: unexpected response shape")
        return data, headers
