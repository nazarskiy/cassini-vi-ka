"""Atomic JSON stores for rules, alerts, state, and the layer subscription."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from ulid import ULID

from .models import Alert, Rule, RuleCreate

MAX_RULES: int = 200
MAX_ALERTS: int = 2000
_FILE_VERSION = 1
_SUBSCRIPTION_VERSION = 2


class StoreError(Exception):
    """A store file is corrupt, incompatible, or could not be written."""


class RuleLimitError(Exception):
    """The configured maximum number of rules has been reached."""


def utcnow() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(UTC)


def _effective_now(value: datetime | None) -> datetime:
    return value if value is not None else utcnow()


def _new_id(prefix: str, now: datetime | None = None) -> str:
    """Create a correctly prefixed ULID, optionally using a supplied timestamp."""
    ulid = ULID.from_datetime(now) if now is not None else ULID()
    return f"{prefix}{ulid}"


def _model_json(value: Rule | Alert) -> dict[str, Any]:
    return value.model_dump(mode="json")


def _read_list(path: Path, key: str) -> list[Any]:
    """Read a versioned JSON document containing a list under ``key``."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("expected a JSON object")
        if document.get("version") != _FILE_VERSION:
            raise ValueError("unsupported file version")
        values = document.get(key)
        if not isinstance(values, list):
            raise ValueError(f"expected a {key} list")
        return values
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise StoreError(f"cannot read {path.name}: {exc}") from exc


def atomic_write_json(path: Path, obj: object, *, mode: int = 0o644) -> None:
    """Durably replace a JSON file using a sibling temporary file."""
    path = Path(path)
    temporary_path = path.with_name(path.name + ".tmp")
    file_descriptor: int | None = None
    try:
        encoded = json.dumps(
            obj,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        file_descriptor = os.open(
            temporary_path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            mode,
        )
        os.fchmod(file_descriptor, mode)
        output = os.fdopen(file_descriptor, "wb")
        file_descriptor = None  # output now owns and closes the descriptor.
        with output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, path)
    except (OSError, TypeError, ValueError) as exc:
        raise StoreError(f"cannot write {path.name}: {exc}") from exc
    finally:
        if file_descriptor is not None:
            try:
                os.close(file_descriptor)
            except OSError:
                pass
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass


