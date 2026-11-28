"""A2A request parser: data part or short text -> SkillRequest (pure, no I/O, no SDK)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import ValidationError

from seclayer.filters import EventFilter
from seclayer.models import EVENT_ID_RE

Skill = Literal["query_events", "explain_event", "watch", "status"]


@dataclass(frozen=True)
class SkillRequest:
    skill: Skill
    filter: EventFilter | None = None  # query_events, watch: ALWAYS an EventFilter; explain_event: None
    limit: int = 50  # query_events only (1..100)
    event_id: str | None = None  # explain_event


class NeedInput(Exception):
    """Request cannot be served as sent. str(exc) is the human message (includes EXAMPLES)."""


EXAMPLES: tuple[str, ...] = (
    "events at EKCH last 24h",
    "events type watchlist_flight icao24 00ffee limit 10",
    "explain evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
    "watch icao24 4b1814",
    'data part: {"skill": "query_events", "filter": {"airfield": ["EKCH"]}, "limit": 20}',
    "events at port FIHEL last 24h",
    "watch mmsi 273123456",
    "status",
)

_SKILLS = ("query_events", "explain_event", "watch", "status")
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


def _parse_data(data: dict) -> SkillRequest:
    allowed = {"skill", "filter", "limit", "id"}
    extra = sorted(str(k) for k in data if k not in allowed)
    if extra:
        raise _fail(f"Unknown key(s) in data part: {', '.join(extra)}. Allowed: skill, filter, limit, id.")
    skill = data.get("skill")
    if skill is None:
        raise _fail("The data part needs a 'skill' (query_events, explain_event, watch or status).")
    if skill not in _SKILLS:
        raise _fail(f"Unknown skill {skill!r}. Use one of: query_events, explain_event, watch, status.")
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
