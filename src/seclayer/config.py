"""Settings loaded from environment variables and .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # an empty "KEY=" counts as unset
    )

    data_dir: Path = Path("data")  # SECLAYER_DATA_DIR
    api_key: SecretStr | None = None  # SECLAYER_API_KEY; the X-API-Key value (T11)
    # plain names, no SECLAYER_ prefix
    cdse_client_id: str | None = Field(None, validation_alias="CDSE_CLIENT_ID")
    cdse_client_secret: SecretStr | None = Field(None, validation_alias="CDSE_CLIENT_SECRET")
    host: str = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8000
    # SECLAYER_MCP_ALLOWED_HOSTS: comma-separated Host values (e.g. "127.0.0.1:*,demo.example.com").
    # Unset -> MCP DNS-rebinding protection is off (the endpoint still requires X-API-Key).
    mcp_allowed_hosts: Annotated[list[str] | None, NoDecode] = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # A2A agent interface (T16). Public base URL clients use; default derived from host/port.
    a2a_public_url: str | None = None  # SECLAYER_A2A_PUBLIC_URL
    a2a_max_watches: Annotated[int, Field(ge=1, le=1000)] = 100  # SECLAYER_A2A_MAX_WATCHES
    a2a_watch_ttl_s: Annotated[float, Field(gt=0)] = 3600.0  # SECLAYER_A2A_WATCH_TTL_S
    max_airfields: Annotated[int, Field(ge=1, le=100)] = 25  # SECLAYER_MAX_AIRFIELDS
    max_ports: Annotated[int, Field(ge=1, le=500)] = 50  # SECLAYER_MAX_PORTS

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, v: Path) -> Path:
        return v.expanduser().resolve()

    @field_validator("mcp_allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, v: Any) -> Any:
        if isinstance(v, str):
            hosts = [h.strip() for h in v.split(",") if h.strip()]
            return hosts or None
        return v

    @field_validator("a2a_public_url", mode="after")
    @classmethod
    def _strip_public_url(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else v

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v

    @property
    def events_dir(self) -> Path:
        return self.data_dir / "events"

    @property
    def evidence_dir(self) -> Path:
        return self.data_dir / "evidence"


@lru_cache
def get_settings() -> Settings:
    return Settings()
