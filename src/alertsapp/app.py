"""FastAPI application for the standalone alert feed."""

import asyncio
import hashlib
import json
import logging
import math
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from .engine import AlertEngine
from .layer_client import LayerClient, LayerError, LayerNotFound, LayerRejected, LayerUnavailable
from .matching import matching_rules
from .models import Alert, AlertsPage, Rule, RuleCreate, StatusOut
from .notify import AlertBroker, SlackNotifier, sse_frames
from .seed import seed_demo_rules
from .sites import AIRFIELD_ID, LOCODE_ID, AirfieldAdd, PortAdd, merge_overview, to_layer_body
from .settings import AlertsSettings
from .signature import verify_signature
from .storage import AlertStore, RuleLimitError, RuleStore, StateStore, StoreError

logger = logging.getLogger(__name__)
MAX_HOOK_BYTES = 2_097_152
RULE_ID = re.compile(r"^rul_[0-9A-HJKMNP-TV-Z]{26}$")
ALERT_ID = re.compile(r"^alr_[0-9A-HJKMNP-TV-Z]{26}$")
EVIDENCE_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


FACILITY_KINDS = ("hospital", "police", "fire_station")
LIVE_ITEM_CAP = 2000
HAZARD_KINDS = ("wildfire", "burnt_area", "flood", "other")
HAZARD_STATUSES = ("active", "recent", "past")
HAZARD_ITEM_CAP = 500
LIVE_AIRFIELD_ID = re.compile(r"^[A-Za-z0-9]{3,4}$")
LIVE_PORT_ID = re.compile(r"^[A-Za-z]{2}[A-Za-z0-9]{3}$")
MAX_BBOX_LON_SPAN = 8.0
MAX_BBOX_LAT_SPAN = 5.0


def _parse_bbox(raw: str | None) -> tuple[float, float, float, float]:
    parts = (raw or "").split(",")
    try:
        if len(parts) != 4:
            raise ValueError
        w, s, e, n = (float(p) for p in parts)
    except ValueError:
        raise _err(422, "invalid_bbox", "bbox must be minLon,minLat,maxLon,maxLat") from None
    if not all(math.isfinite(v) for v in (w, s, e, n)) or not (
        -180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90
    ) or w >= e or s >= n:
        raise _err(422, "invalid_bbox", "bbox out of range or not min<max")
    if e - w > MAX_BBOX_LON_SPAN or n - s > MAX_BBOX_LAT_SPAN:
        raise _err(422, "invalid_bbox", "bbox too large, zoom in")
    return w, s, e, n


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _site_error(exc: Exception) -> HTTPException:
    """Map a layer failure on a site write to our own error body."""
    if isinstance(exc, LayerNotFound):
        return _err(404, exc.code or "site_not_found", exc.message or "site not found")
    if isinstance(exc, LayerRejected):
        status = exc.status_code if exc.status_code in (409, 422) else 502
        return _err(status, exc.code or "layer_rejected", exc.message or "layer rejected the request")
    return _err(502, "layer_unavailable", "layer is unavailable")


