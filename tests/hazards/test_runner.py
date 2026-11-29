import threading
import time

from seclayer.api.app import create_app
from seclayer.config import Settings
from seclayer.hazards.runner import ENV_INTERVAL, HazardsRunner, hazards_extension
from seclayer.live_runner import build_parser


class FakeResult:
    total = 0
    sources: dict = {}


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_run_once_calls_fetch_and_swallows_exceptions(tmp_path):
    calls = []

    def boom(d):
        calls.append(d)
        raise RuntimeError("source down")

    r = HazardsRunner(tmp_path, fetch=boom, start_thread=False)
    r.run_once()  # must not raise
    r.run_once()
    assert calls == [tmp_path, tmp_path]
    ok = HazardsRunner(tmp_path, fetch=lambda d: FakeResult(), start_thread=False)
    ok.run_once()
    ok.start()  # start_thread=False: nothing starts
    assert not ok.alive


def test_thread_runs_periodically_and_close_stops(tmp_path):
    count = []

    def fetch(d):
        count.append(1)
        if len(count) == 1:
            raise RuntimeError("first run fails; the loop goes on")
        return FakeResult()

    r = HazardsRunner(tmp_path, interval_s=0.02, first_delay_s=0.0, fetch=fetch)
    r.start()
    assert r.alive and r._thread.name == "seclayer-hazards" and r._thread.daemon
    assert wait_for(lambda: len(count) >= 3)
    r.close()
    assert not r.alive
    n = len(count)
    time.sleep(0.1)
    assert len(count) == n


def test_close_during_first_delay_never_fetches(tmp_path):
    count = []
    r = HazardsRunner(tmp_path, first_delay_s=30.0, fetch=lambda d: count.append(1))
    r.start()
    r.close()
    assert not r.alive and count == []


def test_extension_sets_state_and_closes_on_shutdown(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv(ENV_INTERVAL, "5")
    settings = Settings(_env_file=None, data_dir=tmp_path, api_key="test-key-0123456789")
    app = create_app(settings, extensions=[hazards_extension(settings)])
    try:
        runner = app.state.hazards_runner
        assert isinstance(runner, HazardsRunner) and runner.interval_s == 5.0
        with TestClient(app):
            assert runner.alive
        assert not runner.alive
    finally:
        app.state.dispatcher.close(0.1)


def test_no_hazards_flag_installs_nothing(tmp_path):
    p = build_parser()
    assert p.parse_args([]).no_hazards is False
    assert p.parse_args(["--no-hazards"]).no_hazards is True
    settings = Settings(_env_file=None, data_dir=tmp_path, api_key="test-key-0123456789")
    app = create_app(settings)  # without the extension: no runner on state
    try:
        assert not hasattr(app.state, "hazards_runner")
    finally:
        app.state.dispatcher.close(0.1)
