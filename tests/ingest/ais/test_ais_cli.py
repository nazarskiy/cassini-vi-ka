import signal
import threading

import httpx
import pytest

import seclayer.ingest.ais.__main__ as cli
from seclayer.ingest.ais.client import make_client


@pytest.fixture
def wired(monkeypatch, server):
    monkeypatch.setattr(cli, "_client_factory", lambda s: make_client(s, transport=httpx.MockTransport(server)))


class FakePoller:
    instances = []

    def __init__(self, settings, data_dir, **kw):
        self.settings, self.data_dir, self.stop = settings, data_dir, threading.Event()
        self.ran = False
        FakePoller.instances.append(self)

    def run(self):
        self.ran = True

    def close(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    FakePoller.instances = []
    monkeypatch.setattr(cli, "AisPoller", FakePoller)
    return FakePoller


def test_once_writes_and_prints(wired, tmp_path, capsys):
    assert cli.main(["--once", "--data-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "positions_new=3 vessels=3"
    assert list((tmp_path / "vessels").rglob("*.parquet"))
    assert (tmp_path / "vessels" / "static.parquet").exists()


def test_once_returns_1_on_failure(wired, server, tmp_path, capsys):
    server.ves_resp = lambda: httpx.Response(500)
    assert cli.main(["--once", "--data-dir", str(tmp_path)]) == 1
    assert "positions_new=3 vessels=0" in capsys.readouterr().out
    server.ves_resp = None
    server.loc_resp = lambda: httpx.Response(500)
    assert cli.main(["--once", "--data-dir", str(tmp_path)]) == 1


def test_data_dir_from_env(wired, tmp_path, monkeypatch):
    monkeypatch.setenv("SECLAYER_DATA_DIR", str(tmp_path / "envdata"))
    assert cli.main(["--once"]) == 0
    assert (tmp_path / "envdata" / "vessels" / "static.parquet").exists()


@pytest.mark.parametrize("bad", [["--interval-s", "0"], ["--interval-s", "abc"], ["--static-interval-s", "-1"]])
def test_bad_args_exit_2(bad):
    with pytest.raises(SystemExit) as ei:
        cli.main(bad)
    assert ei.value.code == 2


def test_flags_static_interval_and_no_from(fake, tmp_path):
    assert cli.main(["--static-interval-s", "5", "--no-from", "--data-dir", str(tmp_path)]) == 0
    s = fake.instances[0].settings
    assert s.static_interval_s == 5 and s.use_from is False and fake.instances[0].ran


def test_env_settings(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("SECLAYER_AIS_POSITIONS_INTERVAL_S", "30")
    cli.main(["--data-dir", str(tmp_path)])
    assert fake.instances[0].settings.positions_interval_s == 30
    cli.main(["--data-dir", str(tmp_path), "--interval-s", "45"])
    assert fake.instances[1].settings.positions_interval_s == 45


def test_sigterm_sets_stop(monkeypatch, tmp_path):
    class Blocking(FakePoller):
        def run(self):
            self.ran = self.stop.wait(5)

    monkeypatch.setattr(cli, "AisPoller", Blocking)
    before = signal.getsignal(signal.SIGTERM)
    import os

    t = threading.Timer(0.2, lambda: os.kill(os.getpid(), signal.SIGTERM))
    t.start()
    assert cli.main(["--data-dir", str(tmp_path)]) == 0
    assert Blocking.instances[-1].ran is True
    assert signal.getsignal(signal.SIGTERM) == before


def test_no_handler_from_non_main_thread(fake, tmp_path):
    before = signal.getsignal(signal.SIGTERM)
    result = []
    th = threading.Thread(target=lambda: result.append(cli.main(["--data-dir", str(tmp_path)])))
    th.start()
    th.join()
    assert result == [0] and signal.getsignal(signal.SIGTERM) == before
