"""HTTP client for the public security-layer REST API."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Mapping, Sequence
from urllib.parse import quote

import httpx


class LayerError(Exception):
    """Base class for layer API failures."""


class LayerUnavailable(LayerError):
    """Transport failure or layer server error."""


class LayerRejected(LayerError):
    """Layer rejected a request with a client error."""

    def __init__(self, status_code: int, code: str | None = None, message: str | None = None) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(f"layer rejected request ({status_code})")


class LayerNotFound(LayerError):
    """Requested layer resource was not found."""

    def __init__(self, code: str | None = None, message: str | None = None) -> None:
        self.code = code
        self.message = message
        super().__init__(code or "layer resource not found")


@dataclass(frozen=True)
class EventsPage:
    items: list[dict[str, Any]]
    next_cursor: str | None


@dataclass(frozen=True)
class EvidenceBlob:
    content: bytes
    media_type: str
    sha256: str | None


class LayerClient:
    """Small async REST wrapper that never includes credentials in errors."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        *,
        timeout_s: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        headers = {"X-API-Key": api_key} if api_key else {}
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout_s,
            follow_redirects=False,
        )
        self._owns_client = client is None

    def __repr__(self) -> str:
        return "LayerClient()"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _error(response: httpx.Response) -> LayerError | None:
        if response.is_success:
            return None
        code = None
        message = None
        try:
            detail = response.json().get("detail")
            if isinstance(detail, dict):
                if isinstance(detail.get("code"), str):
                    code = detail["code"]
                if isinstance(detail.get("message"), str):
                    message = detail["message"][:200]
            elif isinstance(detail, list) and detail and isinstance(detail[0], dict):
                if isinstance(detail[0].get("msg"), str):
                    message = detail[0]["msg"][:200]
        except (ValueError, AttributeError):
            pass
        if response.status_code >= 500:
            return LayerUnavailable(f"layer server error ({response.status_code})")
        if response.status_code == 404:
            return LayerNotFound(code, message)
        return LayerRejected(response.status_code, code, message)

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise LayerUnavailable("layer transport unavailable") from exc
        error = self._error(response)
        if error:
            raise error
        return response

    async def list_events(
        self,
        *,
        limit: int = 100,
        cursor: str | None = None,
        since: datetime | None = None,
        types: Sequence[str] | None = None,
    ) -> EventsPage:
        params: list[tuple[str, str]] = [("limit", str(limit))]
        if cursor is not None:
            params.append(("cursor", cursor))
        if since is not None:
            params.append(("since", since.isoformat().replace("+00:00", "Z")))
        for event_type in types or ():
            params.append(("type", event_type))
        response = await self._request("GET", "/v1/events", params=params)
        body = response.json()
        return EventsPage(body.get("items", []), body.get("next_cursor"))

    async def list_subscriptions(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/v1/subscriptions")
        body = response.json()
        return body if isinstance(body, list) else body.get("items", [])

    async def create_subscription(
        self, url: str, flt: Mapping[str, Any], secret: str
    ) -> dict[str, Any]:
        response = await self._request(
            "POST", "/v1/subscriptions", json={"url": url, "filter": flt, "secret": secret}
        )
        return response.json()

    async def delete_subscription(self, subscription_id: str) -> None:
        try:
            await self._request("DELETE", f"/v1/subscriptions/{subscription_id}")
        except LayerNotFound:
            return

    async def get_evidence(self, event_id: str, evidence_id: str) -> EvidenceBlob:
        response = await self._request(
            "GET", f"/v1/events/{event_id}/evidence/{evidence_id}"
        )
        return EvidenceBlob(
            response.content,
            response.headers.get("content-type", "application/octet-stream").split(";")[0],
            response.headers.get("X-Sha256"),
        )

    async def health(self) -> dict[str, Any]:
        response = await self._request("GET", "/v1/health")
        return response.json()

    async def list_sites(self, kind: Literal["airfields", "ports"]) -> list[dict[str, Any]]:
        response = await self._request("GET", f"/v1/{kind}")
        body = response.json()
        return body if isinstance(body, list) else body.get("items", [])

    async def site_catalog(
        self, kind: Literal["airfields", "ports"], *, q: str | None, country: str | None, limit: int
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {"limit": str(limit)}
        if q:
            params["q"] = q
        if country:
            params["country"] = country
        response = await self._request("GET", f"/v1/{kind}/catalog", params=params)
        body = response.json()
        return body if isinstance(body, list) else body.get("items", [])

    async def add_site(self, kind: Literal["airfields", "ports"], body: Mapping[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", f"/v1/{kind}", json=dict(body))
        return response.json()

    async def remove_site(self, kind: Literal["airfields", "ports"], ident: str) -> None:
        await self._request("DELETE", f"/v1/{kind}/{quote(ident, safe='')}")

    async def layer_status(self) -> dict[str, Any]:
        response = await self._request("GET", "/v1/status")
        return response.json()

    async def event_context(self, event_id: str) -> dict[str, Any]:
        response = await self._request("GET", f"/v1/events/{quote(event_id, safe='')}/context")
        return response.json()

    async def list_facilities(
        self,
        *,
        bbox: tuple[float, float, float, float],
        kinds: Sequence[str] | None,
        limit: int,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("bbox", ",".join(repr(float(v)) for v in bbox))]
        if kinds and set(kinds) != {"hospital", "police", "fire_station"}:
            for kind in kinds:
                params.append(("kind", kind))
        params.append(("limit", str(limit)))
        response = await self._request("GET", "/v1/facilities", params=params)
        body = response.json()
        if isinstance(body, list):
            return {"items": body, "next_cursor": None}
        return body

    async def hazards_geojson(
        self,
        *,
        kinds: Sequence[str] | None,
        statuses: Sequence[str] | None,
        limit: int,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        for kind in kinds or ():
            params.append(("kind", kind))
        for status in statuses or ():
            params.append(("status", status))
        params.append(("limit", str(limit)))
        response = await self._request("GET", "/v1/hazards/geojson", params=params)
        return response.json()

    async def live_aircraft(
        self,
        *,
        bbox: tuple[float, float, float, float] | None,
        airfield: str | None,
        max_age_s: int,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        if bbox is not None:
            params.append(("bbox", ",".join(repr(float(v)) for v in bbox)))
        if airfield:
            params.append(("airfield", airfield))
        params.append(("max_age_s", str(max_age_s)))
        response = await self._request("GET", "/v1/live/aircraft", params=params)
        body = response.json()
        if isinstance(body, list):
            return {"items": body, "generated_at": None}
        return body

    async def live_vessels(
        self,
        *,
        bbox: tuple[float, float, float, float] | None,
        port: str | None,
        max_age_s: int,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        if bbox is not None:
            params.append(("bbox", ",".join(repr(float(v)) for v in bbox)))
        if port:
            params.append(("port", port))
        params.append(("max_age_s", str(max_age_s)))
        response = await self._request("GET", "/v1/live/vessels", params=params)
        body = response.json()
        if isinstance(body, list):
            return {"items": body, "generated_at": None}
        return body
