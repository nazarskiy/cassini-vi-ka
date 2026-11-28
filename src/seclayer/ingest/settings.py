"""Ingest settings (env prefix SECLAYER_INGEST_), same options as seclayer.config.Settings."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class IngestSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_INGEST_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    # CSV in preference order; a str because pydantic-settings would JSON-decode a list. Parsed in build_providers.
    providers: str = "adsb.fi,adsb.lol"
    interval_s: float = 15.0  # target cycle time (all points once); flush happens every cycle
    request_timeout_s: float = 10.0
    user_agent: str = "seclayer-ingest/0.1"  # generic, no personal data
    adsblol_api_key: SecretStr | None = None  # header x-api-key, only sent to adsb.lol
    quota_reserve: int = 20  # a provider reporting remaining <= reserve is cooled down until reset
    dedupe_min_dt_ms: int = 1000
    max_seen_pos_s: float = 60.0  # drop positions older than this
    backoff_max_s: float = 120.0  # cap for Unavailable backoff
