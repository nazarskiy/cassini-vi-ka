import functools
import os
import threading
import time

import pytest
import uvicorn

from seclayer.a2a_agent.mount import mount_a2a
from seclayer.api.app import create_app
from seclayer.config import Settings, get_settings

API_KEY = "test-key-0123456789"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY)


@pytest.fixture
def build_a2a_app():
    apps = []

    def _build(settings: Settings, facility_store=None, hazard_store=None, **mount_kw):
        apps.append(create_app(settings, facility_store=facility_store, hazard_store=hazard_store, extensions=[functools.partial(mount_a2a, **mount_kw)]))
        return apps[-1]

    yield _build
    for a in apps:
        a.state.dispatcher.close(0.1)


@pytest.fixture
def app(build_a2a_app, settings):
    return build_a2a_app(settings)


@pytest.fixture
def live_server():
    """Start a FastAPI app on 127.0.0.1 with a free port; yields base_url. Function-scoped."""
    started = []

    def _start(app) -> str:
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline and thread.is_alive(), "uvicorn did not start"
            time.sleep(0.02)
        started.append((server, thread))
        return f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    yield _start
    for server, thread in started:
        server.should_exit = True
        thread.join(10)
