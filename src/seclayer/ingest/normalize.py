"""Pure normalization of readsb-style aircraft records to STATE_SCHEMA rows."""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from .schema import STATE_COLUMNS, STATE_SCHEMA

log = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_HEX_RE = re.compile(r"^[0-9a-f]{6}$")
_TYPE_RE = re.compile(r"^[A-Z0-9]{2,4}$")
_SQUAWK_RE = re.compile(r"^[0-7]{4}$")
_PSEUDO = frozenset({"TWR", "GND"})  # pseudo registration/type of ground vehicles


def parse_now_ms(now: float | int) -> int:
    """now < 1e11 means seconds (the deprecated v2 shape), else ms. Returns int ms."""
    return int(round(now * 1000)) if now < 1e11 else int(now)


def _num(v: Any) -> float | None:
    """A finite number (bool and strings do not count) or None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _int_in(v: Any, lo: int, hi: int) -> int | None:
    x = _num(v)
    if x is None:
        return None
    x = int(round(x))
    return x if lo <= x <= hi else None


def _text(v: Any) -> str | None:
    return v.strip() or None if isinstance(v, str) else None


def normalize_aircraft(
    aircraft: Sequence[Mapping[str, Any]],
    *,
    now_ms: int,
    source: str,
    max_seen_pos_s: float | None = 60.0,
) -> pl.DataFrame:
    """Pure. Returns a DataFrame with schema == STATE_SCHEMA (possibly empty).

    Logs one DEBUG line with the counts of dropped records. Never raises on a malformed record;
    raises TypeError if `aircraft` is not a list.
    """
    if not isinstance(aircraft, list):
        raise TypeError(f"aircraft must be a list, got {type(aircraft).__name__}")
    cols: dict[str, list[Any]] = {c: [] for c in STATE_COLUMNS}
    dropped: Counter[str] = Counter()
    for rec in aircraft:
        row, reason = _normalize_one(rec, now_ms=now_ms, source=source, max_seen=max_seen_pos_s)
        if row is None:
            dropped[reason] += 1
            continue
        for c in STATE_COLUMNS:
            cols[c].append(row[c])
    log.debug("normalize %s: kept %d, dropped %s", source, len(cols["icao24"]), dict(dropped))
    return pl.DataFrame(cols, schema=STATE_SCHEMA)


def _normalize_one(
    rec: Any, *, now_ms: int, source: str, max_seen: float | None
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(rec, Mapping):
        return None, "not_a_record"
    hex_ = rec.get("hex")
    icao24 = hex_.strip().lower() if isinstance(hex_, str) else ""
    if not _HEX_RE.match(icao24):
        return None, "bad_hex"
    lat, lon = _num(rec.get("lat")), _num(rec.get("lon"))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None, "bad_position"
    age = next((a for a in (_num(rec.get("seen_pos")), _num(rec.get("seen"))) if a is not None and a >= 0), None)
    if age is None:
        return None, "no_age"
    if max_seen is not None and age > max_seen:
        return None, "stale"

    alt_baro = rec.get("alt_baro")
    on_ground = alt_baro == "ground"
    track = _num(rec.get("track"))
    gs = _num(rec.get("gs"))
    reg = _text(rec.get("r"))
    reg = reg.upper() if reg else None
    typ = _text(rec.get("t"))
    typ = typ.upper() if typ else None
    callsign = _text(rec.get("flight"))
    squawk = rec.get("squawk")
    pos_type = rec.get("type")
    return {
        "icao24": icao24,
        "t": _EPOCH + timedelta(milliseconds=now_ms - round(age * 1000)),
        "lat": lat,
        "lon": lon,
        "alt_baro_ft": None if on_ground else _int_in(alt_baro, -2000, 60000),
        "alt_geom_ft": None if on_ground else _int_in(rec.get("alt_geom"), -2000, 65000),
        "gs_kt": gs if gs is not None and 0 <= gs <= 1500 else None,
        "track_deg": round(track, 2) % 360 if track is not None else None,
        "baro_rate_fpm": _int_in(rec.get("baro_rate"), -20000, 20000),
        "callsign": None if callsign is None or set(callsign) == {"0"} else callsign,
        "registration": None if reg in _PSEUDO else reg,
        "type_code": typ if typ and typ not in _PSEUDO and _TYPE_RE.match(typ) else None,
        "squawk": squawk if isinstance(squawk, str) and _SQUAWK_RE.match(squawk) else None,
        "on_ground": on_ground,
        "nic": _int_in(rec.get("nic"), 0, 11),
        "nacp": _int_in(rec.get("nac_p"), 0, 11),
        "source": source,
        "pos_type": pos_type.lower() if isinstance(pos_type, str) else None,
    }, ""
