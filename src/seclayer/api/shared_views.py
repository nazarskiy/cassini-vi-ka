"""Event views shared by the MCP tools and the A2A skills."""

from __future__ import annotations

import math
import typing
from datetime import UTC, datetime
from typing import Any

from seclayer.facilities.model import FacilityHit
from seclayer.facilities.store import FacilityStore
from seclayer.hazards import HazardHit, HazardQuery, HazardStore, Kind, Status
from seclayer.models import Event, Subject, SubjectKind
from seclayer.sites import load_port_catalog, lookup_airfield
from seclayer.weather.model import WeatherRecord
from seclayer.weather.store import WeatherStore

RESPONDER_KINDS: tuple[str, ...] = ("hospital", "police", "fire_station")
DEFAULT_RADIUS_KM = 25.0
CONTEXT_PER_KIND = 3
_KIND_LABEL = {"hospital": "Hospital", "police": "Police", "fire_station": "Fire station"}

HAZARD_KINDS: tuple[str, ...] = typing.get_args(Kind)
HAZARD_STATUSES: tuple[str, ...] = typing.get_args(Status)
HAZARD_CONTEXT_RADIUS_KM = 50.0
HAZARD_CONTEXT_LIMIT = 10
HAZARD_EXPLAIN_LINES = 5
HAZARD_DEFAULT_RADIUS_KM = 50.0
HAZARD_MAX_RADIUS_KM = 500.0
_HAZARD_LABEL = {"wildfire": "Wildfire", "burnt_area": "Burnt area", "flood": "Flood", "other": "Hazard"}
_STATUS_RANK = {"active": 0, "recent": 1, "past": 2}

WEATHER_CONTEXT_RADIUS_KM = 25.0
WEATHER_WINDOW_H = 3
WEATHER_DEFAULT_RADIUS_KM = 25.0
WEATHER_MAX_RADIUS_KM = 100.0
_WEATHER_VERDICT = {
    "benign": "benign: weather unlikely to explain the disruption",
    "marginal": "marginal: weather may have contributed, not conclusive",
    "severe": "severe: weather may explain it",
}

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


def get_hazard_store(state) -> HazardStore:
    """state.hazard_store after reload_if_changed() (stat only; never raises)."""
    store = state.hazard_store
    store.reload_if_changed()
    return store


def hazard_row(hit: HazardHit) -> dict:
    """Hazard fields plus distance_km. `geometry` is whatever the store returned (None unless asked for)."""
    data = hit.hazard.model_dump(mode="json")
    data["distance_km"] = hit.distance_km
    return data


def compact_hazard_row(hit: HazardHit) -> dict:
    h = hit.hazard
    return {"id": h.id, "kind": h.kind, "status": h.status, "name": h.name, "severity": h.severity,
            "area_ha": h.area_ha, "country": h.country, "distance_km": hit.distance_km,
            "observed_at": h.model_dump(mode="json")["observed_at"], "source": h.source.name}


def hazards_loaded(store: HazardStore) -> bool:
    """True when a snapshot exists: some source succeeded at least once, or there are rows."""
    cov = store.coverage()
    return cov["retrieved_at"] is not None or cov["total"] > 0


def event_point(event: Event) -> tuple[float, float]:
    p = event.location.point
    return (float(p[0]), float(p[1]))


def event_hazards(store: HazardStore, event: Event) -> list[dict]:
    """Up to 10 hazards within 50 km of the event point: active first, then recent, past; nearest first."""
    # 500 is the model maximum; a 50 km radius keeps the set small, so a far active hazard is never cut early.
    hits, _ = store.query(HazardQuery(near=event_point(event), radius_km=HAZARD_CONTEXT_RADIUS_KM, limit=500))
    rows = [hazard_row(h) for h in hits]
    rows.sort(key=lambda r: (_STATUS_RANK[r["status"]], r["distance_km"]))
    return rows[:HAZARD_CONTEXT_LIMIT]


def explain_hazards(store: HazardStore, event: Event) -> dict | None:
    """The `hazards` argument of explain_event_text: None when no snapshot is loaded."""
    if not hazards_loaded(store):
        return None
    return {"retrieved_at": store.coverage()["retrieved_at"], "items": event_hazards(store, event)}


def get_weather_store(state) -> WeatherStore:
    """state.weather_store after reload_if_changed() (stat only; never raises)."""
    store = state.weather_store
    store.reload_if_changed()
    return store


def weather_row(rec: WeatherRecord, distance_km: float | None = None) -> dict:
    data = rec.model_dump(mode="json")
    data["distance_km"] = distance_km
    return data


def event_weather(store: WeatherStore, event: Event) -> dict | None:
    """Record nearest `time.start` (within 3 h) at the event's airfield or port, else at the nearest site
    with records within 25 km of the event point; None when nothing is found."""
    start = event.time.start
    site = event.subject.airfield or event.subject.port
    rec = store.at(site, start, WEATHER_WINDOW_H) if site else None
    if rec is None:
        near = store.nearest_site(event_point(event), WEATHER_CONTEXT_RADIUS_KM)
        if near is not None:
            rec = store.at(near[0], start, WEATHER_WINDOW_H)
    return weather_row(rec) if rec is not None else None


