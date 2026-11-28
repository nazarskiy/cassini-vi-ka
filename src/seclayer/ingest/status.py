"""Ingest status file, read by T11 for /v1/health."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from seclayer.models import UtcDatetime, _Base


class ProviderStatus(_Base):
    name: str
    state: Literal["ok", "cooldown"]
    quota_remaining: int | None = None


class IngestStatus(_Base):
    updated_at: UtcDatetime
    last_ingest_at: UtcDatetime | None  # wall clock of the last successful, parsed API response
    last_provider: str | None
    polls_ok: int
    polls_failed: int  # per point: polls where every provider failed or was cooling down
    providers: list[ProviderStatus]


def status_path(data_dir: Path) -> Path:
    return data_dir / "status" / "live_ingest.json"


def write_status(data_dir: Path, status: IngestStatus) -> None:
    path = status_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    try:
        tmp.write_text(status.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_status(data_dir: Path) -> IngestStatus | None:
    try:
        return IngestStatus.model_validate_json(status_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError):
        return None


def read_last_ingest_at(data_dir: Path) -> datetime | None:
    status = read_status(data_dir)
    return status.last_ingest_at if status else None
