"""Callback receivers: layer webhooks and A2A push notifications. They only record."""

import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from devconsole.traffic import HOOK_CAP

MAX_HOOK_BODY = 2 * 1024 * 1024
TAG_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def make_router() -> APIRouter:
    router = APIRouter()

    async def receive(request: Request, channel: str, kind: str, tag: str) -> JSONResponse:
        if not TAG_RE.fullmatch(tag):
            return JSONResponse({"code": "not_found", "message": "bad tag"}, status_code=404)
        headers = {k.lower(): v for k, v in request.headers.items()}
        # Only credentials are redacted; the notification token and signature stay visible.
        shown = {
            k: ("***" if k in ("authorization", "cookie", "proxy-authorization") else v)
            for k, v in headers.items()
        }
        chunks: list[bytes] = []
        total = 0
        too_big = False
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_HOOK_BODY:
                too_big = True
                break
            chunks.append(chunk)
        declared = headers.get("content-length", "")
        size = max(total, int(declared)) if declared.isdigit() else total
        h = request.app.state.traffic.start(
            direction="inbound", upstream="layer", channel=channel, method=request.method,
            path=f"/console/hooks/{kind}/{tag}", query=request.url.query, tag=tag,
            request_headers=shown,
            request_body=None if too_big else b"".join(chunks) or None,
            request_body_size=size, body_cap=HOOK_CAP,
        )
        if too_big:
            h.set_response(413, {"content-type": "application/json"})
            h.finish(error="body_too_large")
            return JSONResponse({"code": "body_too_large", "message": "over 2 MiB"}, status_code=413)
        h.set_response(200, {"content-type": "application/json"})
        h.finish()
        return JSONResponse({"ok": True})

    @router.post("/console/hooks/a2a-push/{tag}")
    async def a2a_push(tag: str, request: Request):
        return await receive(request, "a2a_push", "a2a-push", tag)

    @router.post("/console/hooks/layer/{tag}")
    async def layer_webhook(tag: str, request: Request):
        return await receive(request, "webhook", "layer", tag)

    return router
