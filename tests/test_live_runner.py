from datetime import UTC, datetime

import pytest

from seclayer.config import Settings
from seclayer.ingest.settings import IngestSettings
from seclayer.ingest.poller import LivePoller
from seclayer.ingest.providers import Point, ReadsbProvider
from seclayer.live_runner import LiveRunner, LiveRunnerConfig, _DispatchStore
from seclayer.models import new_event_id
from seclayer.store import EventStore
from seclayer.testing import make_event


def test_default_config_has_no_seed_airfields_and_registry_seeds_monitored(tmp_path):
    from seclayer.airfields import MONITORED

    assert LiveRunnerConfig().airfields == ()
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(),
                        providers=[_stub_provider()], clock=_FakeClock())
    runner._poller = LivePoller([], runner.providers, runner.ingest_settings, tmp_path, clock=runner.clock)
    runner._sync_points()
    assert [p.name for p in runner._poller.points] == list(MONITORED)
    runner._poller.client.close()


def test_invalid_airfields_fail_fast(tmp_path):
    with pytest.raises(ValueError, match="unknown airfield"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("BOGUS",)))
    with pytest.raises(ValueError, match="unknown airfield"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("ZZZZ",)))


def test_append_new_returns_only_events_committed_under_lock(tmp_path):
    store = EventStore(tmp_path / "events")
    when = datetime(2026, 11, 28, 12, tzinfo=UTC)
    event = make_event(id=new_event_id(when), detected_at=when)

    assert store.append_new([event]) == [event]
    assert store.append_new([event]) == []
    assert store.append([event]) == 0
    assert isinstance(store.append([]), int)


def test_dispatch_adapter_captures_exact_committed_events(tmp_path):
    store = EventStore(tmp_path / "events")
    adapter = _DispatchStore(store)
    when = datetime(2026, 11, 28, 12, tzinfo=UTC)
    event = make_event(id=new_event_id(when), detected_at=when)
    assert adapter.append([event]) == 1
    assert adapter.new == [event]
    adapter.new.clear()
    assert adapter.append([event]) == 0
    assert adapter.new == []


def test_flush_status_distinguishes_noop_write_failure_and_status_failure(tmp_path, monkeypatch):
    import seclayer.ingest.poller as poller_module

    poller = LivePoller([Point("TEST", 0, 0, 40)], [ReadsbProvider("test", "https://invalid/{lat}/{lon}/{radius}", "test")],
                        IngestSettings(), tmp_path)
    monkeypatch.setattr(poller_module, "write_status", lambda *_: (_ for _ in ()).throw(OSError("status")))
    poller.flush()
    assert poller.last_flush_ok is True and poller.pending_rows == 0
    poller._buffer = [__import__("polars").DataFrame({"x": [1]})]
    poller._buffer_rows = 1
    monkeypatch.setattr(poller_module, "write_states_atomic", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("state")))
    poller.flush()
    assert poller.last_flush_ok is False and poller.pending_rows == 1
    monkeypatch.setattr(poller_module, "write_states_atomic", lambda *_args, **_kwargs: [])
    poller.flush()
    assert poller.last_flush_ok is True and poller.pending_rows == 0
    poller.client.close()


class _FakeClock:
    def __init__(self):
        self._t = 0.0
        self.sleeps = []

    def now(self):
        return datetime(2026, 11, 28, 12, tzinfo=UTC)

    def monotonic(self):
        return self._t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._t += seconds


class _StubProvider(ReadsbProvider):
    def fetch_point(self, point, client):
        from seclayer.ingest.providers import FetchResult

        ac = [{"hex": "abc123", "lat": point.lat, "lon": point.lon, "alt_baro": 3000, "gs": 200,
               "track": 90, "flight": "TST1", "seen_pos": 1}]
        return FetchResult(self.name, point, 1_795_000_000_000, ac, None, 200, 0.01, self.now_stub())

    @staticmethod
    def now_stub():
        return datetime(2026, 11, 28, 12, tzinfo=UTC)


def _stub_provider():
    return _StubProvider("stub", "https://invalid/{lat}/{lon}/{radius}", "test", min_gap_s=0)


