"""Settings for the historical ingest (env prefix SECLAYER_HISTORY_)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from seclayer.config import get_settings


class HistorySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_HISTORY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    data_dir: Path = Field(default_factory=lambda: get_settings().data_dir)
    # plain name like CDSE_*; only ever sent to api.github.com
    github_token: SecretStr | None = Field(None, validation_alias="GITHUB_TOKEN")
    radius_km: Annotated[float, Field(ge=1, le=300)] = 100.0
    pad_hours: Annotated[float, Field(ge=0)] = 1.0  # before and after the closure window
    baseline_weeks: Annotated[int, Field(ge=0, le=8)] = 2  # 0 = event slots only
    keep_raw: bool = False  # keep the downloaded .bin.ttf after decoding
    timeout_s: float = 30.0  # httpx read timeout; connect timeout is fixed at 10 s
    max_retries: int = 5  # consecutive attempts without progress, per download call
    user_agent: str = "seclayer-history/0.1"
    signed_url_ttl_s: float = 1800.0
    signed_url_margin_s: float = 180.0

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache" / "history"
