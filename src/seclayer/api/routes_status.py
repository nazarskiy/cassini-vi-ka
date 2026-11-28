"""REST route for the live status snapshot (T24b)."""

from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from seclayer.api.params import strict_query
from seclayer.api.routes import json_response, protected
from seclayer.api.status import StatusOut, get_status_cached

_NONE = Depends(strict_query(frozenset()))


@protected.get(
    "/status",
    response_model=StatusOut,
    dependencies=[_NONE],
    description="Live snapshot of feeds, monitored airfields and ports. Counts are cached for up to 10 s; "
                "`generated_at` is the compute time.",
)
def get_status(request: Request) -> JSONResponse:
    # Plain def on purpose: runs in the threadpool, never blocks the event loop.
    return json_response(get_status_cached(request.app.state))
