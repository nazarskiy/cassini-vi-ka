"""Recording reverse proxy for the layer and the alerts app."""

import asyncio
import logging
import re
import urllib.parse
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from devconsole.traffic import TrafficEntryHandle, TrafficRecorder, redact_headers

logger = logging.getLogger("devconsole.proxy")

MAX_REQUEST_BODY = 8 * 1024 * 1024

ALLOWLIST: dict[str, list[re.Pattern]] = {
    "layer": [
        re.compile(p)
        for p in (
            r"v1(/.*)?",
            r"mcp",
            r"a2a(/.*)?",
            r"\.well-known/agent-card\.json",
            r"openapi\.json",
            r"docs",
        )
    ],
    "alerts": [re.compile(r"api(/.*)?")],
}

FORWARD_REQUEST_HEADERS = {
    "accept", "content-type", "mcp-session-id", "mcp-protocol-version",
    "last-event-id", "a2a-version", "a2a-extensions",
}
RETURN_RESPONSE_HEADERS = {
    "content-type", "content-disposition", "mcp-session-id", "x-sha256", "cache-control",
    "retry-after", "www-authenticate", "etag", "last-modified", "x-content-type-options",
}


def path_allowed(upstream: str, path: str) -> bool:
    """`path` is the decoded string after /proxy/<upstream>/ (no leading slash)."""
    if not path or path.startswith("/") or "\\" in path:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        return False
    segments = path.split("/")
    if any(s in ("", ".", "..") for s in segments):
        return False
    if ":" in segments[0]:
        return False
    return any(p.fullmatch(path) for p in ALLOWLIST[upstream])


def channel_for(upstream: str, path: str) -> str:
    if upstream == "alerts":
        return "rest"
    if path == "mcp":
        return "mcp"
    if path == "a2a" or path.startswith("a2a/") or path == ".well-known/agent-card.json":
        return "a2a"
    return "rest"


def upstream_url(base: str, path: str) -> str:
    return base + "/" + "/".join(urllib.parse.quote(seg, safe="") for seg in path.split("/"))


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=status)


def make_router() -> APIRouter:
    router = APIRouter()

    async def proxy(request: Request, upstream: str) -> StreamingResponse | JSONResponse:
        state = request.app.state
        recorder: TrafficRecorder = state.traffic
        client: httpx.AsyncClient = state.layer_client if upstream == "layer" else state.alerts_client
        base = state.settings.layer_url if upstream == "layer" else state.settings.alerts_url
        # scope["path"] is already percent-decoded once; take it whole (the router's `.*` group
        # would silently drop a trailing newline)
        path = request.scope["path"][len(f"/proxy/{upstream}/"):]
        query = request.url.query
        method = request.method
        browser_headers = {k.lower(): v for k, v in request.headers.items()}

        def record_error(status: int, channel: str, rec_path: str, **kw) -> TrafficEntryHandle:
            h = recorder.start(
                direction="outbound", upstream=upstream, channel=channel, method=method,
                path=rec_path, query=query,
                request_headers=redact_headers(
                    {k: v for k, v in browser_headers.items() if k in FORWARD_REQUEST_HEADERS or k == "x-api-key"}
                ),
                **kw,
            )
            h.set_response(status, {"content-type": "application/json"})
            return h

        if not path_allowed(upstream, path):
            h = record_error(404, "other", "/" + path)
            h.finish(error="not_proxied")
            return _error(404, "not_proxied", "path not allowed")

        channel = channel_for(upstream, path)
        rec_path = "/" + path

        # request body (capped)
        declared = browser_headers.get("content-length")
        chunks: list[bytes] = []
        total = 0
        too_big = bool(declared and declared.isdigit() and int(declared) > MAX_REQUEST_BODY)
        if not too_big:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_REQUEST_BODY:
                    too_big = True
                    break
                chunks.append(chunk)
        if too_big:
            h = record_error(413, channel, rec_path)
            h.finish(error="body_too_large")
            return _error(413, "body_too_large", "request body over 8 MiB")
        body = b"".join(chunks)

        # forwarded headers and key rule
        fwd = {k: v for k, v in browser_headers.items() if k in FORWARD_REQUEST_HEADERS}
        key_injected = False
        if upstream == "layer":
            if browser_headers.get("x-api-key"):
                fwd["x-api-key"] = browser_headers["x-api-key"]
            elif state.settings.layer_api_key is not None:
                fwd["x-api-key"] = state.settings.layer_api_key.get_secret_value()
                key_injected = True
        fwd["accept-encoding"] = "identity"

        handle = recorder.start(
            direction="outbound", upstream=upstream, channel=channel, method=method,
            path=rec_path, query=query, request_headers=redact_headers(fwd),
            key_injected=key_injected, request_body=body or None, redact_body=True,
        )
        url = upstream_url(base, path) + (f"?{query}" if query else "")
        logger.info("proxy %s %s %s", method, upstream, rec_path)
        try:
            req = client.build_request(method, url, headers=fwd, content=body or None)
            resp = await client.send(req, stream=True)
        except (httpx.HTTPError, OSError) as exc:
            name = type(exc).__name__
            handle.set_response(502, {"content-type": "application/json"})
            handle.finish(error=name)
            return _error(502, "upstream_unavailable", f"{upstream} at {base} not reachable: {name}")

        handle.set_response(resp.status_code, resp.headers)
        ctype = resp.headers.get("content-type", "")
        is_sse = ctype.split(";")[0].strip().lower() == "text/event-stream"
        out_headers: dict[str, str] = {}
        for k, v in resp.headers.items():
            lk = k.lower()
            if lk in RETURN_RESPONSE_HEADERS:
                out_headers[k] = v
            elif lk == "content-length" and not is_sse:
                out_headers[k] = v
            elif lk == "location":
                out_headers[k] = _rewrite_location(v, base, upstream)
        if is_sse:
            out_headers["X-Accel-Buffering"] = "no"
            out_headers["Cache-Control"] = "no-cache"

        async def body_iter() -> AsyncIterator[bytes]:
            try:
                if resp.is_stream_consumed:  # body already read (in-memory test transports)
                    pre = resp.content
                    if pre:
                        handle.add_chunk(pre)
                        yield pre
                else:
                    async for chunk in resp.aiter_raw():
                        handle.add_chunk(chunk)
                        yield chunk
                handle.finish()
            except (asyncio.CancelledError, GeneratorExit):
                handle.finish(note="client_closed")
                raise
            except Exception as exc:  # mid-stream upstream failure: end the stream
                handle.finish(error=type(exc).__name__)
            finally:
                try:
                    await resp.aclose()
                except Exception:  # noqa: BLE001
                    pass

        return StreamingResponse(
            body_iter(), status_code=resp.status_code, headers=out_headers,
            media_type=None,
        )

    @router.api_route("/proxy/layer/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
    async def proxy_layer(request: Request):
        return await proxy(request, "layer")

    @router.api_route("/proxy/alerts/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
    async def proxy_alerts(request: Request):
        return await proxy(request, "alerts")

    return router


def _rewrite_location(value: str, base: str, upstream: str) -> str:
    if value.startswith(base + "/") or value == base:
        return f"/proxy/{upstream}" + value[len(base):]
    return value