class RuleStore:
    """Thread-safe, single-process store for rule definitions."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.initialized = self.path.exists()
        self._rules: dict[str, Rule] = {}
        if self.initialized:
            try:
                for item in _read_list(self.path, "rules"):
                    rule = Rule.model_validate(item)
                    if rule.id in self._rules:
                        raise ValueError(f"duplicate rule id {rule.id}")
                    self._rules[rule.id] = rule
            except StoreError:
                raise
            except Exception as exc:
                raise StoreError(f"invalid rules file: {exc}") from exc

    def list(self) -> list[Rule]:
        """Return rules in ascending ID order (creation order)."""
        with self._lock:
            return sorted(self._rules.values(), key=lambda rule: rule.id)

    def get(self, rule_id: str) -> Rule | None:
        """Return a rule by ID, if it exists."""
        with self._lock:
            return self._rules.get(rule_id)

    def _save(self, rules: dict[str, Rule]) -> None:
        document = {
            "version": _FILE_VERSION,
            "rules": [
                _model_json(rule)
                for rule in sorted(rules.values(), key=lambda item: item.id)
            ],
        }
        atomic_write_json(self.path, document)

    def create(self, body: RuleCreate, *, now: datetime | None = None) -> Rule:
        """Persist a new rule, raising RuleLimitError at the configured cap."""
        with self._lock:
            if len(self._rules) >= MAX_RULES:
                raise RuleLimitError("maximum number of rules reached")
            timestamp = _effective_now(now)
            rule = Rule(
                **body.model_dump(),
                id=_new_id("rul_", now),
                created_at=timestamp,
                updated_at=timestamp,
            )
            new_rules = {**self._rules, rule.id: rule}
            self._save(new_rules)
            self._rules = new_rules
            self.initialized = True
            return rule

    def update(
        self,
        rule_id: str,
        body: RuleCreate,
        *,
        now: datetime | None = None,
    ) -> Rule | None:
        """Replace a rule body while preserving its ID and creation timestamp."""
        with self._lock:
            previous = self._rules.get(rule_id)
            if previous is None:
                return None
            updated = Rule(
                **body.model_dump(),
                id=previous.id,
                created_at=previous.created_at,
                updated_at=_effective_now(now),
            )
            new_rules = {**self._rules, rule_id: updated}
            self._save(new_rules)
            self._rules = new_rules
            return updated

    def delete(self, rule_id: str) -> bool:
        """Delete a rule, leaving all alerts intact."""
        with self._lock:
            if rule_id not in self._rules:
                return False
            new_rules = dict(self._rules)
            del new_rules[rule_id]
            self._save(new_rules)
            self._rules = new_rules
            return True


class AlertStore:
    """Thread-safe, bounded store for immutable alert snapshots."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._alerts: dict[str, Alert] = {}
        if self.path.exists():
            try:
                for item in _read_list(self.path, "alerts"):
                    alert = Alert.model_validate(item)
                    if alert.id in self._alerts:
                        raise ValueError(f"duplicate alert id {alert.id}")
                    self._alerts[alert.id] = alert
            except StoreError:
                raise
            except Exception as exc:
                raise StoreError(f"invalid alerts file: {exc}") from exc

    def _save(self, alerts: dict[str, Alert]) -> None:
        retained = sorted(alerts.values(), key=lambda alert: alert.id)[-MAX_ALERTS:]
        document = {
            "version": _FILE_VERSION,
            "alerts": [_model_json(alert) for alert in retained],
        }
        atomic_write_json(self.path, document)

    def add(
        self,
        rule: Rule,
        event_id: str,
        event: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> Alert | None:
        """Persist an alert unless this rule already alerted on this event."""
        with self._lock:
            if any(
                alert.rule_id == rule.id and alert.event_id == event_id
                for alert in self._alerts.values()
            ):
                return None
            alert = Alert(
                id=_new_id("alr_", now),
                rule_id=rule.id,
                rule_name=rule.name,
                event_id=event_id,
                created_at=_effective_now(now),
                event=dict(event),
            )
            retained = sorted(
                [*self._alerts.values(), alert], key=lambda item: item.id
            )[-MAX_ALERTS:]
            new_alerts = {item.id: item for item in retained}
            self._save(new_alerts)
            self._alerts = new_alerts
            return alert

    def has(self, rule_id: str, event_id: str) -> bool:
        """Return whether the rule/event deduplication pair exists."""
        with self._lock:
            return any(
                alert.rule_id == rule_id and alert.event_id == event_id
                for alert in self._alerts.values()
            )

    def get(self, alert_id: str) -> Alert | None:
        """Return an alert by ID, if it exists."""
        with self._lock:
            return self._alerts.get(alert_id)

    def list(
        self,
        *,
        status: Literal["new", "ack"] | None = None,
        rule_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[Alert], str | None]:
        """Return newest-first alerts and an exclusive next-page cursor."""
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._lock:
            candidates = sorted(
                self._alerts.values(), key=lambda alert: alert.id, reverse=True
            )
            filtered = [
                alert
                for alert in candidates
                if (status is None or alert.status == status)
                and (rule_id is None or alert.rule_id == rule_id)
                and (cursor is None or alert.id < cursor)
            ]
            page = filtered[:limit]
            next_cursor = (
                page[-1].id if page and len(filtered) > limit else None
            )
            return page, next_cursor

    def newer_than(self, alert_id: str | None, limit: int = 100) -> list[Alert]:
        """Return alerts newer than an exclusive SSE replay cursor, ascending."""
        with self._lock:
            newer = [
                alert
                for alert in self._alerts.values()
                if alert_id is None or alert.id > alert_id
            ]
            return sorted(newer, key=lambda alert: alert.id)[:limit]

    def ack(self, alert_id: str, *, now: datetime | None = None) -> Alert | None:
        """Acknowledge once, preserving the first acknowledgement timestamp."""
        with self._lock:
            previous = self._alerts.get(alert_id)
            if previous is None:
                return None
            if previous.status == "ack":
                return previous
            updated = previous.model_copy(
                update={"status": "ack", "acked_at": _effective_now(now)}
            )
            new_alerts = {**self._alerts, alert_id: updated}
            self._save(new_alerts)
            self._alerts = new_alerts
            return updated

    def count_new(self) -> int:
        """Count all alerts that have not been acknowledged."""
        with self._lock:
            return sum(alert.status == "new" for alert in self._alerts.values())


class StateStore:
    """Durable webhook/backfill event deduplication and watermark state."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.backfill_watermark: str | None = None
        self._seen: set[str] = set()
        if self.path.exists():
            try:
                document = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(document, dict):
                    raise ValueError("expected a JSON object")
                if document.get("version") != _FILE_VERSION:
                    raise ValueError("unsupported file version")
                processed_ids = document.get("processed_event_ids")
                if not isinstance(processed_ids, list) or not all(
                    isinstance(value, str) for value in processed_ids
                ):
                    raise ValueError("expected a processed_event_ids list of strings")
                watermark = document.get("backfill_watermark")
                if watermark is not None and not isinstance(watermark, str):
                    raise ValueError("backfill_watermark must be a string or null")
                self.backfill_watermark = watermark
                self._seen = set(processed_ids)
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
                raise StoreError(f"invalid state file: {exc}") from exc

    def _save(self, seen: set[str], watermark: str | None) -> None:
        document = {
            "version": _FILE_VERSION,
            "backfill_watermark": watermark,
            "processed_event_ids": sorted(seen),
        }
        atomic_write_json(self.path, document)

    def seen(self, event_id: str) -> bool:
        """Return whether an event ID has been processed durably."""
        with self._lock:
            return event_id in self._seen

    def mark_seen(self, event_id: str) -> None:
        """Persist an event ID, including events that matched no rule."""
        with self._lock:
            if event_id in self._seen:
                return
            new_seen = self._seen | {event_id}
            self._save(new_seen, self.backfill_watermark)
            self._seen = new_seen

    def set_watermark(self, event_id: str) -> None:
        """Persist the newest event ID fully covered by backfill."""
        with self._lock:
            self._save(self._seen, event_id)
            self.backfill_watermark = event_id


def normalize_layer_base_url(value: str) -> str:
    """Normalize an absolute layer base URL for subscription identity checks."""
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("layer base URL must use http or https")
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("layer base URL must have a host and no userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError("layer base URL cannot contain query or fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid layer base URL port") from exc
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme.lower(), netloc, path, "", ""))


class SubscriptionFile:
    """Persist the webhook subscription identity and its local HMAC secret."""

    def __init__(
        self,
        subscription_id: str,
        url: str,
        secret: str,
        created_at: datetime,
        path: Path,
        layer_base_url: str | None = None,
    ) -> None:
        self.id = subscription_id
        self.url = url
        self.layer_base_url = (
            normalize_layer_base_url(layer_base_url)
            if layer_base_url is not None
            else None
        )
        self.secret = secret
        self.created_at = created_at
        self.path = Path(path)

    @classmethod
    def load(cls, path: Path) -> "SubscriptionFile | None":
        """Load v1 or v2 subscription data, returning None when absent."""
        path = Path(path)
        if not path.exists():
            return None
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ValueError("expected a JSON object")
            version = document.get("version")
            if version not in {1, _SUBSCRIPTION_VERSION}:
                raise ValueError("unsupported subscription file version")
            layer_base = document.get("layer_base_url") if version == 2 else None
            if version == _SUBSCRIPTION_VERSION and not isinstance(layer_base, str):
                raise ValueError("version 2 subscription file requires layer_base_url")
            created_at = datetime.fromisoformat(
                document["created_at"].replace("Z", "+00:00")
            )
            if created_at.tzinfo is None or created_at.utcoffset() is None:
                raise ValueError("created_at must include a timezone")
            return cls(
                subscription_id=document["id"],
                url=document["url"],
                secret=document["secret"],
                created_at=created_at,
                path=path,
                layer_base_url=layer_base,
            )
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise StoreError(f"invalid subscription file: {exc}") from exc

    def save(self) -> None:
        """Atomically persist a version 2 file with owner-only permissions."""
        if self.layer_base_url is None:
            raise StoreError("layer_base_url is required to write subscription file v2")
        document = {
            "version": _SUBSCRIPTION_VERSION,
            "id": self.id,
            "url": self.url,
            "layer_base_url": self.layer_base_url,
            "secret": self.secret,
            "created_at": self.created_at.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
        }
        atomic_write_json(self.path, document, mode=0o600)
