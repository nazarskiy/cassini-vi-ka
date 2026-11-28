"""AIS ingest settings (env prefix SECLAYER_AIS_), same options as seclayer.ingest.settings."""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AisSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_AIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    base_url: str = "https://meri.digitraffic.fi/api/ais/v1"
    positions_interval_s: float = 60.0
    static_interval_s: float = 600.0
    request_timeout_s: float = 30.0
    user_agent: str = "seclayer/0.1"  # sent as "Digitraffic-User" and "User-Agent"; generic, no personal data
    backoff_max_s: float = 300.0
    use_from: bool = True  # incremental `from` query on /locations
    from_overlap_s: float = 120.0  # re-request this much before the newest seen t (safety margin)
    retry_after_cap_s: float = 900.0

    # AISStream.io key (T33): read from the environment or .env; SecretStr keeps it out of repr. Empty = unset.
    aisstream_api_key: SecretStr | None = Field(default=None, validation_alias="AISSTREAM_API_KEY", repr=False)