def test_live_runner_constructs_without_injected_clock_and_closes_fast(tmp_path):
    import time

    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",)),
                        providers=[_stub_provider()])
    t0 = time.monotonic()
    runner.close()
    assert time.monotonic() - t0 < 2


def test_live_runner_cycle_flushes_and_detects(tmp_path, monkeypatch):
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",)),
                        providers=[_stub_provider()], clock=_FakeClock())
    detected = []
    monkeypatch.setattr(runner, "_detect", lambda now, intervals=None: detected.append((now, intervals)))
    runner._app = object()
    runner._poller = LivePoller([], runner.providers, runner.ingest_settings, tmp_path, clock=runner.clock)
    runner._sync_points()
    runner._cycle()
    assert len(detected) == 1
    assert runner._poller.pending_rows == 0 and runner._poller.last_flush_ok
    assert list(tmp_path.rglob("*.parquet"))
    runner._poller.client.close()


def test_close_skips_final_detection(tmp_path, monkeypatch):
    import time

    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",), interval_s=1000),
                        providers=[_stub_provider()])
    calls = []
    monkeypatch.setattr(runner, "_detect", lambda *a, **k: calls.append(1))
    runner.start(type("A", (), {"state": None})())
    time.sleep(0.5)  # first cycle runs and detects (stub provider); then the runner sleeps
    n = len(calls)
    t0 = time.monotonic()
    runner.close()
    assert time.monotonic() - t0 < 2
    assert len(calls) == n and runner._thread is None


def _demo_runner(tmp_path, **cfg):
    class Disp:
        def __init__(self): self.calls = []
        def dispatch(self, events): self.calls.append(list(events))
    runner = LiveRunner(Settings(data_dir=tmp_path), IngestSettings(),
                        LiveRunnerConfig(("EKCH",), **cfg), providers=[_stub_provider()], clock=_FakeClock())
    disp = Disp()
    state = type("S", (), {"event_store": EventStore(tmp_path / "events"), "dispatcher": disp, "evidence_store": None})()
    runner._app = type("A", (), {"state": state})()
    runner._poller = LivePoller([], runner.providers, runner.ingest_settings, tmp_path, clock=runner.clock)
    runner._sync_points()
    return runner, disp


def test_demo_replay_off_by_default(tmp_path):
    runner, disp = _demo_runner(tmp_path)
    runner._maybe_demo_replay()
    assert runner._demo_due is None and disp.calls == []
    runner._poller.client.close()


def test_demo_replay_dispatches_once_through_store(tmp_path, caplog):
    import logging
    with caplog.at_level(logging.WARNING):
        runner, disp = _demo_runner(tmp_path, demo_replay="XX-SYN01", demo_replay_delay_s=60)
    assert "DEMO REPLAY ENABLED" in caplog.text
    runner._demo_due = 60.0
    runner._maybe_demo_replay()  # clock at 0: not yet due
    assert disp.calls == []
    runner.clock._t = 61.0
    runner._maybe_demo_replay()
    runner._maybe_demo_replay()  # one-shot: no second fire
    assert len(disp.calls) == 1 and len(disp.calls[0]) == 1
    ev = disp.calls[0][0]
    assert ev.summary.startswith("SYNTHETIC: ") and ev.provenance.run_id.startswith("synthetic-")
    assert ev.subject.registration == "XX-SYN01"
    assert runner._app.state.event_store.query(__import__("seclayer.filters", fromlist=["x"]).EventFilter()).items
    runner._poller.client.close()


def test_demo_replay_repeats_and_rejects_other_registration(tmp_path):
    runner, disp = _demo_runner(tmp_path, demo_replay="XX-SYN01", demo_replay_delay_s=0, demo_replay_every_s=10)
    runner._demo_due = 0.0
    runner._maybe_demo_replay()
    runner.clock._t = 11.0
    runner.clock.now = lambda: datetime(2026, 11, 28, 12, 5, tzinfo=UTC)
    runner._maybe_demo_replay()
    assert len(disp.calls) == 2 and disp.calls[0][0].id != disp.calls[1][0].id
    runner._poller.client.close()
    with pytest.raises(ValueError, match="XX-SYN01"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("EKCH",), demo_replay="N123"),
                   providers=[_stub_provider()])
