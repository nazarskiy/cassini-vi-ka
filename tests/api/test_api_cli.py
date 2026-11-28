import pytest
import uvicorn
from fastapi import FastAPI

from seclayer.api import __main__ as cli
from seclayer.config import Settings


def test_cli_defaults_overrides_and_bad_port(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, data_dir=tmp_path))
    runs = []

    def fake_run(app, **kw):
        runs.append((app, kw))
        app.state.dispatcher.close(0.1)  # release the dispatcher's event loop

    monkeypatch.setattr(uvicorn, "run", fake_run)

    assert cli.main([]) == 0
    app, kw = runs[-1]
    assert isinstance(app, FastAPI)
    assert (kw["host"], kw["port"], kw["log_level"]) == ("127.0.0.1", 8000, "info")

    assert cli.main(["--host", "0.0.0.0", "--port", "9001", "--log-level", "debug"]) == 0
    _, kw = runs[-1]
    assert (kw["host"], kw["port"], kw["log_level"]) == ("0.0.0.0", 9001, "debug")

    for bad in ("0", "70000"):
        with pytest.raises(SystemExit) as e:
            cli.main(["--port", bad])
        assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    assert len(runs) == 2
