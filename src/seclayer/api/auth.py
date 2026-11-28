"""X-API-Key authentication, fail-closed."""

import hmac

from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from seclayer.api.params import err

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)  # shows Authorize in /docs


def require_api_key(request: Request, provided: str | None = Security(api_key_header)) -> None:
    """Router-level dependency on every /v1 route except /v1/health."""
    configured = request.app.state.settings.api_key
    secret = None if configured is None else configured.get_secret_value()
    if secret is None or secret.strip() == "":
        raise err(503, "auth_not_configured", "server API key is not configured")
    if provided is None or not hmac.compare_digest(provided.encode("utf-8"), secret.encode("utf-8")):
        raise err(401, "invalid_api_key", "missing or invalid X-API-Key")
