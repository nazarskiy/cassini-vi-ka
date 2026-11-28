import json
import os
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from seclayer.ingest.poller import LivePoller
from seclayer.ingest.providers import PROVIDER_PRESETS, Point, make_client
from seclayer.ingest.settings import IngestSettings
from seclayer.ingest.status import read_last_ingest_at, read_status
from seclayer.ingest.writer import scan_states

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "live" / "adsbfi_v3_point_lkpr.json").read_text())
BASE_NOW = FIXTURE["now"]
LKPR = Point("LKPR", 50.1008, 14.26, 40)
EKCH = Point("EKCH", 55.6179, 12.656, 40)
FI, LOL = PROVIDER_PRESETS["adsb.fi"], PROVIDER_PRESETS["adsb.lol"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.base = datetime(2026, 11, 27, 23, 13, 36, 600000, tzinfo=UTC)

    def now(self):
        return self.base + timedelta(seconds=self.t)

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)

    def advance(self, s):
        self.t += s


class FixedRng(random.Random):
    def uniform(self, a, b):
        return 1.0


class Net:
    """Mock transport: per-host behaviour, request log with fake-clock timestamps."""

    def __init__(self, clock, fi=None, lol=None):
        self.clock, self.log = clock, []
        self.handlers = {"opendata.adsb.fi": fi or self.ok, "api.adsb.lol": lol or self.ok}

    def body(self):
        # the snapshot time follows the fake clock, so each cycle yields newer positions
        return {**FIXTURE, "now": BASE_NOW + int(self.clock.t * 1000)}

    def ok(self, request, headers=None):
        return httpx.Response(200, json=self.body(), headers=headers or {})

    def __call__(self, request):
        self.log.append((request.url.host, self.clock.t))
        return self.handlers[request.url.host](request)

    def count(self, host):
        return sum(1 for h, _ in self.log if h == host)


def make(tmp_path, net, clock, points=(LKPR,), providers=(FI, LOL), **settings):
    s = IngestSettings(**settings)
    client = make_client(s, transport=httpx.MockTransport(net))
    return LivePoller(list(points), list(providers), s, tmp_path, client=client, clock=clock, rng=FixedRng())


def sources(tmp_path):
    df = scan_states(tmp_path, datetime(2026, 11, 27, tzinfo=UTC), datetime(2026, 11, 29, tzinfo=UTC)).collect()
    return df


def test_poll_flush_and_health(tmp_path):
    clock = FakeClock()
    p = make(tmp_path, Net(clock), clock)
    reports = p.poll_once()
    assert (reports[0].provider, reports[0].rows_in, reports[0].rows_new) == ("adsb.fi", 3, 3)
    assert len(p.flush()) == 1
    df = sources(tmp_path)
    assert df.height == 3 and set(df["source"]) == {"adsb.fi"}
    assert read_last_ingest_at(tmp_path) == clock.now()
    st = read_status(tmp_path)
    assert st is not None and st.polls_ok == 1 and st.last_provider == "adsb.fi"
    assert [x.name for x in st.providers] == ["adsb.fi", "adsb.lol"]


def test_same_fixture_twice_written_once(tmp_path):
    clock = FakeClock()
    net = Net(clock, fi=lambda r: httpx.Response(200, json=FIXTURE))  # identical response every time
    p = make(tmp_path, net, clock)
    p.poll_once(); p.flush(); clock.advance(15)
    second = p.poll_once()
    p.flush()
    assert second[0].rows_new == 0
    assert sources(tmp_path).height == 3


def test_fallback_on_429_then_primary_resumes(tmp_path):
    clock = FakeClock()
    state = {"limited": True}

    def fi(request):
        if state["limited"]:
            return httpx.Response(429, headers={"retry-after": "30"})
        return net.ok(request)

    net = Net(clock, fi=fi)
    p = make(tmp_path, net, clock)
    r1 = p.poll_once()
    assert r1[0].provider == "adsb.lol" and net.count("opendata.adsb.fi") == 1
    state["limited"] = False
    clock.advance(15)
    assert p.poll_once()[0].provider == "adsb.lol"  # still cooling down
    assert net.count("opendata.adsb.fi") == 1
    clock.advance(20)  # past the 30 s Retry-After
    r3 = p.poll_once()
    assert r3[0].provider == "adsb.fi" and net.count("opendata.adsb.fi") == 2
    p.flush()
    assert set(sources(tmp_path)["source"]) == {"adsb.lol", "adsb.fi"}


def test_outage_backoff_and_total_failure(tmp_path):
    clock = FakeClock()
    net = Net(clock, fi=lambda r: httpx.Response(503))
    p = make(tmp_path, net, clock, providers=(FI,))
    for gap, expect_requests in [(0, 1), (1.9, 1), (0.2, 2), (3.5, 2), (0.6, 3), (7.5, 3), (0.6, 4)]:
        # cooldowns after consecutive failures: 2 s, 4 s, 8 s
        clock.advance(gap)
        p.poll_once()
        assert net.count("opendata.adsb.fi") == expect_requests
    # all providers failing
    clock2 = FakeClock()
    net2 = Net(clock2, fi=lambda r: httpx.Response(503), lol=lambda r: httpx.Response(500))
    p2 = make(tmp_path / "b", net2, clock2)
    rep = p2.poll_once()
    assert rep[0].provider is None and p2.polls_failed == 1 and p2.polls_ok == 0
    assert p2.flush() == [] and p2.last_ingest_at is None
    st = read_status(tmp_path / "b")
    assert st is not None and st.last_ingest_at is None and st.polls_failed == 1
    assert {x.state for x in st.providers} == {"cooldown"}


def test_quota_at_reserve_cools_down_until_reset(tmp_path):
    clock = FakeClock()
    quota = {"x-ratelimit-limit": "500", "x-ratelimit-remaining": "20", "x-ratelimit-reset": "3000"}
    net = Net(clock, fi=lambda r: httpx.Response(503), lol=lambda r: net.ok(r, quota))
    p = make(tmp_path, net, clock, quota_reserve=20)
    assert p.poll_once()[0].provider == "adsb.lol"
    clock.advance(1500)
    r = p.poll_once()
    assert r[0].provider is None and net.count("api.adsb.lol") == 1  # skipped, not requested
    assert p.status().providers[1].quota_remaining == 20
    clock.advance(1600)  # past 3000 s since the lol request
    assert p.poll_once()[0].provider == "adsb.lol" and net.count("api.adsb.lol") == 2


def test_min_gap_waits_and_never_burns_fallback(tmp_path):
    clock = FakeClock()
    net = Net(clock)
    p = make(tmp_path, net, clock, points=(LKPR, EKCH))
    reports = p.poll_once()
    assert [r.provider for r in reports] == ["adsb.fi", "adsb.fi"]
    assert net.count("api.adsb.lol") == 0
    times = [t for h, t in net.log]
    assert times[1] - times[0] >= FI.min_gap_s
