"""Canonical JSON and fixed-format timestamps, so equal inputs give equal bytes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any


def iso_ms(dt: datetime) -> str:
    """Aware datetime -> 'YYYY-MM-DDTHH:MM:SS.mmmZ' (UTC, 3 fractional digits, truncated)."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("naive datetime is not allowed")
    u = dt.astimezone(UTC)
    return f"{u:%Y-%m-%dT%H:%M:%S}.{u.microsecond // 1000:03d}Z"


def _default(o: Any) -> Any:
    if isinstance(o, datetime):
        return iso_ms(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_default,
    ).encode("utf-8")
