import logging
from datetime import UTC, datetime, timedelta

import pytest

from seclayer.airfields import MONITORED
from seclayer.config import Settings
from seclayer.ingest.poller import LivePoller
from seclayer.ingest.providers import FetchResult, ReadsbProvider, Unavailable
from seclayer.ingest.settings import IngestSettings
from seclayer.live_runner import LiveRunner, LiveRunnerConfig
from seclayer.sites import SiteRegistry, load_airfield_catalog

BASE = datetime(2026, 11, 28, 12, tzinfo=UTC)


class Clock:
    """Fake clock: wall time follows the monotonic counter."""

    def __init__(self):
        self._t = 0.0
        self.sleeps = []

    def now(self):
        return BASE + timedelta(seconds=self._t)

    def monotonic(self):
        return self._t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._t += seconds


class Recorder(ReadsbProvider):
    """Records every fetch; advances the clock by `cost_s`; raises Unavailable for names in `fail`."""

    def __init__(self, clock, cost_s=0.0):
        super().__init__("stub", "https://invalid/{lat}/{lon}/{radius}", "test", min_gap_s=0)
        self.clock, self.cost_s = clock, cost_s
        self.seen: list[tuple[str, float]] = []
        self.fail: set[str] = set()

    def fetch_point(self, point, client):
        self.seen.append((point.name, point.radius_nm))
        self.clock._t += self.cost_s
        if point.name in self.fail:
            raise Unavailable("down")
        ac = [{"hex": "abc123", "lat": point.lat, "lon": point.lon, "alt_baro": 3000, "gs": 200,
               "track": 90, "flight": "TST1", "seen_pos": 1}]
        return FetchResult(self.name, point, 1_795_000_000_000 + int(self.clock._t * 1000), ac, None, 200, 0.01,
                           self.clock.now())

    def names(self):
        out, self.seen = [n for n, _ in self.seen], []
        return out


def make(tmp_path, *, cost_s=0.0, interval_s=None, registry=None, config=None):
    clock = Clock()
    prov = Recorder(clock, cost_s)
    reg = registry or SiteRegistry(tmp_path / "sites.json")
    cfg = config or LiveRunnerConfig(interval_s=interval_s)
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), cfg, providers=[prov], clock=clock, registry=reg)
    runner._app = object()
    runner._poller = LivePoller([], runner.providers, runner.ingest_settings, tmp_path, clock=clock)
    detected = []
    runner._detect = lambda now, intervals=None: detected.append(intervals)
    return runner, prov, clock, detected


def test_add_airfield_mid_run_polled_next_cycle(tmp_path):
    runner, prov, _, _ = make(tmp_path)
    runner._cycle()
    assert prov.names() == list(MONITORED)
    runner.registry.add_airfield("EFHK")
    runner._cycle()
    names = prov.names()
    assert len(names) == 8 and "EFHK" in names
    st = runner.airfield_poll_status()["EFHK"]
    assert st["ok"] is True and st["provider"] == "stub"
    runner._poller.client.close()


def test_remove_airfield_stops_polling_and_drops_chain_and_status(tmp_path):
    runner, prov, clock, _ = make(tmp_path)
    runner._cycle()
    clock._t += 1
    runner._cycle()
    assert "EKCH" in runner._chain
    runner.registry.remove_airfield("EKCH")
    prov.names()
    runner._cycle()
    assert "EKCH" not in prov.names()
    assert "EKCH" not in runner._chain and "EKCH" not in runner.airfield_poll_status()
    assert "EBBR" in runner._chain
    runner._poller.client.close()


def test_per_airfield_radius_used(tmp_path):
    runner, prov, _, _ = make(tmp_path)
    runner.registry.add_airfield("EFHK", radius_nm=25)
    runner._cycle()
    radii = dict(prov.seen)
    assert radii["EFHK"] == 25 and radii["EKCH"] == 40
    assert runner.airfield_poll_status()["EFHK"]["radius_nm"] == 25
    runner._poller.client.close()