def event_context(store: FacilityStore, event: Event, radius_km: float = DEFAULT_RADIUS_KM,
                  hazard_store: HazardStore | None = None, weather_store: WeatherStore | None = None) -> dict:
    point = event_point(event)
    hits = store.nearest(point, radius_km, per_kind=CONTEXT_PER_KIND)
    out = {"event_id": event.id, "point": [point[0], point[1]], "radius_km": float(radius_km),
           "responders": {k: [facility_row(h) for h in v] for k, v in hits.items()}}
    if hazard_store is not None:
        out["hazards"] = event_hazards(hazard_store, event)
    if weather_store is not None:
        out["weather"] = event_weather(weather_store, event)
    return out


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


def _minute_z(ts: str) -> str:
    return ts[:16] + "Z"


def _hazard_line(h: dict) -> str:
    label = _HAZARD_LABEL.get(h["kind"], "Hazard")
    status = h["status"] + (f", {h['severity']}" if h.get("severity") else "")
    d = h.get("distance_km")
    where = "inside the zone" if d == 0 else f"{d:.1f} km"
    return f"- {label} ({status}): {h.get('name') or 'unnamed'}, {where}, observed {_minute_z(h['observed_at'])}, {h['source']['name']}"


def hazard_lines(items: list[dict], retrieved_at: str | None) -> list[str]:
    snap = f", snapshot {_minute_z(retrieved_at)}" if retrieved_at else ""
    radius = f"{HAZARD_CONTEXT_RADIUS_KM:g}"
    lines = [f"Nearby hazards (EFFIS/GDACS, Copernicus-derived{snap}, within {radius} km of the event point; "
             "not an official warning):"]
    if not items:
        lines.append(f"- none within {radius} km")
        return lines
    lines.extend(_hazard_line(h) for h in items[:HAZARD_EXPLAIN_LINES])
    if len(items) > HAZARD_EXPLAIN_LINES:
        lines.append(f"- … and {len(items) - HAZARD_EXPLAIN_LINES} more within {radius} km")
    return lines


def _fmt_visibility(m: float) -> str:
    if m >= 9999:
        return "10 km or more"
    if m < 1000:
        return f"{m:g} m"
    return f"{m / 1000:.1f} km"


def _source_label(name: str) -> str:
    return "METAR" if "METAR" in name else "ERA5" if "ERA5" in name else "Open-Meteo"


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)


def weather_lines(w: dict, event: Event) -> list[str]:
    obs = _parse_iso(w["observed_at"])
    minutes = round((obs - event.time.start).total_seconds() / 60)
    rel = f"{abs(minutes)} min {'before' if minutes < 0 else 'after'} event start"
    parts: list[str] = []
    if w.get("wind_kt") is not None:
        wind = f"wind {w['wind_dir_deg']}° " if w.get("wind_dir_deg") is not None else "wind "
        wind += f"{w['wind_kt']:g} kt"
        if w.get("gust_kt") is not None:
            wind += f" gusting {w['gust_kt']:g}"
        parts.append(wind)
    if w.get("visibility_m") is not None:
        parts.append(f"visibility {_fmt_visibility(w['visibility_m'])}")
    if w.get("ceiling_ft") is not None:
        parts.append(f"ceiling {w['ceiling_ft']:g} ft")
    if w.get("temp_c") is not None:
        parts.append(f"temp {w['temp_c']:g} °C")
    if w.get("flight_category"):
        parts.append(f"flight category {w['flight_category']}")
    label = _source_label(w["source"]["name"])
    head = f"Weather at event time ({label} {w['site']}, observed {obs:%H:%M}Z {rel})"
    lines = [head + (": " + ", ".join(parts) if parts else "") + "."]
    reasons = f" ({', '.join(w['assessment_reasons'])})" if w.get("assessment_reasons") else ""
    lines.append(f"Weather assessment: {w['assessment']}{reasons}. {_WEATHER_VERDICT[w['assessment']]}")
    if w.get("kind") == "reanalysis":
        lines.append("ERA5 reanalysis has ~31 km resolution and no visibility or ceiling: fog cannot be ruled out.")
    return lines


def explain_event_text(event: Event, context: dict | None = None, hazards: dict | None = None,
                       weather: dict | None = None) -> str:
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
    if hazards is not None:
        lines.extend(hazard_lines(hazards["items"], hazards["retrieved_at"]))
    if weather is not None:
        lines.extend(weather_lines(weather, event))
    if sea:
        lines.append("AIS identity is self-reported and can be wrong or spoofed; "
                     "a list match is not proof of sanctions evasion.")
    lines.append("Event evidence supports the stated detection and does not establish attribution or intent.")
    return "\n".join(lines)
