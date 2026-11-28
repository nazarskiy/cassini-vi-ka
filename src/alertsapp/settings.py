"""Environment-backed settings for the independent alerts application."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AlertsSettings(BaseSettings):
    """Runtime configuration isolated under the ALERTS_ environment prefix."""

    model_config = SettingsConfigDict(
        env_prefix="ALERTS_",
        env_file=".env",
        extra="ignore",
    )

    layer_url: str = "http://127.0.0.1:8000"
    layer_api_key: SecretStr | None = None
    public_url: str = "http://127.0.0.1:8100"
    data_dir: Path = Path("data/alerts-app")
    host: str = "127.0.0.1"
    port: int = Field(8100, ge=1, le=65535)
    slack_webhook_url: SecretStr | None = None
    seed_demo_rules: bool = True
    backfill_interval_s: float = Field(60.0, ge=1.0)
    first_run_backfill_hours: int = Field(0, ge=0, le=168)
    cors_origins: str = ""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("layer_url", "public_url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        """Avoid duplicate slashes when deriving API and callback URLs."""
        return value.rstrip("/")

    @field_validator("data_dir")
    @classmethod
    def resolve_data_dir(cls, value: Path) -> Path:
        """Expand user notation and resolve the storage directory absolutely."""
        return value.expanduser().resolve()

    @property
    def callback_url(self) -> str:
        """Return the public webhook receiver URL registered with the layer."""
        return f"{self.public_url}/hooks/layer"


def get_settings() -> AlertsSettings:
    """Load settings from the process environment and optional .env file."""
    return AlertsSettings()