class FakeRegistry:
    def __init__(self, sites):
        self.sites, self._rev, self.calls = sites, 1, []

    @property
    def revision(self):
        self.calls.append("revision")
        return self._rev

    def list_airfields(self):
        self.calls.append("list")
        return list(self.sites)

    def get_airfield(self, icao):
        return next((s for s in self.sites if s.icao == icao), None)

    def add_airfield(self, *a, **k):
        raise AssertionError("not expected")


def test_no_resync_when_revision_unchanged(tmp_path):
    fake = FakeRegistry(SiteRegistry(tmp_path / "other.json").list_airfields())
    runner, _, _, _ = make(tmp_path, registry=fake)
    for _ in range(3):
        runner._cycle()
    assert fake.calls.count("list") == 1
    fake._rev = 2
    runner._cycle()
    assert fake.calls.count("list") == 2
    assert fake.calls[:4] == ["revision", "list", "revision", "revision"]
    for i, c in enumerate(fake.calls):
        if c == "list":
            assert fake.calls[i - 1] == "revision"
    runner._poller.client.close()


def test_poller_state_survives_set_points(tmp_path):
    runner, _, _, _ = make(tmp_path)
    runner._cycle()
    poller = runner._poller
    poller._state["stub"].cooldown_until = 12345.0
    n_dedupe = len(poller.deduper)
    assert n_dedupe > 0
    runner.registry.add_airfield("EFHK")
    runner._sync_points()
    assert runner._poller is poller
    assert poller._state["stub"].cooldown_until == 12345.0 and len(poller.deduper) == n_dedupe
    assert len(poller.points) == 8
    poller.client.close()


def test_seed_airfield_flag_adds_missing_and_keeps_existing(tmp_path, caplog):
    cfg = LiveRunnerConfig(("EFHK", "EKCH"), radius_nm=30)
    runner, _, _, _ = make(tmp_path, config=cfg)
    reg = runner.registry
    efhk = reg.get_airfield("EFHK")
    assert efhk.radius_nm == 30 and efhk.source == "catalog"
    assert reg.get_airfield("EKCH").radius_nm == 40
    assert len(reg.list_airfields()) == 8
    with pytest.raises(ValueError):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("ZZZZ",)), registry=reg)
    with pytest.raises(ValueError, match="radius_nm"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(radius_nm=500), registry=reg)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "sites.json").write_text("{not json")
    corrupt = SiteRegistry(bad / "sites.json")
    assert corrupt.corrupt
    with caplog.at_level(logging.WARNING):
        LiveRunner(Settings(data_dir=bad), IngestSettings(), LiveRunnerConfig(("EFHK",)),
                   providers=[Recorder(Clock())], registry=corrupt)
    assert "could not seed airfield EFHK" in caplog.text
    runner._poller.client.close()


def test_status_shape_and_failure_counting(tmp_path):
    runner, prov, clock, _ = make(tmp_path)
    assert runner.airfield_poll_status() == {}
    prov.fail = {"EBBR"}
    runner._cycle()
    st = runner.airfield_poll_status()["EBBR"]
    assert st["ok"] is False and st["consecutive_failures"] == 1 and st["provider"] is None
    assert "EBBR" not in runner._chain
    clock._t += 100  # past the provider backoff
    runner._cycle()
    assert runner.airfield_poll_status()["EBBR"]["consecutive_failures"] == 2
    assert "EBBR" not in runner._chain
    prov.fail = set()
    clock._t += 100
    runner._cycle()
    st = runner.airfield_poll_status()["EBBR"]
    assert st["ok"] is True and st["consecutive_failures"] == 0 and st["rows_new"] is not None
    assert st["last_success_at"] is not None and st["last_poll_at"] is not None
    snap = runner.airfield_poll_status()
    snap["EBBR"]["ok"] = "mutated"
    snap.clear()
    assert runner.airfield_poll_status()["EBBR"]["ok"] is True
    runner._poller.client.close()


