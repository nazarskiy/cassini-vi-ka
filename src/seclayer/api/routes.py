"""REST routes (CLAUDE.md section 4.3): events, evidence, baselines, airfields, health."""

import logging
import math
import re
from collections.abc import Sequence
from datetime import UTC, timedelta

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from seclayer.airfields import MONITORED
from seclayer.api.auth import require_api_key
from seclayer.api.baseline_source import default_baseline_source
from seclayer.api.params import (
    API_DEFAULT_LIMIT,
    API_MAX_LIMIT,
    BASELINE_QUERY_PARAMS,
    EVENT_QUERY_PARAMS,
    err,
    get_event_filter,
    strict_query,
)
from seclayer.api.schemas import (
    AirfieldOut,
    BaselinePoint,
    BaselineSeries,
    EventsPage,
    HealthOut,
)
from seclayer.evidence.store import (
    EvidenceIntegrityError,
    EvidenceNotFound,
    InvalidEvidenceUri,
    find_evidence,
)
from seclayer.filters import EventFilter
from seclayer.ingest.status import read_last_ingest_at
from seclayer.models import Event, UtcDatetime, utcnow
from seclayer.store import InvalidCursorError

logger = logging.getLogger(__name__)

INGEST_STALE_AFTER_S: float = 120.0
BASELINE_DEFAULT_SPAN = timedelta(hours=48)
BASELINE_MAX_SPAN = timedelta(days=31)
_METRIC_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DT = TypeAdapter(UtcDatetime)

protected = APIRouter(prefix="/v1", dependencies=[Depends(require_api_key)])  # auth runs first
public = APIRouter(prefix="/v1")  # health only


def json_response(
    payload: BaseModel | Sequence[BaseModel],
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """JSON of model.model_dump(mode="json") (or a JSON array of them).

    Never exclude_none/exclude_unset: nulls are part of the section 4.2 schema.
    Bypasses FastAPI response re-validation; `response_model` on routes is for OpenAPI only.
    """
    if isinstance(payload, BaseModel):
        content = payload.model_dump(mode="json")
    else:
        content = [m.model_dump(mode="json") for m in payload]
    return JSONResponse(content, status_code=status_code, headers=headers)


def _event_or_404(request: Request, event_id: str) -> Event:
    event = request.app.state.event_store.get(event_id)
    if event is None:
        raise err(404, "event_not_found", "event not found")
    return event


@protected.get(
    "/events",
    response_model=EventsPage,
    dependencies=[Depends(strict_query(EVENT_QUERY_PARAMS))],
    responses={400: {"description": "invalid_cursor"},
               422: {"description": "invalid_filter, unknown_parameter, or native validation error"}},
)
def list_events(
    request: Request,
    flt: EventFilter = Depends(get_event_filter),
    limit: int = Query(API_DEFAULT_LIMIT, ge=1, le=API_MAX_LIMIT),
    cursor: str | None = None,
) -> JSONResponse:
    try:
        page = request.app.state.event_store.query(flt, limit=limit, cursor=cursor)
    except InvalidCursorError:
        raise err(400, "invalid_cursor", "malformed cursor") from None
    return json_response(EventsPage(items=page.items, next_cursor=page.next_cursor))


@protected.get(
    "/events/{event_id}",
    response_model=Event,
    responses={404: {"description": "event_not_found"}},
)
def get_event(request: Request, event_id: str) -> JSONResponse:
    return json_response(_event_or_404(request, event_id))


@protected.get(
    "/events/{event_id}/evidence/{evidence_id}",
    response_class=Response,
    responses={404: {"description": "event_not_found, evidence_not_found, evidence_file_missing"},
               500: {"description": "evidence_integrity_error"}},
)
def get_evidence(request: Request, event_id: str, evidence_id: str) -> Response:
    event = _event_or_404(request, event_id)
    ev = find_evidence(event, evidence_id)
    if ev is None:
        raise err(404, "evidence_not_found", "evidence not found for this event")
    try:
        data, media_type = request.app.state.evidence_store.open(ev)
    except EvidenceNotFound:
        raise err(404, "evidence_file_missing", "evidence file is missing") from None
    except (EvidenceIntegrityError, InvalidEvidenceUri):
        logger.error("evidence integrity failure: event=%s evidence=%s", event.id, ev.id)
        raise err(500, "evidence_integrity_error", "evidence failed its integrity check") from None
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "X-Sha256": ev.sha256,
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _baseline_series(state, airfield: str, metric: str, since: str | None, until: str | None) -> BaselineSeries:
    """Shared baseline validation and serialization for REST and MCP."""
    icao = airfield.strip().upper()
    if icao not in MONITORED:
        raise ValueError(f"airfield_not_found: unknown airfield: {icao}")
    if not _METRIC_RE.fullmatch(metric):
        raise ValueError("invalid_metric: metric must match ^[a-z][a-z0-9_]{0,63}$")
    try:
        until_dt = _DT.validate_python(until) if until is not None else utcnow()
        since_dt = _DT.validate_python(since) if since is not None else until_dt - BASELINE_DEFAULT_SPAN
    except ValidationError:
        raise ValueError("invalid_range: expected ISO 8601 datetime with timezone") from None
    if since_dt > until_dt:
        raise ValueError("invalid_range: since must be <= until")
    if until_dt - since_dt > BASELINE_MAX_SPAN:
        raise ValueError("invalid_range: range must not exceed 31 days")
    source = state.baselines
    if source is None:
        source = default_baseline_source(state.settings.data_dir)
        if source is None:
            raise ValueError("baseline_unavailable: baseline series not available")
        state.baselines = source
    df = source.read(icao, metric, since_dt, until_dt)
    points: list[BaselinePoint] = []
    for row in df.iter_rows(named=True):
        t = row["t"]
        t = t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)
        if not since_dt <= t <= until_dt:
            continue
        ratio = row["ratio"]
        if ratio is None or math.isnan(ratio):
            ratio = None
        points.append(BaselinePoint(t=t, observed=float(row["observed"]), expected=float(row["expected"]), ratio=ratio))
    points.sort(key=lambda p: p.t)
    return BaselineSeries(metric=metric, window_days=source.window_days, series=points)


