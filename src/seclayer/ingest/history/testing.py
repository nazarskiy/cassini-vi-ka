"""Synthetic heatmap builder for tests (T02b extends this module)."""

from __future__ import annotations

import gzip
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from .heatmap import INDEX_RECORDS, MARKER_HEX, slot_start

_REC = struct.Struct("<Iiihh")


@dataclass(frozen=True)
class HmPos:
    slice: int
    icao24: int
    lat: float
    lon: float
    alt: int = 100  # raw: 25 ft units
    gs: int = 1500  # raw: 0.1 kt
    addrtype: int = 0
    non_icao: bool = False


@dataclass(frozen=True)
class HmInfo:
    slice: int
    icao24: int
    squawk: int = 1000  # decimal digits of the octal squawk
    callsign: bytes = b"TEST1   "
    non_icao: bool = False


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 2**32 if v >= 2**31 else v


def build_heatmap(
    day: date,
    slot: int,
    positions: Sequence[HmPos] = (),
    infos: Sequence[HmInfo] = (),
    *,
    n_slices: int = INDEX_RECORDS,
    gzipped: bool = True,
    first_marker_offset_ms: int = 0,
) -> bytes:
    """Index (180 records), then per slice a marker, its info records and its position records."""
    t0 = int(slot_start(day, slot).timestamp() * 1000) + first_marker_offset_ms
    body: list[bytes] = []
    marker_recs: list[int] = []
    rec_no = INDEX_RECORDS
    for s in range(n_slices):
        ms = t0 + s * 10_000
        marker_recs.append(rec_no)
        body.append(_REC.pack(MARKER_HEX, _s32(ms >> 32), _s32(ms), 10_000, 0))
        rec_no += 1
        for i in (x for x in infos if x.slice == s):
            cs = i.callsign.ljust(8, b" ")[:8]
            hx = (i.icao24 & 0xFFFFFF) | (1 << 24 if i.non_icao else 0)
            body.append(struct.pack("<Ii8s", hx, 2**30 | i.squawk, cs))
            rec_no += 1
        for p in (x for x in positions if x.slice == s):
            hx = (p.icao24 & 0xFFFFFF) | (1 << 24 if p.non_icao else 0) | (p.addrtype << 27)
            body.append(_REC.pack(hx, round(p.lat * 1e6), round(p.lon * 1e6), p.alt, p.gs))
            rec_no += 1
    index = [_REC.pack(marker_recs[k] if k < len(marker_recs) else 0, 0, 0, 0, 0) for k in range(INDEX_RECORDS)]
    raw = b"".join(index + body)
    return gzip.compress(raw, mtime=0) if gzipped else raw