def test_slow_cycle_warning(tmp_path, caplog):
    runner, prov, clock, _ = make(tmp_path, cost_s=40.0, interval_s=30)
    for icao in list(MONITORED)[1:]:
        runner.registry.remove_airfield(icao)
    ticks = []

    def stop_after_two():
        ticks.append(1)
        if len(ticks) >= 2:
            runner._stop.set()

    runner._maybe_demo_replay = stop_after_two
    with caplog.at_level(logging.WARNING):
        runner._run()
    assert len(ticks) == 2
    assert caplog.text.count("longer than interval_s") == 1


def _many(tmp_path, n=25, **kw):
    runner, prov, clock, detected = make(tmp_path, cost_s=2.0, interval_s=15, **kw)
    extra = [c for c in load_airfield_catalog() if runner.registry.get_airfield(c) is None]
    for icao in extra[: n - len(runner.registry.list_airfields())]:
        runner.registry.add_airfield(icao)
    assert len(runner.registry.list_airfields()) == n
    return runner, prov, clock, detected


def test_chain_survives_slow_cycles(tmp_path):
    runner, _, _, detected = _many(tmp_path)
    runner._cycle()
    runner._cycle()
    assert len(detected) == 2
    assert all(detected[0][k] == [] for k in detected[0])
    assert len(detected[1]) == 25 and all(v for v in detected[1].values())
    runner._poller.client.close()


def test_real_outage_still_breaks_chain(tmp_path):
    runner, prov, clock, detected = _many(tmp_path)
    runner._cycle()
    runner._cycle()
    clock._t += 600
    runner._cycle()
    assert all(v == [] for v in detected[2].values())
    assert len(runner._chain) == 25  # chain restarts at the success
    runner._cycle()
    assert all(v for v in detected[3].values())
    # a failing airfield loses its chain (failure pops it; provider cooldown also hits later ones)
    prov.fail = {"EKCH"}
    clock._t += 100
    runner._cycle()
    prov.fail = set()
    runner._cycle()
    assert detected[-1]["EKCH"] == []
    runner._poller.client.close()


def test_empty_registry_skips_airport_detector_but_runs_watchlist(tmp_path, monkeypatch):
    import polars as pl
    import seclayer.live_runner as lr

    runner, _, _, _ = make(tmp_path)
    del runner._detect  # use the real one
    for site in runner.registry.list_airfields():
        runner.registry.remove_airfield(site.icao)
    runner._sync_points()
    assert runner._sites == {}
    calls = []
    monkeypatch.setattr(lr, "run_window", lambda *a, **k: calls.append("window"))
    monkeypatch.setattr(lr, "run_detection", lambda *a, **k: calls.append("watch"))
    monkeypatch.setattr("seclayer.ingest.writer.scan_states",
                        lambda *a, **k: pl.DataFrame({"source": []}, schema={"source": pl.String}).lazy())
    state = type("S", (), {"event_store": object(), "dispatcher": type("D", (), {"dispatch": lambda s, e: None})(),
                           "evidence_store": None})()
    runner._app = type("A", (), {"state": state})()
    runner._watchlist = pl.DataFrame()
    runner._detect(BASE, {})
    assert calls == ["watch"]
    runner._poller.client.close()


def test_main_shares_registry_with_app(tmp_path, monkeypatch):
    import seclayer.live_runner as lr
    from seclayer.config import get_settings

    monkeypatch.setenv("SECLAYER_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    got = {}
    monkeypatch.setattr(lr, "create_app", lambda settings, **kw: got.update(kw) or object())
    monkeypatch.setattr(lr, "LiveRunner", _Spy(got))
    monkeypatch.setattr(lr.uvicorn, "run", lambda *a, **k: None)
    try:
        assert lr.main(["--airfield", "EFHK"]) == 0
    finally:
        get_settings.cache_clear()
    assert got["site_registry"] is got["runner"].registry


class _Spy:
    def __init__(self, got):
        self.got = got

    def __call__(self, *a, **k):
        runner = LiveRunner(*a, **k)
        self.got["runner"] = runner
        return runner
