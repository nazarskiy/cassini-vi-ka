"""Synchronous event validation, deduplication, and alert creation."""

import logging
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from pydantic import ValidationError
from .matching import matching_rules
from .models import Alert, LayerEvent
from .storage import AlertStore, RuleStore, StateStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HandleResult:
    status: Literal["processed", "duplicate", "invalid"]
    event_id: str | None
    alerts: tuple[Alert, ...]


class AlertEngine:
    """Connect the domain stores to optional in-process notification services."""

    def __init__(
        self,
        rules: RuleStore,
        alerts: AlertStore,
        state: StateStore,
        broker: Any | None = None,
        slack: Any | None = None,
    ) -> None:
        self.rules = rules
        self.alerts = alerts
        self.state = state
        self.broker = broker
        self.slack = slack

    def handle_event(
        self,
        raw: Mapping[str, Any],
        *,
        source: Literal["webhook", "backfill"],
    ) -> HandleResult:
        """Validate, deduplicate, and persist an event before notifying consumers."""
        if not isinstance(raw, Mapping):
            return HandleResult("invalid", None, ())

        # Backfill supplies the event directly; the hook handler may pass its envelope.
        payload = raw.get("event", raw)
        if not isinstance(payload, Mapping):
            return HandleResult("invalid", None, ())

        try:
            event = LayerEvent.model_validate(payload)
        except ValidationError as exc:
            candidate_id = payload.get("id")
            safe_id = (
                candidate_id[:80].replace("\n", "").replace("\r", "")
                if isinstance(candidate_id, str)
                else None
            )
            logger.warning(
                "Ignoring invalid layer event id=%s validation_errors=%d",
                safe_id,
                exc.error_count(),
            )
            event_id = candidate_id if isinstance(candidate_id, str) else None
            return HandleResult("invalid", event_id, ())

        if self.state.seen(event.id):
            return HandleResult("duplicate", event.id, ())

        created: list[Alert] = []
        slack_alert_ids: set[str] = set()
        for rule in matching_rules(self.rules.list(), event):
            alert = self.alerts.add(rule, event.id, dict(payload))
            if alert is None:
                continue
            created.append(alert)
            if "slack" in rule.channels:
                slack_alert_ids.add(alert.id)

        # Commit dedupe state after alert writes, before fallible side effects.
        self.state.mark_seen(event.id)

        for alert in created:
            if self.broker is not None:
                try:
                    self.broker.publish(alert)
                except Exception:
                    logger.exception("Could not publish alert %s", alert.id)
            if self.slack is not None and alert.id in slack_alert_ids:
                try:
                    self.slack.schedule(alert)
                except Exception:
                    logger.exception("Could not schedule Slack notification for %s", alert.id)

        return HandleResult("processed", event.id, tuple(created))
