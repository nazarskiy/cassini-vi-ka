import copy
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from seclayer.ingest.ais.client import make_client
from seclayer.ingest.ais.poller import AisPoller
from seclayer.ingest.ais.settings import AisSettings

FIXTURES = Path(__file__).parents[2] / "fixtures" / "ais"
LOCATIONS = json.loads((FIXTURES / "locations_sample.json").read_text())
VESSELS = json.loads((FIXTURES / "vessels_sample.json").read_text())
BASE = datetime(2026, 11, 28, 14, 7, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network access in test")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", boom)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", boom)


class FakeClock:
    def __init__(self, stop=None):
        self.t = 0.0
        self.sleeps = []
        self.on_sleep = None
        self.stop = stop

    def now(self):
        return BASE + timedelta(seconds=self.t)

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds
        if self.on_sleep:
            self.on_sleep()


class Server:
    """Mutable mock of Digitraffic; records requests. `loc`/`ves` are bodies or callables returning a Response."""

    def __init__(self):
        self.loc = copy.deepcopy(LOCATIONS)
        self.ves = copy.deepcopy(VESSELS)
        self.loc_resp = None  # httpx.Response-factory override
        self.ves_resp = None
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/locations"):
            return self.loc_resp() if self.loc_resp else httpx.Response(200, json=self.loc)
        if path.endswith("/vessels"):
            return self.ves_resp() if self.ves_resp else httpx.Response(200, json=self.ves)
        return httpx.Response(404)

    def locs(self):
        return [r for r in self.requests if r.url.path.endswith("/locations")]

    def vess(self):
        return [r for r in self.requests if r.url.path.endswith("/vessels")]


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def settings():
    return AisSettings()


@pytest.fixture
def mkpoller(tmp_path, server, clock, settings):
    made = []

    def make(data_dir=None, **overrides):
        s = settings.model_copy(update=overrides) if overrides else settings
        client = make_client(s, transport=httpx.MockTransport(server))
        p = AisPoller(s, data_dir or tmp_path / "data", client=client, clock=clock)
        made.append(client)
        return p

    yield make
    for c in made:
        c.close()