def create_app(
    settings: AlertsSettings | None = None,
    *,
    layer_client: LayerClient | None = None,
    start_sync: bool = True,
) -> FastAPI:
    settings = settings or AlertsSettings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    rules = RuleStore(settings.data_dir / "rules.json")
    alerts = AlertStore(settings.data_dir / "alerts.json")
    state = StateStore(settings.data_dir / "state.json")
    if settings.seed_demo_rules:
        seed_demo_rules(rules, settings.data_dir / "seeded_rules.json")
    broker = AlertBroker()
    slack = SlackNotifier(settings.slack_webhook_url.get_secret_value()) if settings.slack_webhook_url else None
    key = settings.layer_api_key.get_secret_value() if settings.layer_api_key else None
    if not key:
        logger.warning("ALERTS_LAYER_API_KEY is not set: the layer will reject every request")
    layer = layer_client or LayerClient(settings.layer_url, key)
    engine = AlertEngine(rules, alerts, state, broker, slack)
    from .layer_sync import LayerSync

    layer_sync = LayerSync(settings, layer, engine, state, settings.data_dir / "layer_subscription.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(layer_sync.run_forever()) if start_sync else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await layer.aclose()
            if slack:
                await slack.aclose()

    app = FastAPI(title="Alerts API", lifespan=lifespan)
    app.state.settings = settings
    app.state.rules = rules
    app.state.alerts = alerts
    app.state.state = state
    app.state.engine = engine
    app.state.broker = broker
    app.state.layer = layer
    app.state.layer_sync = layer_sync
    app.state.slack = slack
    origins = [origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins,
                           allow_methods=["GET", "POST", "PUT", "DELETE"], allow_credentials=False)

    @app.get("/api/rules", response_model=list[Rule])
    async def list_rules():
        return rules.list()

    @app.post("/api/rules", status_code=201, response_model=Rule)
    async def create_rule(body: RuleCreate):
        try:
            return rules.create(body)
        except RuleLimitError as exc:
            raise _err(409, "rule_limit_reached", str(exc)) from exc
        except StoreError as exc:
            raise _err(500, "storage_error", "could not save rule") from exc

    def get_rule(rule_id: str):
        if not RULE_ID.fullmatch(rule_id) or (rule := rules.get(rule_id)) is None:
            raise _err(404, "rule_not_found", "rule not found")
        return rule

    @app.get("/api/rules/{rule_id}", response_model=Rule)
    async def read_rule(rule_id: str):
        return get_rule(rule_id)

    @app.put("/api/rules/{rule_id}", response_model=Rule)
    async def update_rule(rule_id: str, body: RuleCreate):
        get_rule(rule_id)
        try:
            return rules.update(rule_id, body)
        except StoreError as exc:
            raise _err(500, "storage_error", "could not save rule") from exc

    @app.delete("/api/rules/{rule_id}", status_code=204)
    async def delete_rule(rule_id: str):
        get_rule(rule_id)
        try:
            rules.delete(rule_id)
        except StoreError as exc:
            raise _err(500, "storage_error", "could not delete rule") from exc
        return Response(status_code=204)

    @app.get("/api/alerts", response_model=AlertsPage)
    async def list_alerts(
        status: str | None = None,
        rule_id: str | None = None,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = None,
    ):
        if status not in (None, "new", "ack"):
            raise HTTPException(422, "invalid status")
        if cursor is not None and not ALERT_ID.fullmatch(cursor):
            raise _err(400, "invalid_cursor", "malformed cursor")
        items, next_cursor = alerts.list(status=status, rule_id=rule_id, limit=limit, cursor=cursor)
        return {"items": items, "next_cursor": next_cursor, "new_total": alerts.count_new()}

    def get_alert(alert_id: str):
        alert = alerts.get(alert_id) if ALERT_ID.fullmatch(alert_id) else None
        if alert is None:
            raise _err(404, "alert_not_found", "alert not found")
        return alert

    @app.get("/api/alerts/{alert_id}", response_model=Alert)
    async def read_alert(alert_id: str):
        return get_alert(alert_id)

    @app.post("/api/alerts/{alert_id}/ack", response_model=Alert)
    async def ack_alert(alert_id: str):
        get_alert(alert_id)
        try:
            return alerts.ack(alert_id)
        except StoreError as exc:
            raise _err(500, "storage_error", "could not acknowledge alert") from exc

    @app.get("/api/alerts/{alert_id}/evidence/{ev_id}")
    async def evidence(alert_id: str, ev_id: str):
        alert = get_alert(alert_id)
        if not EVIDENCE_ID.fullmatch(ev_id) or not any(
            isinstance(item, dict) and item.get("id") == ev_id for item in alert.event.get("evidence", [])
        ):
            raise _err(404, "evidence_not_found", "evidence not found")
        try:
            blob = await layer.get_evidence(alert.event_id, ev_id)
        except LayerNotFound as exc:
            raise _err(404, exc.code or "evidence_not_found", "evidence not found") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected evidence request") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        evidence_item = next(item for item in alert.event["evidence"] if item.get("id") == ev_id)
        digest = hashlib.sha256(blob.content).hexdigest()
        expected = evidence_item.get("sha256")
        if expected and digest != expected:
            raise _err(502, "evidence_integrity_error", "evidence hash does not match event")
        return Response(blob.content, media_type=blob.media_type, headers={
            "X-Sha256": digest,
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/api/alerts/{alert_id}/context")
    async def alert_context(alert_id: str):
        alert = get_alert(alert_id)
        try:
            body = await layer.event_context(alert.event_id)
        except LayerNotFound as exc:
            raise _err(404, "context_not_found", "no context for this event") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected context request") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        if not isinstance(body, dict):
            raise _err(502, "layer_bad_response", "unexpected context response")
        return body

    @app.get("/api/facilities")
    async def facilities(
        bbox: str | None = None,
        kind: list[str] = Query(default=[]),
        limit: int = Query(500, ge=1, le=500),
    ):
        box = _parse_bbox(bbox)
        kinds: list[str] = []
        for item in kind:
            if item not in FACILITY_KINDS:
                raise _err(422, "invalid_kind", "kind must be hospital, police or fire_station")
            if item not in kinds:
                kinds.append(item)
        try:
            body = await layer.list_facilities(bbox=box, kinds=kinds or None, limit=limit)
        except LayerNotFound as exc:
            raise _err(502, "facilities_unsupported", "layer has no facilities API") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected facilities request") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise _err(502, "layer_bad_response", "unexpected facilities response")
        return body

    @app.get("/api/hazards/geojson")
    async def hazards_geojson(
        kind: list[str] = Query(default=[]),
        hazard_status: list[str] = Query(default=[], alias="status"),
        limit: int = Query(HAZARD_ITEM_CAP, ge=1, le=HAZARD_ITEM_CAP),
    ):
        kinds: list[str] = []
        for item in kind:
            if item not in HAZARD_KINDS:
                raise _err(422, "invalid_kind", "kind must be wildfire, burnt_area, flood or other")
            if item not in kinds:
                kinds.append(item)
        statuses: list[str] = []
        for item in hazard_status:
            if item not in HAZARD_STATUSES:
                raise _err(422, "invalid_status", "status must be active, recent or past")
            if item not in statuses:
                statuses.append(item)
        try:
            body = await layer.hazards_geojson(kinds=kinds or None, statuses=statuses or None, limit=limit)
        except LayerNotFound as exc:
            raise _err(502, "hazards_unsupported", "layer has no hazards API") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected hazards request") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        if not isinstance(body, dict) or body.get("type") != "FeatureCollection" or not isinstance(body.get("features"), list):
            raise _err(502, "layer_bad_response", "unexpected hazards response")
        features = body["features"]
        cut = len(features) > HAZARD_ITEM_CAP
        body = {**body, "features": features[:HAZARD_ITEM_CAP], "truncated": body.get("truncated") is True or cut}
        return JSONResponse(content=body, headers={"Cache-Control": "no-store"})

    async def _live_proxy(call, bbox: str | None, site: str | None, pattern, site_code: str, site_label: str):
        if bbox is None and not site:
            raise _err(422, "missing_filter", "give a bbox or a site id")
        if site is not None and not pattern.match(site):
            raise _err(422, site_code, f"invalid {site_label} id")
        box = _parse_bbox(bbox) if bbox is not None else None
        try:
            body = await call(box, site.upper() if site else None)
        except LayerNotFound as exc:
            if exc.code in ("airfield_not_found", "port_not_found"):
                raise _err(404, exc.code, exc.message or "site not found") from exc
            raise _err(502, "live_unsupported", "layer has no live positions API") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected live positions request") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise _err(502, "layer_bad_response", "unexpected live positions response")
        body = {**body, "items": body["items"][:LIVE_ITEM_CAP]}
        return JSONResponse(content=body, headers={"Cache-Control": "no-store"})

    @app.get("/api/live/aircraft")
    async def live_aircraft(
        bbox: str | None = None,
        airfield: str | None = None,
        max_age_s: int = Query(120, ge=1, le=3600),
    ):
        return await _live_proxy(
            lambda box, site: layer.live_aircraft(bbox=box, airfield=site, max_age_s=max_age_s),
            bbox, airfield, LIVE_AIRFIELD_ID, "invalid_airfield", "airfield",
        )

    @app.get("/api/live/vessels")
    async def live_vessels(
        bbox: str | None = None,
        port: str | None = None,
        max_age_s: int = Query(600, ge=1, le=3600),
    ):
        return await _live_proxy(
            lambda box, site: layer.live_vessels(bbox=box, port=site, max_age_s=max_age_s),
            bbox, port, LIVE_PORT_ID, "invalid_port", "port",
        )

    @app.get("/api/stream")
    async def stream(request: Request, last_event_id: str | None = Header(None, alias="Last-Event-ID")):
        return StreamingResponse(
            sse_frames(broker, alerts, last_event_id=last_event_id,
                       is_disconnected=request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/status", response_model=StatusOut)
    async def status():
        sync = layer_sync.status()
        return {
            "layer_url": settings.layer_url,
            "layer_connected": sync.connected,
            "subscription_id": layer_sync.subscription_id,
            "last_webhook_at": sync.last_webhook_at,
            "last_backfill_at": sync.last_backfill_at,
            "last_error": sync.last_error,
            "rules_total": len(rules.list()),
            "alerts_new": alerts.count_new(),
            "slack_configured": slack is not None,
        }

    @app.post("/api/sync")
    async def sync_now():
        try:
            result = await layer_sync.backfill()
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc
        except LayerRejected as exc:
            raise _err(502, "layer_rejected", "layer rejected sync request") from exc
        except StoreError as exc:
            raise _err(500, "storage_error", "could not persist sync state") from exc
        return {"fetched": result.fetched, "processed": result.processed,
                "new_alerts": result.new_alerts, "truncated": result.truncated}

    @app.post("/hooks/layer")
    async def hook(request: Request):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_HOOK_BYTES:
            raise _err(413, "payload_too_large", "webhook body exceeds 2 MiB")
        raw = await request.body()
        if len(raw) > MAX_HOOK_BYTES:
            raise _err(413, "payload_too_large", "webhook body exceeds 2 MiB")
        secret = layer_sync.secret
        if secret is None:
            raise _err(503, "subscription_not_ready", "webhook secret not established yet")
        signature = request.headers.get("X-Signature")
        if not verify_signature(secret, raw, signature):
            logger.warning("Rejected webhook signature from %s", request.client.host if request.client else "unknown")
            raise _err(401, "invalid_signature", "missing or invalid X-Signature")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("event"), dict):
            raise _err(400, "invalid_payload", "expected {subscription_id, delivery_id, event}")
        layer_sync.note_webhook()
        result = engine.handle_event(body["event"], source="webhook")
        status_value = {"processed": "processed", "duplicate": "duplicate", "invalid": "ignored"}[result.status]
        return {"status": status_value, "alerts": len(result.alerts)}

    def site_kind(kind: str) -> str:
        if kind not in ("airfields", "ports"):
            raise _err(404, "unknown_site_kind", "unknown site kind")
        return kind

    @app.get("/api/sites/overview")
    async def sites_overview():
        airfields, ports, status = await asyncio.gather(
            layer.list_sites("airfields"), layer.list_sites("ports"), layer.layer_status(),
            return_exceptions=True)
        for failure in (airfields, ports):
            if isinstance(failure, LayerRejected):
                raise _err(502, "layer_rejected", "layer rejected sites request")
            if isinstance(failure, BaseException):
                if isinstance(failure, asyncio.CancelledError):
                    raise failure
                raise _err(502, "layer_unavailable", "layer is unavailable")
        if isinstance(status, asyncio.CancelledError):
            raise status
        status_error = None
        if isinstance(status, BaseException):
            status_error = "status unavailable"
            status = None
        return merge_overview(airfields, ports, status, status_error)

    @app.get("/api/sites/catalog/{kind}")
    async def sites_catalog(
        kind: str,
        q: str | None = Query(None, max_length=60),
        country: str | None = Query(None, min_length=2, max_length=2),
        limit: int = Query(20, ge=1, le=50),
    ):
        site_kind(kind)
        try:
            return await layer.site_catalog(kind, q=q, country=country, limit=limit)
        except LayerRejected as exc:
            raise _site_error(exc) from exc
        except LayerNotFound as exc:
            raise _err(502, "layer_rejected", "layer has no catalog for this kind") from exc
        except LayerUnavailable as exc:
            raise _err(502, "layer_unavailable", "layer is unavailable") from exc

    @app.post("/api/sites/{kind}", status_code=201)
    async def add_site(kind: str, payload: dict[str, Any] = Body(...)):
        site_kind(kind)
        model_cls = AirfieldAdd if kind == "airfields" else PortAdd
        try:
            model = model_cls.model_validate(payload)
        except ValidationError as exc:
            first = exc.errors(include_url=False, include_context=False, include_input=False)
            raise HTTPException(422, [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in first]) from exc
        try:
            return await layer.add_site(kind, to_layer_body(model))
        except LayerError as exc:
            raise _site_error(exc) from exc

    @app.delete("/api/sites/{kind}/{ident}", status_code=204)
    async def remove_site(kind: str, ident: str):
        site_kind(kind)
        pattern = AIRFIELD_ID if kind == "airfields" else LOCODE_ID
        ident = ident.upper()
        if not pattern.fullmatch(ident):
            raise _err(404, "site_not_found", "site not found")
        try:
            await layer.remove_site(kind, ident)
        except LayerError as exc:
            raise _site_error(exc) from exc
        return Response(status_code=204)

    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")
    return app
