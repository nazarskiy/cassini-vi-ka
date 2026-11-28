"""Synthetic heatmap builder for tests (T02b extends this module)."""

from __future__ import annotations

import gzip
import io
import re
import struct
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .config import HistorySettings
from .github import tag_for
from .heatmap import INDEX_RECORDS, MARKER_HEX, slot_start
from .plan import repo_for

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


def make_settings(data_dir: Path, **kw) -> HistorySettings:
    """Settings for tests: no token from the environment, no .env surprises."""
    kw.setdefault("GITHUB_TOKEN", None)
    return HistorySettings(data_dir=data_dir, **kw)


def build_tar(members: Sequence[tuple[str, bytes]]) -> bytes:
    """ustar archive; names as given (a trailing '/' makes a directory), at least two zero blocks at the end."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.mtime = 0
            if name.endswith("/"):
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_day_tar(day: date, heatmaps: Mapping[int, bytes], order: Sequence[int] | None = None) -> bytes:
    """./ dir, LICENSE, README, acas, heatmap members in `order` (default ascending), then traces."""
    order = list(order) if order is not None else sorted(heatmaps)
    members: list[tuple[str, bytes]] = [
        ("./", b""),
        ("./LICENSE-ODbL.txt", b"license " + day.isoformat().encode()),
        ("./README.txt", b"readme"),
        ("./acas/acas.csv.gz", b"acas"),
    ]
    members += [(f"./heatmap/{s:02d}.bin.ttf", heatmaps[s]) for s in order]
    members.append(("./traces/ab/trace_full_xxxxab.json", b"{}"))
    return build_tar(members)


class _Chunks(httpx.SyncByteStream):
    """A body that is streamed, so `iter_raw` works on mock responses like on real ones."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def __iter__(self):
        for i in range(0, len(self._data), 4096):
            yield self._data[i : i + 4096]


def _streamed(status: int, body: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    h = {"content-length": str(len(body)), **(headers or {})}
    return httpx.Response(status, headers=h, stream=_Chunks(body))


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    url: str
    range: str | None
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def range_length(self) -> int | None:
        m = re.fullmatch(r"bytes=(\d+)-(\d+)", self.range or "")
        return int(m.group(2)) - int(m.group(1)) + 1 if m else None


class FakeGitHub:
    """Handler for httpx.MockTransport: GitHub API, release HEAD redirects and signed Range downloads.

    Knobs (plain attributes): api_rate_limited, probe_rate_limited, signed_urls (a list consumed per HEAD, the
    last entry repeats), forbid (urls answering 403), ignore_range, cr_start_shift, cr_total, always_status,
    drop_after_bytes (one shot), corrupt(abs_offset, times).
    """

    def __init__(self) -> None:
        self.tars: dict[date, bytes] = {}
        self.requests: list[RecordedRequest] = []
        self.api_rate_limited = False
        self.probe_rate_limited = False
        self.signed_urls: list[str] | None = None
        self.forbid: set[str] = set()
        self.ignore_range = False
        self.cr_start_shift = 0
        self.cr_total: int | None = None
        self.always_status: int | None = None
        self.drop_after_bytes: int | None = None
        self._flips: dict[int, int] = {}
        self._head_n = 0

    def add_day(self, day: date, tar: bytes) -> None:
        self.tars[day] = tar

    def corrupt(self, offset: int, times: int = 1) -> None:
        self._flips[offset] = times

    def signed_url_for(self, day: date, sig: str = "1", se: str = "2099-01-01T00:00:00Z") -> str:
        tag = tag_for(day)
        se_q = se.replace(":", "%3A")
        return f"https://release-assets.githubusercontent.com/asset/{tag}/{tag}.tar.aa?sig={sig}&se={se_q}"

    def _day_for_tag(self, tag: str) -> date | None:
        return next((d for d in self.tars if tag_for(d) == tag), None)

    def _log(self, req: httpx.Request, resp: httpx.Response) -> httpx.Response:
        self.requests.append(RecordedRequest(req.method, str(req.url), req.headers.get("range"), resp.status_code,
                                             dict(req.headers)))
        return resp

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = urlsplit(str(req.url))
        if url.netloc == "api.github.com":
            return self._log(req, self._api(url.path))
        if url.netloc == "github.com" and req.method == "HEAD":
            return self._log(req, self._head(url.path))
        if url.netloc == "release-assets.githubusercontent.com" and req.method == "GET":
            return self._log(req, self._get(req, url))
        return self._log(req, httpx.Response(404))

    def _api(self, path: str) -> httpx.Response:
        if self.api_rate_limited:
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1795000000"})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/releases/tags/(.+)", path)
        day = self._day_for_tag(m.group(2)) if m else None
        if not m or day is None or repo_for(day) != m.group(1):
            return httpx.Response(404, json={"message": "Not Found"})
        tag = m.group(2)
        return httpx.Response(200, json={"tag_name": tag, "assets": [
            {"name": f"{tag}.tar.aa", "size": len(self.tars[day])},
            {"name": f"{tag}.tar.ab", "size": 1000},
        ]})

    def _head(self, path: str) -> httpx.Response:
        if self.probe_rate_limited:
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1795000000"})
        m = re.fullmatch(r"/[^/]+/[^/]+/releases/download/([^/]+)/(.+)", path)
        day = self._day_for_tag(m.group(1)) if m else None
        if not m or day is None or m.group(2) != f"{m.group(1)}.tar.aa":
            return httpx.Response(404)
        urls = self.signed_urls or [self.signed_url_for(day)]
        loc = urls[min(self._head_n, len(urls) - 1)]
        self._head_n += 1
        return httpx.Response(302, headers={"location": loc})

    def _get(self, req: httpx.Request, url) -> httpx.Response:
        if str(req.url) in self.forbid:
            return httpx.Response(403)
        if self.always_status:
            return httpx.Response(self.always_status)
        m = re.fullmatch(r"/asset/([^/]+)/.+", url.path)
        day = self._day_for_tag(m.group(1)) if m else None
        if day is None:
            return httpx.Response(404)
        tar = self.tars[day]
        if self.ignore_range or "range" not in req.headers:
            return _streamed(200, tar)
        rm = re.fullmatch(r"bytes=(\d+)-(\d+)", req.headers["range"])
        a, b = int(rm.group(1)), min(int(rm.group(2)), len(tar) - 1)
        data = bytearray(tar[a : b + 1])
        for off in list(self._flips):
            if a <= off <= b and self._flips[off] > 0:
                data[off - a] ^= 0xFF
                self._flips[off] -= 1
        body = bytes(data)
        headers = {"content-range": f"bytes {a + self.cr_start_shift}-{b}/{self.cr_total or len(tar)}"}
        if self.drop_after_bytes is not None:
            body, self.drop_after_bytes = body[: self.drop_after_bytes], None
        return _streamed(206, body, headers)


def synthetic_heatmaps(day: date, slots: Sequence[int], ekch_slots: Sequence[int] = ()) -> dict[int, bytes]:
    """Valid tiny heatmaps; the slots in `ekch_slots` hold two aircraft near Copenhagen (EKCH)."""
    out = {}
    for s in slots:
        pos = (
            [HmPos(0, 0x4ACA83, 55.63, 12.68, alt=9), HmPos(1, 0x4ACA83, 55.62, 12.67, alt=10),
             HmPos(0, 0x45FE4B, 55.61, 12.65, alt=-123, gs=-1, addrtype=1)]
            if s in ekch_slots else []
        )
        out[s] = build_heatmap(day, s, pos, [HmInfo(0, 0x4ACA83, 6015, b"NSZ2913 ")] if pos else [])
    return out
