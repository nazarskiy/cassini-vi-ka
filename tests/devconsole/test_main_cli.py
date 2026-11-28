import pytest

from devconsole import __main__ as cli
from devconsole.settings import warn_if_exposed
import logging


def test_parse_defaults():
    a = cli.parse_args([])
    assert a.host is None and a.port is None


def test_parse_port():
    assert cli.parse_args(["--port", "8301"]).port == 8301
    for bad in ("0", "abc", "70000"):
        with pytest.raises(SystemExit) as e:
            cli.parse_args(["--port", bad])
        assert e.value.code == 2


def test_build_settings(monkeypatch):
    monkeypatch.setenv("CONSOLE_PORT", "8300")
    assert cli.build_settings(cli.parse_args(["--port", "8301"])).port == 8301
    assert cli.build_settings(cli.parse_args([])).port == 8300
    s = cli.build_settings(cli.parse_args(["--host", "0.0.0.0"]))
    assert s.host == "0.0.0.0"
    assert warn_if_exposed(s, logging.getLogger("t")) is True


def test_main_passes_overrides(monkeypatch):
    calls = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: calls.update(kw))
    cli.main(["--port", "8301"])
    assert calls["port"] == 8301 and calls["host"] == "127.0.0.1" and calls["timeout_graceful_shutdown"] == 3
