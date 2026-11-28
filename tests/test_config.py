import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from seclayer.config import Settings, get_settings
from seclayer.store import EventStore


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)


def test_defaults(tmp_path):
    s = Settings()
    assert s.data_dir == (tmp_path / "data").resolve()
    assert s.api_key is None and s.cdse_client_id is None and s.cdse_client_secret is None
    assert s.port == 8000 and s.host == "127.0.0.1" and s.log_level == "INFO"


def test_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("SECLAYER_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("SECLAYER_API_KEY", "s3cret-key")
    monkeypatch.setenv("SECLAYER_PORT", "9000")
    s = Settings()
    assert s.data_dir == (tmp_path / "d").resolve()
    assert s.api_key.get_secret_value() == "s3cret-key"
    assert s.port == 9000
    assert "s3cret-key" not in repr(s)


def test_dotenv_file(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("SECLAYER_PORT=9100\nSECLAYER_HOST=0.0.0.0\n")
    s = Settings()
    assert s.port == 9100 and s.host == "0.0.0.0"
    monkeypatch.setenv("SECLAYER_PORT", "9200")
    assert Settings().port == 9200


def test_cdse_plain_names(monkeypatch, tmp_path):
    monkeypatch.setenv("CDSE_CLIENT_ID", "cid")
    monkeypatch.setenv("CDSE_CLIENT_SECRET", "csecret")
    s = Settings()
    assert s.cdse_client_id == "cid"
    assert s.cdse_client_secret.get_secret_value() == "csecret"
    monkeypatch.delenv("CDSE_CLIENT_ID")
    monkeypatch.delenv("CDSE_CLIENT_SECRET")
    (tmp_path / ".env").write_text("CDSE_CLIENT_ID=fromfile\nCDSE_CLIENT_SECRET=fsecret\n")
    s = Settings()
    assert s.cdse_client_id == "fromfile"
    assert s.cdse_client_secret.get_secret_value() == "fsecret"
    (tmp_path / ".env").unlink()
    monkeypatch.setenv("SECLAYER_CDSE_CLIENT_ID", "ignored")
    assert Settings().cdse_client_id is None


def test_empty_value_is_unset(monkeypatch):
    monkeypatch.setenv("SECLAYER_API_KEY", "")
    assert Settings().api_key is None


def test_derived_dirs(tmp_path):
    s = Settings(data_dir=tmp_path / "x")
    assert s.events_dir == s.data_dir / "events"
    assert s.evidence_dir == s.data_dir / "evidence"
    assert not (tmp_path / "x").exists()


def test_log_level_validation():
    assert Settings(log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError):
        Settings(log_level="loud")


def test_get_settings_cached():
    get_settings.cache_clear()
    a = get_settings()
    assert get_settings() is a
    get_settings.cache_clear()
    assert get_settings() is not a
    get_settings.cache_clear()


def test_store_from_settings(tmp_path):
    from seclayer.testing import make_event

    store = EventStore.from_settings(Settings(data_dir=tmp_path))
    assert (tmp_path / "events").is_dir()
    assert store.append([make_event()]) == 1
    assert store.count() == 1


def test_a2a_defaults():
    s = Settings()
    assert s.a2a_public_url is None and s.a2a_max_watches == 100 and s.a2a_watch_ttl_s == 3600.0


def test_a2a_public_url_trailing_slash_stripped():
    assert Settings(a2a_public_url="https://x.example.com/").a2a_public_url == "https://x.example.com"


@pytest.mark.parametrize("bad", [0, 1001])
def test_a2a_max_watches_bounds(bad):
    with pytest.raises(ValidationError):
        Settings(a2a_max_watches=bad)


def test_a2a_watch_ttl_must_be_positive():
    with pytest.raises(ValidationError):
        Settings(a2a_watch_ttl_s=0)


def test_a2a_env_names(monkeypatch):
    monkeypatch.setenv("SECLAYER_A2A_PUBLIC_URL", "http://h:1/")
    monkeypatch.setenv("SECLAYER_A2A_MAX_WATCHES", "7")
    monkeypatch.setenv("SECLAYER_A2A_WATCH_TTL_S", "12.5")
    s = Settings()
    assert (s.a2a_public_url, s.a2a_max_watches, s.a2a_watch_ttl_s) == ("http://h:1", 7, 12.5)
