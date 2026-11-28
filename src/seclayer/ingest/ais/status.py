"""AIS ingest status file (separate from live_ingest.json), read by the layer for /v1/status."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import ValidationError

from seclayer.models import UtcDatetime, _Base


class EndpointStatus(_Base):
    last_ok_at: UtcDatetime | None = None
    last_error: str | None = None  # cleared only by a success of the SAME endpoint
    last_error_at: UtcDatetime | None = None
    ok: int = 0
    failed: int = 0
    rows_new: int = 0  # locations: rows written by the last ok poll; vessels: rows in the static table


class AisStatus(_Base):
    updated_at: UtcDatetime
    locations: EndpointStatus
    vessels: EndpointStatus
    rows_new_total: int = 0
    vessels_known: int = 0

    @property
    def last_ok_at(self):
        return self.locations.last_ok_at

    @property
    def last_error(self) -> str | None:
        errs = [e for e in (self.locations, self.vessels) if e.last_error and e.last_error_at]
        if errs:
            return max(errs, key=lambda e: e.last_error_at).last_error
        return self.locations.last_error or self.vessels.last_error


def status_path(data_dir: Path) -> Path:
    return data_dir / "status" / "ais_ingest.json"


def write_status(data_dir: Path, status: AisStatus) -> None:
    path = status_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    try:
        tmp.write_text(status.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_status(data_dir: Path) -> AisStatus | None:
    try:
        return AisStatus.model_validate_json(status_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError):
        return None
