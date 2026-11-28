import pytest


@pytest.fixture(autouse=True)
def _no_aisstream_key(monkeypatch):
    """Never let a developer's real key (environment or the repo .env) make a test open a websocket."""
    monkeypatch.delenv("AISSTREAM_API_KEY", raising=False)
    monkeypatch.setattr("seclayer.ingest.ais.aisstream.ENV_FILE", None)
