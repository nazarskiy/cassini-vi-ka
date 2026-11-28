import asyncio
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

# src/devconsole may not be on the editable install path yet (pyproject is updated by the orchestrator)
_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from devconsole.app import create_app  # noqa: E402
from devconsole.settings import Settings  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    import os

    for k in list(os.environ):
        if k.startswith("CONSOLE_"):
            monkeypatch.delenv(k)


def default_settings(**over) -> Settings:
    base = dict(
        layer_url="http://layer.test",
        alerts_url="http://alerts.test",
        layer_api_key=SecretStr("srv-key"),
    )
    base.update(over)
    return Settings(**base)


@pytest_asyncio.fixture
async def make_app():
    clients: list[httpx.AsyncClient] = []

    def factory(layer_handler, alerts_handler=None, **settings):
        def dispatch(request: httpx.Request) -> httpx.Response:
            if request.url.host == "alerts.test":
                if alerts_handler is None:
                    return httpx.Response(200, json={"alerts": True})
                return alerts_handler(request)
            return layer_handler(request)

        app = create_app(default_settings(**settings), transport=httpx.MockTransport(dispatch))
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8300"
        )
        clients.append(client)
        return app, client, app.state.traffic

    yield factory
    for c in clients:
        await c.aclose()


async def raw_asgi_get(app, raw_path: bytes, headers=()):
    """Call the ASGI app with an exact raw_path (httpx would normalise dot segments)."""
    from urllib.parse import unquote_to_bytes

    path_bytes, _, query = raw_path.partition(b"?")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": unquote_to_bytes(path_bytes).decode("utf-8", "surrogateescape"),
        "raw_path": path_bytes, "query_string": query, "root_path": "",
        "headers": [(b"host", b"127.0.0.1:8300"), *[(k.lower(), v) for k, v in headers]],
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8300),
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(3600)

    status, hdrs, body = 0, [], b""

    async def send(msg):
        nonlocal status, hdrs, body
        if msg["type"] == "http.response.start":
            status, hdrs = msg["status"], msg["headers"]
        elif msg["type"] == "http.response.body":
            body += msg.get("body", b"")

    await app(scope, receive, send)
    return status, hdrs, body


class _Server:
    def __init__(self, app, port: int) -> None:
        self.port = port
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


def build_fake_layer(state: dict):
    async def sse(request):
        chunks = state.get("chunks") or []

        async def gen():
            try:
                for c in chunks:
                    yield c
                    await asyncio.sleep(0.05)
                if state.get("hang"):
                    while True:
                        yield b": hold\n\n"
                        await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise
            finally:
                state["closed"] = True

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def hello(request):
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route("/v1/sse", sse), Route("/v1/hello", hello)])


@pytest_asyncio.fixture
async def live_console():
    state: dict = {}
    fake = _Server(build_fake_layer(state), _free_port())
    fake.start()
    app = create_app(default_settings(layer_url=f"http://127.0.0.1:{fake.port}"))
    port = _free_port()
    console = _Server(app, port)
    console.start()
    try:
        app.state.fake = state
        yield f"http://127.0.0.1:{port}", app, app.state.traffic
    finally:
        console.stop()
        fake.stop()
