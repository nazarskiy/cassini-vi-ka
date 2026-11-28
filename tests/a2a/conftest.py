import functools
import os

import pytest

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

    def _build(settings: Settings, **mount_kw):
        apps.append(create_app(settings, extensions=[functools.partial(mount_a2a, **mount_kw)]))
        return apps[-1]

    yield _build
    for a in apps:
        a.state.dispatcher.close(0.1)


@pytest.fixture
def app(build_a2a_app, settings):
    return build_a2a_app(settings)
