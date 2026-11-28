"""X-API-Key guard for mounted ASGI sub-apps (MCP, A2A)."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import FastAPI
from starlette.responses import JSONResponse


class AuthenticatedASGI:
    def __init__(self, app: FastAPI, inner: Any):
        self.app, self.inner = app, inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            supplied = headers.get(b"x-api-key")
            setting = self.app.state.settings.api_key
            configured = None if setting is None else setting.get_secret_value()
            if not configured or not configured.strip():
                response = JSONResponse({"detail": {"code": "auth_not_configured", "message": "server API key is not configured"}}, status_code=503)
                await response(scope, receive, send)
                return
            if supplied is None or not hmac.compare_digest(supplied, configured.encode("utf-8")):
                response = JSONResponse({"detail": {"code": "invalid_api_key", "message": "missing or invalid X-API-Key"}}, status_code=401)
                await response(scope, receive, send)
                return
        await self.inner(scope, receive, send)
