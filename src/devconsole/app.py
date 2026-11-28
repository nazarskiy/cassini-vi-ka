"""FastAPI app factory for the console."""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from devconsole import __version__, datainspect, hooks, proxy
from devconsole.settings import Settings
from devconsole.traffic import TrafficRecorder

STATIC_DIR = Path(__file__).parent / "static"
KEEPALIVE_S = 15.0


class HostOriginGuard:
    """Rejects foreign Host headers (DNS rebinding) and cross-site writes on /proxy and /console/api."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.allowed = {"127.0.0.1", "localhost", "::1", settings.host.lower(),
                        (urlsplit(settings.public_url).hostname or "").lower()}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (
            scope["path"].startswith("/proxy/") or scope["path"].startswith("/console/api/")
        ):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        try:
            hostname = (urlsplit("//" + host).hostname or "").lower()
        except ValueError:
            hostname = ""
        if hostname not in self.allowed:
            await JSONResponse({"code": "bad_host"}, status_code=421)(scope, receive, send)
            return
        origin = headers.get("origin")
        if origin is not None and scope["method"] not in ("GET", "HEAD"):
            if urlsplit(origin).netloc.lower() != host.lower():
                await JSONResponse({"code": "bad_origin"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    settings = settings or Settings()
    traffic = TrafficRecorder(settings.traffic_buffer)

    def client(base: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base, timeout=httpx.Timeout(10.0, read=None),
            follow_redirects=False, transport=transport,
        )

    layer_client = client(settings.layer_url)
    alerts_client = client(settings.alerts_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _app.state.shutdown = asyncio.Event()
        yield
        _app.state.shutdown.set()
        await layer_client.aclose()
        await alerts_client.aclose()

    app = FastAPI(title="Security Event Layer console", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.traffic = traffic
    app.state.layer_client = layer_client
    app.state.alerts_client = alerts_client
    app.add_middleware(HostOriginGuard, settings=settings)

    @app.get("/console/api/health")
    async def health():
        return {"ok": True}

    @app.get("/console/api/config")
    async def config():
        pub = settings.public_url
        return {
            "layer_url": settings.layer_url,
            "alerts_url": settings.alerts_url,
            "public_url": pub,
            "layer_key_configured": settings.layer_api_key is not None,
            "data_dir_configured": settings.layer_data_dir is not None,
            "push_url_base": f"{pub}/console/hooks/a2a-push/",
            "webhook_url_base": f"{pub}/console/hooks/layer/",
            "version": __version__,
        }

    @app.get("/console/api/traffic")
    async def traffic_list(
        channel: str | None = None,
        upstream: str | None = None,
        tag: str | None = None,
        q: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        include: str | None = Query(None, pattern="^body$"),
    ):
        if include == "body" and limit > 100:
            return JSONResponse(
                {"detail": {"code": "invalid_limit", "message": "limit must be <= 100 with include=body"}},
                status_code=422,
            )
        return {"items": traffic.list(channel=channel, upstream=upstream, tag=tag, q=q,
                                      limit=limit, include_body=include == "body")}

    @app.delete("/console/api/traffic")
    async def traffic_clear():
        return {"removed": traffic.clear()}

    @app.get("/console/api/traffic/stream")
    async def traffic_stream(request: Request):
        q = traffic.subscribe()

        async def gen():
            try:
                yield "retry: 3000\n\n"
                shutdown = getattr(app.state, "shutdown", None) or asyncio.Event()
                while True:
                    get = asyncio.ensure_future(q.get())
                    stop = asyncio.ensure_future(shutdown.wait())
                    try:
                        done, _ = await asyncio.wait({get, stop}, timeout=KEEPALIVE_S,
                                                     return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for t in (get, stop):
                            if not t.done():
                                t.cancel()
                    if get in done:
                        name, data = get.result()
                    elif stop in done:
                        return
                    else:
                        yield ": keepalive\n\n"
                        continue
                    yield f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
            finally:
                traffic.unsubscribe(q)

        return StreamingResponse(
            gen(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/console/api/traffic/{entry_id}")
    async def traffic_get(entry_id: str):
        entry = traffic.get(entry_id)
        if entry is None:
            return JSONResponse({"code": "not_found", "message": "entry not in buffer"}, status_code=404)
        return entry

    app.include_router(proxy.make_router())
    app.include_router(hooks.make_router())
    app.include_router(datainspect.make_router())

    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app
