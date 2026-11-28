"""Console settings (env prefix CONSOLE_)."""

import logging
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def _check_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"must be an http(s) URL with a host, got {value!r}")
    return value.rstrip("/")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONSOLE_", extra="ignore")

    layer_url: str = "http://127.0.0.1:8000"
    layer_api_key: SecretStr | None = None
    alerts_url: str = "http://127.0.0.1:8100"
    public_url: str = "http://127.0.0.1:8300"
    layer_data_dir: Path | None = None
    host: str = "127.0.0.1"
    port: int = 8300
    traffic_buffer: int = Field(500, ge=10, le=5000)

    @field_validator("layer_url", "alerts_url", "public_url")
    @classmethod
    def _urls(cls, v: str) -> str:
        return _check_url(v)

    @field_validator("layer_data_dir")
    @classmethod
    def _resolve(cls, v: Path | None) -> Path | None:
        return v.expanduser().resolve() if v is not None else None


def warn_if_exposed(settings: Settings, logger: logging.Logger) -> bool:
    """Log the loopback warning for a non-loopback bind host; True when it was logged."""
    if settings.host in LOOPBACK_HOSTS:
        return False
    logger.warning(
        "devconsole has no authentication and injects the layer API key; bind only to localhost"
    )
    return True


def log_startup(settings: Settings, logger: logging.Logger) -> None:
    logger.info(
        "devconsole layer=%s alerts=%s public=%s key_configured=%s data_dir_configured=%s",
        settings.layer_url,
        settings.alerts_url,
        settings.public_url,
        settings.layer_api_key is not None,
        settings.layer_data_dir is not None,
    )
    warn_if_exposed(settings, logger)
