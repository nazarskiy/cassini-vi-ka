"""Event views shared by the MCP tools and the A2A skills."""

from __future__ import annotations

from seclayer.models import Event


def compact_event_row(event: Event) -> dict:
    return {"id": event.id, "type": event.type.value, "time": {"start": event.time.model_dump(mode="json")["start"]},
            "subject": event.subject.model_dump(mode="json"), "score": event.score,
            "confidence": event.confidence, "summary": event.summary}


def explain_event_text(event: Event) -> str:
    lines = [f"{event.type.value}: {event.summary}", f"Score: {event.score}; confidence: {event.confidence}."]
    if event.baseline is not None:
        b = event.baseline
        lines.append(f"Baseline {b.metric}: observed {b.observed}, expected {b.expected}, ratio {b.ratio}, window {b.window_days} days.")
    for ev in event.evidence:
        lines.append(f"Evidence {ev.id}: kind={ev.kind.value}, source={ev.source}, captured_at={ev.captured_at}, sha256={ev.sha256}, uri={ev.uri}.")
    lines.append("Event evidence supports the stated detection and does not establish attribution or intent.")
    return "\n".join(lines)