@protected.get(
    "/baselines",
    response_model=BaselineSeries,
    dependencies=[Depends(strict_query(BASELINE_QUERY_PARAMS))],
    responses={404: {"description": "airfield_not_found"},
               422: {"description": "invalid_metric, invalid_range, unknown_parameter"},
               501: {"description": "baselines_unavailable"}},
)
def get_baselines(
    request: Request,
    airfield: str,
    metric: str,
    since: str | None = None,
    until: str | None = None,
) -> JSONResponse:
    try:
        return json_response(_baseline_series(request.app.state, airfield, metric, since, until))
    except ValueError as exc:
        code, _, message = str(exc).partition(": ")
        status = 404 if code == "airfield_not_found" else 501 if code == "baseline_unavailable" else 422
        if code == "baseline_unavailable":
            code = "baselines_unavailable"  # preserve the established REST error code
        raise err(status, code, message or code) from None
    except ValidationError:
        raise err(422, "invalid_range", "expected ISO 8601 datetime with timezone") from None


@protected.get("/airfields", response_model=list[AirfieldOut])
def list_airfields() -> JSONResponse:
    return json_response(
        [AirfieldOut(icao=a.icao, name=a.name, point=(a.lon, a.lat), h3=a.h3) for a in MONITORED.values()]
    )


@public.get("/health", response_model=HealthOut)
def health(request: Request) -> JSONResponse:
    state = request.app.state
    events_total = state.event_store.count()
    last = read_last_ingest_at(state.settings.data_dir)
    fresh = last is not None and (utcnow() - last).total_seconds() <= INGEST_STALE_AFTER_S
    return json_response(
        HealthOut(status="ok" if fresh else "degraded", last_ingest_at=last, events_total=events_total)
    )
