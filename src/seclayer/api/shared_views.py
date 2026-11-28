"""Event views shared by the MCP tools and the A2A skills."""

from __future__ import annotations

from seclayer.models import Event, Subject, SubjectKind

_NEW_SUBJECT_KEYS = ("mmsi", "imo", "name", "flag", "port")


def _compact_subject(subject: Subject) -> dict:
    data = subject.model_dump(mode="json")
    for key in _NEW_SUBJECT_KEYS:
        if data.get(key) is None:
            data.pop(key, None)
    return data


def _subject_line(event: Event) -> str:
    s = event.subject
    if s.kind == SubjectKind.vessel:
        what = f"vessel {s.name or 'unnamed'}"
    else:
        what = f"port {s.port}"
    ids = [f"MMSI {s.mmsi}" if s.mmsi else None, f"IMO {s.imo}" if s.imo else None,
           f"flag {s.flag}" if s.flag else None]
    ids = [i for i in ids if i]
    if ids:
        what += f" ({', '.join(ids)})"
    if s.kind == SubjectKind.vessel and s.port:
        what += f" at port {s.port}"
    return f"Subject: {what}."


def compact_event_row(event: Event) -> dict:
    return {"id": event.id, "type": event.type.value, "time": {"start": event.time.model_dump(mode="json")["start"]},
            "subject": _compact_subject(event.subject), "score": event.score,
            "confidence": event.confidence, "summary": event.summary}


def explain_event_text(event: Event) -> str:
    lines = [f"{event.type.value}: {event.summary}", f"Score: {event.score}; confidence: {event.confidence}."]
    sea = event.subject.kind in (SubjectKind.vessel, SubjectKind.port)
    if sea:
        lines.append(_subject_line(event))
    if event.baseline is not None:
        b = event.baseline
        lines.append(f"Baseline {b.metric}: observed {b.observed}, expected {b.expected}, ratio {b.ratio}, window {b.window_days} days.")
    for ev in event.evidence:
        lines.append(f"Evidence {ev.id}: kind={ev.kind.value}, source={ev.source}, captured_at={ev.captured_at}, sha256={ev.sha256}, uri={ev.uri}.")
    if sea:
        lines.append("AIS identity is self-reported and can be wrong or spoofed; "
                     "a list match is not proof of sanctions evasion.")
    lines.append("Event evidence supports the stated detection and does not establish attribution or intent.")
    return "\n".join(lines)
