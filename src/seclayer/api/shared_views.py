"""Event views shared by the MCP tools and the A2A skills."""

from __future__ import annotations

import math
from typing import Any

from seclayer.facilities.model import FacilityHit
from seclayer.facilities.store import FacilityStore
from seclayer.models import Event, Subject, SubjectKind
from seclayer.sites import load_port_catalog, lookup_airfield

RESPONDER_KINDS: tuple[str, ...] = ("hospital", "police", "fire_station")
DEFAULT_RADIUS_KM = 25.0
CONTEXT_PER_KIND = 3
_KIND_LABEL = {"hospital": "Hospital", "police": "Police", "fire_station": "Fire station"}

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


def get_facility_store(state) -> FacilityStore:
    """state.facility_store after reload_if_changed() (stat only; never raises)."""
    store = state.facility_store
    store.reload_if_changed()
    return store


def facility_row(hit: FacilityHit) -> dict:
    data = hit.facility.model_dump(mode="json")
    data["distance_km"] = hit.distance_km
    return data


def compact_facility_row(hit: FacilityHit) -> dict:
    f = hit.facility
    return {"id": f.id, "kind": f.kind, "name": f.name, "subtype": f.subtype, "specialities": f.specialities,
            "emergency": f.emergency, "distance_km": hit.distance_km, "city": f.address.city,
            "phone": f.phone, "description": f.description}


def event_point(event: Event) -> tuple[float, float]:
    p = event.location.point
    return (float(p[0]), float(p[1]))


def event_context(store: FacilityStore, event: Event, radius_km: float = DEFAULT_RADIUS_KM) -> dict:
    point = event_point(event)
    hits = store.nearest(point, radius_km, per_kind=CONTEXT_PER_KIND)
    return {"event_id": event.id, "point": [point[0], point[1]], "radius_km": float(radius_km),
            "responders": {k: [facility_row(h) for h in v] for k, v in hits.items()}}


def dataset_loaded(store: FacilityStore) -> bool:
    return store.coverage()["total"] > 0


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    f = float(value)
    if not math.isfinite(f):
        raise ValueError
    return f


def parse_lonlat(value: Any) -> tuple[float, float]:
    """"lon,lat" string or a 2-list of numbers; ValueError("invalid_near: ...")."""
    try:
        if isinstance(value, str):
            parts = [p.strip() for p in value.strip().split(",")]
            if len(parts) != 2:
                raise ValueError
            lon, lat = float(parts[0]), float(parts[1])
            lon, lat = _num(lon), _num(lat)
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            lon, lat = _num(value[0]), _num(value[1])
        else:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("invalid_near: near must be 'lon,lat' (two finite numbers)") from None
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("invalid_near: lon must be in -180..180 and lat in -90..90")
    return (lon, lat)


def resolve_locator(state, *, near=None, airfield=None, port=None, event_id=None) -> tuple[float, float]:
    given = [x for x in (near, airfield, port, event_id) if x is not None]
    if len(given) != 1:
        raise ValueError("invalid_location: give exactly one of near, airfield, port, event_id")
    if near is not None:
        return parse_lonlat(near)
    if airfield is not None:
        a = lookup_airfield(airfield)
        if a is None:
            raise ValueError("airfield_not_found: unknown airfield")
        return (a.lon, a.lat)
    if port is not None:
        p = state.site_registry.get_port(port) if isinstance(port, str) else None
        if p is None:
            p = load_port_catalog().get(str(port).strip().upper())
        if p is None:
            raise ValueError("port_not_found: unknown port")
        return (p.lon, p.lat)
    event = state.event_store.get(event_id)
    if event is None:
        raise ValueError("event_not_found: event not found")
    return event_point(event)


def responders_lines(context: dict) -> list[str]:
    radius = f"{context['radius_km']:g}"
    lines = [f"Nearby responders (OpenStreetMap, within {radius} km of the event point; "
             "no live availability or capacity):"]
    for kind in RESPONDER_KINDS:
        items = (context["responders"].get(kind) or [])[:CONTEXT_PER_KIND]
        label = _KIND_LABEL[kind]
        if not items:
            lines.append(f"- {label}: none within {radius} km")
            continue
        for f in items:
            lines.append(_responder_line(f, label))
    return lines


def _responder_line(f: dict, label: str) -> str:
    name = f.get("name") or f"unnamed {label.lower()}"
    d = f.get("distance_km")
    head = f"- {label}: {name}" + (f", {d:.1f} km" if d is not None else "")
    parts: list[str] = []
    if f["kind"] == "hospital":
        if f.get("emergency"):
            parts.append("emergency")
        if f.get("specialities"):
            parts.append(", ".join(f["specialities"][:3]))
    elif f.get("subtype"):
        parts.append(f["subtype"])
    if f.get("phone"):
        parts.append(f"tel {f['phone']}")
    return head + (f" ({'; '.join(parts)})" if parts else "")


def explain_event_text(event: Event, context: dict | None = None) -> str:
    lines = [f"{event.type.value}: {event.summary}", f"Score: {event.score}; confidence: {event.confidence}."]
    sea = event.subject.kind in (SubjectKind.vessel, SubjectKind.port)
    if sea:
        lines.append(_subject_line(event))
    if event.baseline is not None:
        b = event.baseline
        lines.append(f"Baseline {b.metric}: observed {b.observed}, expected {b.expected}, ratio {b.ratio}, window {b.window_days} days.")
    for ev in event.evidence:
        lines.append(f"Evidence {ev.id}: kind={ev.kind.value}, source={ev.source}, captured_at={ev.captured_at}, sha256={ev.sha256}, uri={ev.uri}.")
    if context is not None:
        lines.extend(responders_lines(context))
    if sea:
        lines.append("AIS identity is self-reported and can be wrong or spoofed; "
                     "a list match is not proof of sanctions evasion.")
    lines.append("Event evidence supports the stated detection and does not establish attribution or intent.")
    return "\n".join(lines)
