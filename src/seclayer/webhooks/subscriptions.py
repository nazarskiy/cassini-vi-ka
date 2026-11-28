"""Webhook subscriptions persisted in one small JSON file (the API process is the only writer)."""

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError
from ulid import ULID

from seclayer.config import Settings, get_settings
from seclayer.filters import EventFilter
from seclayer.models import UtcDatetime, utcnow

MAX_SUBSCRIPTIONS: int = 100
SUBSCRIPTION_ID_RE: re.Pattern = re.compile(r"sub_[0-9A-HJKMNP-TV-Z]{26}")  # use with fullmatch
_FILE_VERSION = 1


class SubscriptionStoreError(Exception):
    """Unreadable or corrupt subscriptions file."""


class SubscriptionLimitError(Exception):
    """MAX_SUBSCRIPTIONS reached."""


class StoredSubscription(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    url: str
    filter: EventFilter
    secret: str  # plain, needed to sign; never serialised to API output
    created_at: UtcDatetime


class SubscriptionStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._subs: list[StoredSubscription] = self._load()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "SubscriptionStore":
        settings = settings or get_settings()
        return cls(settings.data_dir / "subscriptions" / "subscriptions.json")

    def _load(self) -> list[StoredSubscription]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != _FILE_VERSION:
                raise SubscriptionStoreError(f"unsupported subscriptions file version in {self.path}")
            subs = [StoredSubscription.model_validate(s) for s in data["subscriptions"]]
        except SubscriptionStoreError:
            raise
        except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
            raise SubscriptionStoreError(f"cannot read subscriptions file {self.path}: {exc}") from exc
        if len({s.id for s in subs}) != len(subs):
            raise SubscriptionStoreError(f"duplicate subscription ids in {self.path}")
        return sorted(subs, key=lambda s: s.id)

    def _write(self, subs: list[StoredSubscription]) -> None:
        payload = {
            "version": _FILE_VERSION,
            "subscriptions": [s.model_dump(mode="json", exclude_none=True) for s in subs],
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o600)  # a stale tmp may have other permissions
                json.dump(payload, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def create(
        self, url: str, flt: EventFilter, secret: str, *, now: datetime | None = None
    ) -> StoredSubscription:
        with self._lock:
            if len(self._subs) >= MAX_SUBSCRIPTIONS:
                raise SubscriptionLimitError(f"at most {MAX_SUBSCRIPTIONS} subscriptions")
            sub = StoredSubscription(
                id="sub_" + str(ULID()), url=url, filter=flt, secret=secret, created_at=now or utcnow()
            )
            new = sorted([*self._subs, sub], key=lambda s: s.id)
            self._write(new)  # memory changes only after the replace succeeded
            self._subs = new
            return sub

    def list(self) -> list[StoredSubscription]:
        with self._lock:
            return list(self._subs)

    def get(self, subscription_id: str) -> StoredSubscription | None:
        with self._lock:
            return next((s for s in self._subs if s.id == subscription_id), None)

    def delete(self, subscription_id: str) -> bool:
        with self._lock:
            new = [s for s in self._subs if s.id != subscription_id]
            if len(new) == len(self._subs):
                return False
            self._write(new)
            self._subs = new
            return True

    def snapshot(self) -> tuple[StoredSubscription, ...]:
        with self._lock:
            return tuple(self._subs)
