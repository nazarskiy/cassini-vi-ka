import os
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient

from seclayer.api.app import create_app
from seclayer.api.baseline_source import BaselineSource
from seclayer.config import Settings, get_settings

API_KEY = "test-key-0123456789"
BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class StubReader:
    """Records its calls and returns a fixed 3-row series (one row with expected == 0)."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, airfield, metric, since, until) -> pl.DataFrame:
        self.calls.append((airfield, metric, since, until))
        return pl.DataFrame(
            {
                "t": [BASE, BASE + timedelta(hours=1), BASE + timedelta(hours=2)],
                "observed": [1.0, 14.0, 3.0],
                "expected": [1.2, 1.2, 0.0],
                "ratio": [0.83, 11.67, None],
            },
            schema={
                "t": pl.Datetime("us", "UTC"),
                "observed": pl.Float64,
                "expected": pl.Float64,
                "ratio": pl.Float64,
            },
        )


@pytest.fixture
def stub_baselines() -> BaselineSource:
    return BaselineSource(read=StubReader(), window_days=90)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY)


@pytest.fixture
def build_app(settings, stub_baselines):
    apps = []

    def _build(s: Settings | None = None, **kw):
        kw.setdefault("baselines", stub_baselines)
        apps.append(create_app(s or settings, **kw))
        return apps[-1]

    yield _build
    for a in apps:  # release each dispatcher's event loop (idempotent if the lifespan already did)
        a.state.dispatcher.close(0.1)


@pytest.fixture
def app(build_app):
    return build_app()


@pytest.fixture
def client(app):
    with TestClient(app, headers={"X-API-Key": API_KEY}, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def anon(app):
    return TestClient(app, raise_server_exceptions=False)  # no key, no lifespan needed


@pytest.fixture
def seed():
    def _seed(app, events) -> int:
        return app.state.event_store.append(list(events))

    return _seed


@pytest.fixture
def recording_sleep():
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    sleep.delays = delays
    return sleep
