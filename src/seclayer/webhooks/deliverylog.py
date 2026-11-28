"""JSONL delivery log: ids and codes only, never secrets, URLs or bodies."""

import logging
import threading
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from seclayer.models import UtcDatetime

logger = logging.getLogger(__name__)


class Outcome(StrEnum):
    delivered = "delivered"  # 2xx
    will_retry = "will_retry"  # attempt failed, another one follows
    gave_up = "gave_up"  # last attempt failed
    cancelled = "cancelled"  # subscription deleted before an attempt
    dropped = "dropped"  # not scheduled: dispatcher closed, or scheduling failed


class DeliveryRecord(BaseModel):
    ts: UtcDatetime
    delivery_id: str
    subscription_id: str
    event_id: str
    attempt: int  # 1-based; 0 for dropped
    outcome: Outcome
    http_status: int | None = None
    error: str | None = None
    elapsed_ms: int | None = None
    retry_in_s: float | None = None


class DeliveryLog:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def write(self, record: DeliveryRecord) -> None:
        """Thread-safe append; an OSError is logged at WARNING and never affects delivery."""
        line = record.model_dump_json() + "\n"
        path = self.directory / f"deliveries-{record.ts.date().isoformat()}.jsonl"
        try:
            with self._lock:
                self.directory.mkdir(parents=True, exist_ok=True)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
        except OSError as exc:
            logger.warning("cannot write delivery log %s: %s", path, exc)
