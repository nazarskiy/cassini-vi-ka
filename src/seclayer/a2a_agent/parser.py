"""A2A request parser: data part or short text -> SkillRequest (pure, no I/O, no SDK)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from pydantic import ValidationError

from seclayer.filters import EventFilter
from seclayer.hazards import Kind, Status
from seclayer.models import EVENT_ID_RE

Skill = Literal["query_events", "explain_event", "watch", "status", "find_facilities", "find_hazards",
               "get_weather"]


@dataclass(frozen=True)
class SkillRequest:
    skill: Skill
    filter: EventFilter | None = None  # query_events, watch: ALWAYS an EventFilter; explain_event: None
    limit: int = 50  # query_events only (1..100)
    event_id: str | None = None  # explain_event; find_facilities (locator)
    # find_facilities only (limit is 1..50, parser always sets 10 when absent)
    kinds: tuple[str, ...] | None = None
    near: tuple[float, float] | None = None
    airfield: str | None = None
    port: str | None = None
    radius_km: float = 25.0
    speciality: tuple[str, ...] | None = None
    emergency: bool | None = None
    statuses: tuple[str, ...] | None = None  # find_hazards only (kinds holds hazard kinds; radius_km up to 500)
    at: str | None = None  # get_weather only: ISO 8601 time with Z or offset (locator fields as for find_facilities)


class NeedInput(Exception):
    """Request cannot be served as sent. str(exc) is the human message (includes EXAMPLES)."""


EXAMPLES: tuple[str, ...] = (
    "events at EKCH last 24h",
    "events type watchlist_flight icao24 00ffee limit 10",
    "explain evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
    "watch icao24 4b1814",
    'data part: {"skill": "query_events", "filter": {"airfield": ["EKCH"]}, "limit": 20}',
    "hospitals near LKPR",
    "police near FIHEL",
    "responders for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
    '{"skill":"find_facilities","airfield":"LKPR","kind":"hospital","limit":5}',
    "hazards near LPFR",
    "fires near FIHEL",
    "floods near EKCH",
    "weather at EKCH",
    "weather at port FIHEL",
    "weather for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
    "events at port FIHEL last 24h",
    "watch mmsi 273123456",
    "status",
)

_SKILLS = ("query_events", "explain_event", "watch", "status", "find_facilities", "find_hazards", "get_weather")
_QUERY_VERBS = {"events", "query", "show", "find", "list"}
_FILLERS = {"in", "for", "the", "of", "with", "and", "a", "new", "all", "latest", "me", "event", "events"}
_TYPE_ALIASES = {
    "airport_disruption": "airport_disruption",
    "disruption": "airport_disruption",
    "watchlist_flight": "watchlist_flight",
    "watchlist": "watchlist_flight",
    "watchlist_vessel": "watchlist_vessel",
    "vessel": "watchlist_vessel",
}
_LAST_RE = re.compile(r"^(\d{1,4})([mhd])$")
_ICAO4_RE = re.compile(r"^[A-Za-z0-9]{4}$")
_MMSI_RE = re.compile(r"^\d{9}$")
_IMO_RE = re.compile(r"^\d{7}$")
_LOCODE_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}$")
_UNIT = {"m": "minutes", "h": "hours", "d": "days"}


def _fail(msg: str) -> NeedInput:
    return NeedInput(msg.rstrip() + "\nExamples:\n- " + "\n- ".join(EXAMPLES))


def _first_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        errs = exc.errors()
        if errs:
            e = errs[0]
            loc = ".".join(str(x) for x in e.get("loc", ()))
            return f"{loc}: {e.get('msg', '')}" if loc else str(e.get("msg", ""))
    return (str(exc).splitlines() or [""])[0]


def _build_filter(kwargs: dict[str, Any], prefix: str = "") -> EventFilter:
    try:
        return EventFilter(**kwargs)
    except (ValidationError, ValueError, TypeError) as exc:
        raise _fail(f"Invalid {prefix}filter: {_first_error(exc)}.") from exc


def _parse_limit(value: Any) -> int:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        try:
            ok = float(value).is_integer() and 1 <= float(value) <= 100
        except (OverflowError, ValueError):
            ok = False
    if not ok:
        raise _fail(f"limit must be a whole number from 1 to 100, got {value!r}.")
    return int(value)


_FAC_KINDS = ("hospital", "police", "fire_station")
_FAC_KEYS = ("skill", "near", "airfield", "port", "event_id", "kind", "radius_km", "speciality", "emergency", "limit")
_KIND_WORDS = {"hospital": "hospital", "hospitals": "hospital", "police": "police", "fire": "fire_station",
               "firefighters": "fire_station"}
_RADIUS_RE = re.compile(r"^(\d+(?:\.\d+)?)(km)?$", re.I)
_LONLAT_RE = re.compile(r"^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$")
_SITE_MSG = "'{}' is not a 4-letter ICAO code, a 5-character UN/LOCODE, or lon,lat"


def _fac_radius(value: Any) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        try:
            ok = 0 < float(value) <= 100
        except (OverflowError, ValueError):
            ok = False
    if not ok:
        raise _fail(f"radius_km must be a number greater than 0 and at most 100, got {value!r}.")
    return float(value)


def _fac_limit(value: Any) -> int:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        try:
            ok = float(value).is_integer() and 1 <= float(value) <= 50
        except (OverflowError, ValueError):
            ok = False
    if not ok:
        raise _fail(f"limit must be a whole number from 1 to 50, got {value!r}.")
    return int(value)


def _str_list(value: Any, name: str) -> list[str]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise _fail(f"{name} must be a string (comma-separated allowed) or a list of strings.")
    return [p.strip().lower() for x in items for p in x.split(",") if p.strip()]


def _parse_locator(data: dict, skill: str = "find_facilities") -> dict[str, Any]:
    locs = [k for k in ("near", "airfield", "port", "event_id") if data.get(k) is not None]
    if len(locs) != 1:
        raise _fail(f"{skill} needs exactly one of near, airfield, port, event_id.")
    kw: dict[str, Any] = {}
    loc = locs[0]
    val = data[loc]
    if loc == "near":
        if isinstance(val, str):
            parts = [x.strip() for x in val.split(",")]
        elif isinstance(val, list):
            parts = val
        else:
            parts = []
        try:
            if len(parts) != 2 or any(isinstance(x, bool) for x in parts):
                raise ValueError
            lon, lat = float(parts[0]), float(parts[1])
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError
        except (ValueError, TypeError):
            raise _fail("near must be 'lon,lat' or [lon, lat] with lon -180..180 and lat -90..90.") from None
        kw["near"] = (lon, lat)
    elif loc == "airfield":
        if not isinstance(val, str) or not _ICAO4_RE.match(val):
            raise _fail(f"airfield must be a 4-letter ICAO code, got {val!r}.")
        kw["airfield"] = val.upper()
    elif loc == "port":
        if not isinstance(val, str) or not _LOCODE_RE.match(val.upper()):
            raise _fail(f"port must be a 5-character UN/LOCODE like FIHEL, got {val!r}.")
        kw["port"] = val.upper()
    else:
        if not isinstance(val, str) or not EVENT_ID_RE.match(val):
            raise _fail(f"event_id must be an event id like evt_<26 chars>, got {val!r}.")
        kw["event_id"] = val
    return kw


def _parse_facility_data(data: dict) -> SkillRequest:
    extra = sorted(str(k) for k in data if k not in _FAC_KEYS)
    if extra:
        raise _fail(f"Unknown key(s) in data part: {', '.join(extra)}. Allowed: {', '.join(_FAC_KEYS)}.")
    kw: dict[str, Any] = _parse_locator(data, "find_facilities")
    if data.get("kind") is not None:
        kinds = _str_list(data["kind"], "kind")
        if not kinds or any(k not in _FAC_KINDS for k in kinds):
            raise _fail("kind must be hospital, police or fire_station (or a list of them).")
        kw["kinds"] = tuple(dict.fromkeys(kinds))
    if data.get("speciality") is not None:
        specs = _str_list(data["speciality"], "speciality")
        kw["speciality"] = tuple(specs) or None
    if "emergency" in data and data["emergency"] is not None:
        if not isinstance(data["emergency"], bool):
            raise _fail("emergency must be true or false.")
        kw["emergency"] = data["emergency"]
    if "radius_km" in data and data["radius_km"] is not None:
        kw["radius_km"] = _fac_radius(data["radius_km"])
    return SkillRequest(skill="find_facilities", limit=_fac_limit(data["limit"]) if data.get("limit") is not None else 10, **kw)


def _fac_site(tokens: list[str], i: int) -> tuple[dict[str, Any], int]:
    if i >= len(tokens):
        raise _fail("I need a place: an ICAO code, a UN/LOCODE or lon,lat.")
    tok = tokens[i]
    low = tok.lower()
    forced = None
    if low in ("port", "airport", "airfield"):
        forced = "port" if low == "port" else "airfield"
        i += 1
        if i >= len(tokens):
            raise _fail(f"'{tok}' needs a code.")
        tok = tokens[i]
    if tok.endswith(",") and i + 1 < len(tokens):  # "14.26, 50.10"
        tok += tokens[i + 1]
        i += 1
    i += 1
    if forced is None and _LONLAT_RE.match(tok):
        lon, lat = (float(x) for x in tok.split(","))
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise _fail(_SITE_MSG.format(tok))
        return {"near": (lon, lat)}, i
    if forced in (None, "airfield") and len(tok) == 4 and _ICAO4_RE.match(tok):
        return {"airfield": tok.upper()}, i
    if forced in (None, "port") and len(tok) == 5 and _LOCODE_RE.match(tok.upper()):
        return {"port": tok.upper()}, i
    raise _fail(_SITE_MSG.format(tok))


def _parse_tail(tokens: list[str], i: int, default_radius: float, max_radius: float) -> tuple[float, int, int]:
    """Parse the optional 'within|radius N [km]' and 'limit N' tail; returns (radius, limit, next index)."""
    radius, limit = default_radius, 10
    while i < len(tokens):
        low = tokens[i].lower()
        if low in ("within", "radius"):
            if i + 1 >= len(tokens):
                raise _fail(f"'{tokens[i]}' needs a number of km.")
            m = _RADIUS_RE.match(tokens[i + 1])
            if not m:
                raise _fail(f"'{tokens[i + 1]}' is not a radius like 10, 10km or 10.5 km.")
            radius = float(m.group(1))
            i += 2
            if not m.group(2) and i < len(tokens) and tokens[i].lower() == "km":
                i += 1
            if not 0 < radius <= max_radius:
                raise _fail(f"the radius must be greater than 0 and at most {max_radius:g} km.")
        elif low == "limit":
            if i + 1 >= len(tokens) or not tokens[i + 1].isdigit():
                raise _fail("limit must be a whole number from 1 to 50.")
            limit = _fac_limit(int(tokens[i + 1]))
            i += 2
        else:
            raise _fail(f"I could not understand {tokens[i]!r}. Use 'within N km' or 'limit N'.")
    return radius, limit, i


def _parse_facility_text(tokens: list[str]) -> SkillRequest:
    i = 0
    emergency = False
    if tokens[0].lower() == "emergency":
        emergency = True
        i = 1
    if i >= len(tokens):
        raise _fail("emergency needs a kind, e.g. 'emergency hospitals near LKPR'.")
    word = tokens[i].lower()
    i += 1
    kinds: tuple[str, ...] | None
    if word == "responders":
        kinds = None
    elif word in _KIND_WORDS:
        kinds = (_KIND_WORDS[word],)
        if word == "fire" and i < len(tokens) and tokens[i].lower() in ("station", "stations"):
            i += 1
    else:
        raise _fail("emergency applies to hospitals only.")
    if emergency and kinds != ("hospital",):
        raise _fail("emergency applies to hospitals only.")
    loc: dict[str, Any] = {}
    if i < len(tokens) and tokens[i].lower() == "for" and kinds is None:
        if i + 1 >= len(tokens) or not EVENT_ID_RE.match(tokens[i + 1]):
            raise _fail("responders for needs exactly one event id like evt_<26 chars>.")
        loc = {"event_id": tokens[i + 1]}
        i += 2
    elif i < len(tokens) and tokens[i].lower() in ("near", "at", "around"):
        loc, i = _fac_site(tokens, i + 1)
    else:
        raise _fail("I need 'near', 'at' or 'around' and a place (ICAO code, UN/LOCODE or lon,lat)"
                    + (" or 'for <event id>'." if kinds is None else "."))
    radius, limit, i = _parse_tail(tokens, i, 25.0, 100.0)
    return SkillRequest(skill="find_facilities", kinds=kinds, radius_km=radius, limit=limit,
                        emergency=True if emergency else None, **loc)


_HAZ_KINDS: tuple[str, ...] = get_args(Kind)
_HAZ_STATUSES: tuple[str, ...] = get_args(Status)
_HAZ_KEYS = ("skill", "near", "airfield", "port", "event_id", "kind", "status", "radius_km", "limit")
_HAZ_WORDS: dict[str, tuple[str, ...] | None] = {
    "hazard": None, "hazards": None,
    "fires": ("wildfire", "burnt_area"), "wildfire": ("wildfire", "burnt_area"), "wildfires": ("wildfire", "burnt_area"),
    "flood": ("flood",), "floods": ("flood",),
}
_HAZ_RADIUS_MSG = "radius_km must be a number greater than 0 and at most 500, got {!r}."


def _haz_radius(value: Any) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        try:
            ok = 0 < float(value) <= 500
        except (OverflowError, ValueError):
            ok = False
    if not ok:
        raise _fail(_HAZ_RADIUS_MSG.format(value))
    return float(value)


def _haz_values(value: Any, name: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
    items = _str_list(value, name)
    if not items or any(x not in allowed for x in items):
        raise _fail(f"{name} must be one or more of {', '.join(allowed)}.")
    return tuple(dict.fromkeys(items))


def _parse_hazard_data(data: dict) -> SkillRequest:
    extra = sorted(str(k) for k in data if k not in _HAZ_KEYS)
    if extra:
        raise _fail(f"Unknown key(s) in data part: {', '.join(extra)}. Allowed: {', '.join(_HAZ_KEYS)}.")
    kw = _parse_locator(data, "find_hazards")
    if data.get("kind") is not None:
        kw["kinds"] = _haz_values(data["kind"], "kind", _HAZ_KINDS)
    if data.get("status") is not None:
        kw["statuses"] = _haz_values(data["status"], "status", _HAZ_STATUSES)
    radius = _haz_radius(data["radius_km"]) if data.get("radius_km") is not None else 50.0
    limit = _fac_limit(data["limit"]) if data.get("limit") is not None else 10
    return SkillRequest(skill="find_hazards", radius_km=radius, limit=limit, **kw)


def _is_hazard_head(head: list[str]) -> bool:
    low = [t.lower() for t in head[:2]]
    return low[0] in _HAZ_WORDS or (low[0] == "active" and len(low) > 1 and low[1] in _HAZ_WORDS)


def _parse_hazard_text(tokens: list[str]) -> SkillRequest:
    i = 0
    statuses: tuple[str, ...] | None = None
    if tokens[0].lower() == "active":
        statuses = ("active",)
        i = 1
    kinds = _HAZ_WORDS[tokens[i].lower()]
    i += 1
    loc: dict[str, Any] = {}
    if i < len(tokens) and tokens[i].lower() == "for":
        if i + 1 >= len(tokens) or not EVENT_ID_RE.match(tokens[i + 1]):
            raise _fail("hazards for needs exactly one event id like evt_<26 chars>.")
        loc = {"event_id": tokens[i + 1]}
        i += 2
    elif i < len(tokens) and tokens[i].lower() in ("near", "at", "around"):
        loc, i = _fac_site(tokens, i + 1)
    else:
        raise _fail("I need 'near', 'at' or 'around' and a place (ICAO code, UN/LOCODE or lon,lat) or 'for <event id>'.")
    radius, limit, i = _parse_tail(tokens, i, 50.0, 500.0)
    return SkillRequest(skill="find_hazards", kinds=kinds, statuses=statuses, radius_km=radius, limit=limit, **loc)


_WX_KEYS = ("skill", "near", "airfield", "port", "event_id", "at", "radius_km")


def _parse_weather_data(data: dict) -> SkillRequest:
    extra = sorted(str(k) for k in data if k not in _WX_KEYS)
    if extra:
        raise _fail(f"Unknown key(s) in data part: {', '.join(extra)}. Allowed: {', '.join(_WX_KEYS)}.")
    kw = _parse_locator(data, "get_weather")
    at = data.get("at")
    if at is not None:
        try:
            ok = isinstance(at, str) and datetime.fromisoformat(at.replace("Z", "+00:00")).tzinfo is not None
        except ValueError:
            ok = False
        if not ok:
            raise _fail(f"at must be an ISO 8601 time with Z or an offset, got {at!r}.")
        kw["at"] = at
    radius = _fac_radius(data["radius_km"]) if data.get("radius_km") is not None else 25.0
    return SkillRequest(skill="get_weather", radius_km=radius, **kw)


def _parse_weather_text(tokens: list[str]) -> SkillRequest:
    i = 1
    if i < len(tokens) and tokens[i].lower() == "for":
        if i + 2 != len(tokens) or not EVENT_ID_RE.match(tokens[i + 1]):
            raise _fail("weather for needs exactly one event id like evt_<26 chars>.")
        return SkillRequest(skill="get_weather", event_id=tokens[i + 1])
    if i < len(tokens) and tokens[i].lower() in ("near", "at", "around"):
        loc, i = _fac_site(tokens, i + 1)
        if i < len(tokens):
            raise _fail(f"I could not understand {tokens[i]!r}. Use 'weather at <place>' or 'weather for <event id>'.")
        return SkillRequest(skill="get_weather", **loc)
    raise _fail("I need 'at' and a place (ICAO code, UN/LOCODE or lon,lat) or 'for <event id>'.")


def _parse_data(data: dict) -> SkillRequest:
    if data.get("skill") == "get_weather":
        return _parse_weather_data(data)
    if data.get("skill") == "find_facilities":
        return _parse_facility_data(data)
    if data.get("skill") == "find_hazards":
        return _parse_hazard_data(data)
    allowed = {"skill", "filter", "limit", "id"}
    extra = sorted(str(k) for k in data if k not in allowed)
    if extra:
        raise _fail(f"Unknown key(s) in data part: {', '.join(extra)}. Allowed: skill, filter, limit, id.")
    skill = data.get("skill")
    if skill is None:
        raise _fail("The data part needs a 'skill' (query_events, explain_event, watch, status, find_facilities, find_hazards or get_weather).")
    if skill not in _SKILLS:
        raise _fail(f"Unknown skill {skill!r}. Use one of: query_events, explain_event, watch, status, find_facilities, find_hazards, get_weather.")
    if skill == "status":
        if len(data) > 1:
            raise _fail("status takes no other fields.")
        return SkillRequest(skill="status")
    if skill == "explain_event":
        if "filter" in data or "limit" in data:
            raise _fail("explain_event takes only 'id'.")
        eid = data.get("id")
        if not isinstance(eid, str) or not EVENT_ID_RE.match(eid):
            raise _fail(f"explain_event needs 'id' as an event id like evt_<26 chars>, got {eid!r}.")
        return SkillRequest(skill="explain_event", event_id=eid)
    if "id" in data:
        raise _fail(f"'id' only applies to explain_event, not {skill}.")
    raw = data.get("filter")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise _fail("'filter' must be an object of EventFilter fields.")
    flt = _build_filter(dict(raw))
    if skill == "watch":
        if "limit" in data:
            raise _fail("limit only applies to queries, not watch.")
        return SkillRequest(skill="watch", filter=flt)
    limit = _parse_limit(data["limit"]) if "limit" in data else 50
    return SkillRequest(skill="query_events", filter=flt, limit=limit)


def _parse_text(text: str, now: datetime) -> SkillRequest:
    tokens = text.split()
    if not tokens:
        raise _fail("I received no request.")
    head = tokens[1:] if tokens[0].lower() in ("find", "show", "list") and len(tokens) > 1 else tokens
    if head[0].lower() == "weather":
        return _parse_weather_text(head)
    if _is_hazard_head(head):
        return _parse_hazard_text(head)
    if head[0].lower() in _KIND_WORDS or head[0].lower() in ("responders", "emergency"):
        return _parse_facility_text(head)
    verb = tokens[0].lower()
    rest = tokens[1:]

    if verb == "explain":
        if len(rest) != 1 or not EVENT_ID_RE.match(rest[0]):
            raise _fail("explain needs exactly one event id like evt_<26 chars>.")
        return SkillRequest(skill="explain_event", event_id=rest[0])
    if verb == "status":
        if rest:
            raise _fail("status takes no arguments.")
        return SkillRequest(skill="status")
    if verb == "watch":
        skill: Skill = "watch"
    elif verb in _QUERY_VERBS:
        skill = "query_events"
    else:
        raise _fail(f"I could not understand {tokens[0]!r} (unknown word; start with events, watch or explain).")

    kw: dict[str, Any] = {}
    limit = 50

    def add(key: str, items: list[str]) -> None:
        kw.setdefault(key, [])
        kw[key].extend(items)

    def arg(i: int, name: str) -> str:
        if i + 1 >= len(rest):
            raise _fail(f"{name!r} needs a value.")
        return rest[i + 1]

    i = 0
    while i < len(rest):
        tok = rest[i]
        low = tok.lower()
        if low in _FILLERS:
            i += 1
        elif low in ("icao24", "aircraft"):
            add("icao24", [x for x in arg(i, tok).split(",") if x])
            i += 2
        elif low == "mmsi":
            vals = [x for x in arg(i, tok).split(",") if x]
            for v in vals:
                if not _MMSI_RE.match(v):
                    raise _fail(f"'{v}' is not a 9-digit MMSI.")
            add("mmsi", vals)
            i += 2
        elif low == "imo":
            vals = [x[3:] if x.lower().startswith("imo") else x for x in arg(i, tok).split(",") if x]
            for v in vals:
                if not _IMO_RE.match(v):
                    raise _fail(f"'{v}' is not a 7-digit IMO number.")
            add("imo", vals)
            i += 2
        elif low == "port" or (low == "at" and i + 1 < len(rest) and rest[i + 1].lower() == "port"):
            n = i + (1 if low == "port" else 2)
            if n >= len(rest):
                raise _fail("'port' needs a value.")
            vals = [x.upper() for x in rest[n].split(",") if x]
            for v in vals:
                if not _LOCODE_RE.match(v):
                    raise _fail(f"'{v}' is not a 5-character UN/LOCODE like FIHEL.")
            add("port", vals)
            i = n + 1
        elif low in ("at", "airfield", "airport"):
            vals = [x for x in arg(i, tok).split(",") if x]
            for v in vals:
                if not _ICAO4_RE.match(v):
                    raise _fail(f"{v!r} is not a 4-letter ICAO airfield code.")
            add("airfield", [v.upper() for v in vals])
            i += 2
        elif low == "type" or low in _TYPE_ALIASES:
            if low == "type":
                val, step = arg(i, tok), 2
            else:
                val, step = low, 1
            canon = _TYPE_ALIASES.get(val.lower())
            if canon is None:
                raise _fail(f"Unknown type {val!r}. Use airport_disruption, watchlist_flight or watchlist_vessel.")
            add("type", [canon])
            i += step
        elif low == "last":
            if skill == "watch":
                raise _fail("last/limit only apply to queries, not watch.")
            m = _LAST_RE.match(arg(i, tok).lower())
            if not m or int(m.group(1)) < 1:
                raise _fail(f"'last' needs a duration like 90m, 24h or 7d, got {arg(i, tok)!r}.")
            kw["since"] = now - timedelta(**{_UNIT[m.group(2)]: int(m.group(1))})
            i += 2
        elif low == "limit":
            if skill == "watch":
                raise _fail("last/limit only apply to queries, not watch.")
            val = arg(i, tok)
            if not val.isdigit():
                raise _fail(f"limit must be a whole number from 1 to 100, got {val!r}.")
            limit = _parse_limit(int(val))
            i += 2
        elif low in ("min_score", "min_confidence"):
            val = arg(i, tok)
            try:
                kw[low] = float(val)
            except ValueError:
                raise _fail(f"{low} needs a number from 0 to 1, got {val!r}.") from None
            i += 2
        elif low == "bbox":
            kw["bbox"] = arg(i, tok)
            i += 2
        elif low == "h3":
            add("h3", [x for x in arg(i, tok).split(",") if x])
            i += 2
        else:
            hint = " (registration and callsign are not supported; use icao24)" if low in (
                "registration", "reg", "callsign",
            ) else " (unknown word)"
            raise _fail(f"I could not understand {tok!r}{hint}. Use a data part or short text.")
    flt = _build_filter(kw)
    if skill == "watch":
        return SkillRequest(skill="watch", filter=flt)
    return SkillRequest(skill="query_events", filter=flt, limit=limit)


def parse_message(text: str, data: dict | None, now: datetime) -> SkillRequest:
    """`data` is the first data part of the user message as a Python dict (or None; numbers are
    floats); `text` is the joined text parts ('' if none). A data part wins over text. Raises
    NeedInput on anything unusable. Pure: no I/O, `now` injected."""
    if data is not None:
        if not isinstance(data, dict):
            raise _fail("The data part must be a JSON object.")
        return _parse_data(data)
    return _parse_text(text or "", now)
