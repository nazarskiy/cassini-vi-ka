"""AISStream.io websocket ingest (T33): a second live AIS source for monitored ports outside Digitraffic's area.

One thread with its own asyncio loop, one websocket connection. Positions and static data are written into the same
`data/vessels/` layout as Digitraffic (source="aisstream"). The API key is read from os.environ only and is only
ever placed into the subscription frame: never stored in settings, status, logs or exception text.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from pydantic_settings import BaseSettings, SettingsConfigDict

from seclayer.models import UtcDatetime, _Base, utcnow
from seclayer.sites import PortSite, SiteRegistry

from .normalize import (
    FUTURE_TOLERANCE,
    POSITION_SCHEMA,
    STATIC_SCHEMA,
    _angle,
    _heading,
    _imo,
    _is_int,
    _is_num,
    _sog,
    clean_text,
    normalize_mmsi,
)
from .writer import update_static, write_positions_atomic

log = logging.getLogger(__name__)

URL = "wss://stream.aisstream.io/v0/stream"
ENV_KEY = "AISSTREAM_API_KEY"
MAX_BOXES = 20  # self-imposed cap (AISStream documents no box limit)
DIGITRAFFIC_BBOX = (58.5, 17.0, 70.5, 32.5)  # lat_lo, lon_lo, lat_hi, lon_hi
SOURCE = "aisstream"
MESSAGE_TYPES = ["PositionReport", "StandardClassBPositionReport", "ShipStaticData", "StaticDataReport"]
REJECT_WINDOW_S = 10.0
REJECTED_TEXT = "subscription rejected or invalid key"
MAX_AGE = timedelta(hours=24)


class AisStreamSettings(BaseSettings):
    # NOT a field: the API key is read from os.environ[ENV_KEY] only.
    model_config = SettingsConfigDict(
        env_prefix="SECLAYER_AISSTREAM_", extra="ignore", env_ignore_empty=True)

    url: str = URL
    flush_interval_s: float = 45.0
    static_flush_interval_s: float = 120.0
    backoff_initial_s: float = 2.0
    backoff_max_s: float = 120.0
    rejected_backoff_s: float = 60.0  # minimum backoff after a rejected subscription / invalid key
    resubscribe_debounce_s: float = 2.0
    registry_poll_s: float = 5.0
    idle_heartbeat_s: float = 60.0
    ping_interval_s: float = 20.0  # websockets keepalive
    ping_timeout_s: float = 20.0
    stale_after_s: float = 900.0  # no frame this long on a connection that already delivered one -> reconnect
    max_buffer_rows: int = 200_000  # hard cap; oldest dropped


ENV_FILE: str | Path | None = ".env"  # tests set this to None so the real .env is never read

_DEFAULT = object()


def resolve_api_key(env_file: object = _DEFAULT) -> str | None:
    """The key from os.environ first, else from the .env file (AisSettings); empty means unset. Never logged."""
    v = os.environ.get(ENV_KEY, "").strip()
    if v:
        return v
    from .settings import AisSettings  # noqa: PLC0415

    try:
        secret = AisSettings(_env_file=ENV_FILE if env_file is _DEFAULT else env_file).aisstream_api_key
    except Exception:  # noqa: BLE001
        return None
    v = secret.get_secret_value().strip() if secret is not None else ""
    return v or None


def aisstream_enabled() -> bool:
    return resolve_api_key() is not None


# -- boxes and subscription --------------------------------------------------------------------------------------
Box = list[list[float]]  # [[lat_lo, lon_lo], [lat_hi, lon_hi]]


def _inside_digitraffic(lat: float, lon: float) -> bool:
    la0, lo0, la1, lo1 = DIGITRAFFIC_BBOX
    return la0 <= lat <= la1 and lo0 <= lon <= lo1


def _port_box(p: PortSite) -> Box:
    r = p.radius_nm * 1.05 + 0.5  # nm
    dlat = r / 60.0
    dlon = r / (60.0 * max(math.cos(math.radians(p.lat)), 0.01))
    return [[max(-90.0, round(p.lat - dlat, 4)), max(-180.0, round(p.lon - dlon, 4))],
            [min(90.0, round(p.lat + dlat, 4)), min(180.0, round(p.lon + dlon, 4))]]


def _overlap(a: Box, b: Box) -> bool:
    return a[0][0] <= b[1][0] and b[0][0] <= a[1][0] and a[0][1] <= b[1][1] and b[0][1] <= a[1][1]


def _union(a: Box, b: Box) -> Box:
    return [[min(a[0][0], b[0][0]), min(a[0][1], b[0][1])], [max(a[1][0], b[1][0]), max(a[1][1], b[1][1])]]


def subscription_boxes(ports: Iterable[PortSite],
                       on_truncate: Callable[[int, int], None] | None = None) -> list[Box]:
    """[[[lat1, lon1], [lat2, lon2]], ...]: one box per port outside DIGITRAFFIC_BBOX, merged, capped, clamped."""
    eligible = sorted((p for p in ports if not _inside_digitraffic(p.lat, p.lon)),
                      key=lambda p: (p.added_at, p.locode))
    boxes = [_port_box(p) for p in eligible]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if _overlap(boxes[i], boxes[j]):
                    boxes[i] = _union(boxes[i], boxes[j])
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    if len(boxes) > MAX_BOXES:
        if on_truncate:
            on_truncate(len(boxes), MAX_BOXES)
        boxes = boxes[:MAX_BOXES]
    return boxes


def build_subscription(api_key: str, boxes) -> dict:
    return {"APIKey": api_key, "BoundingBoxes": boxes, "FilterMessageTypes": list(MESSAGE_TYPES)}


# -- parsing -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Position:
    row: dict


@dataclass(frozen=True)
class Static:
    row: dict


@dataclass(frozen=True)
class Confirmation:
    pass


@dataclass(frozen=True)
class ErrorFrame:
    text: str


@dataclass(frozen=True)
class Ignored:
    reason: str = ""


ParsedMessage = Position | Static | Confirmation | ErrorFrame | Ignored

_TIME_RE = re.compile(
    r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d+))?\s*(Z|[+-]\d\d:?\d\d)?")


def _parse_time(v: object) -> datetime | None:
    if not isinstance(v, str):
        return None
    m = _TIME_RE.match(v.strip())
    if not m:
        return None
    y, mo, d, h, mi, s, frac, tz = m.groups()
    try:
        us = int((frac or "0")[:6].ljust(6, "0"))
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), us, tzinfo=UTC)
    except ValueError:
        return None
    if tz and tz != "Z":
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        dt -= sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return dt


def _lower(d: object) -> dict:
    return {str(k).lower(): v for k, v in d.items()} if isinstance(d, dict) else {}


def _msg_time(meta: dict, received_at: datetime) -> datetime | None:
    t = _parse_time(meta.get("time_utc")) or received_at
    if t > received_at + FUTURE_TOLERANCE or t < received_at - MAX_AGE:
        return None
    return t


def _valid_latlon(lat: object, lon: object) -> tuple[float, float] | None:
    if not (_is_num(lat) and _is_num(lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):  # type: ignore[operator]
        return None
    return float(lat), float(lon)  # type: ignore[arg-type]


def parse_message(raw: str | bytes, received_at: datetime) -> ParsedMessage:
    """Tolerant parser; never raises."""
    try:
        return _parse(raw, received_at)
    except Exception as exc:  # noqa: BLE001
        return Ignored(f"parse error {type(exc).__name__}")


def _parse(raw: str | bytes, received_at: datetime) -> ParsedMessage:
    if isinstance(raw, bytes | bytearray):
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            return Ignored("undecodable")
    try:
        d = json.loads(raw)
    except ValueError:
        return Ignored("not json")
    if not isinstance(d, dict):
        return Ignored("not an object")
    if "error" in d:
        return ErrorFrame(str(d["error"]))
    mt = d.get("MessageType")
    if mt == "SubscriptionConfirmation":
        return Confirmation()
    if mt not in MESSAGE_TYPES:
        return Ignored("unknown type")
    msg = d.get("Message")
    body = msg.get(mt) if isinstance(msg, dict) else None
    if not isinstance(body, dict):
        return Ignored("no body")
    meta = _lower(d.get("MetaData"))
    t = _msg_time(meta, received_at)
    if t is None:
        return Ignored("time out of range")
    if mt in ("PositionReport", "StandardClassBPositionReport"):
        mmsi = normalize_mmsi(body.get("UserID")) or normalize_mmsi(meta.get("mmsi"))
        if mmsi is None:
            return Ignored("bad mmsi")
        pos = (_valid_latlon(body.get("Latitude"), body.get("Longitude"))
               or _valid_latlon(meta.get("latitude"), meta.get("longitude")))
        if pos is None:
            return Ignored("no valid position")
        nav = body.get("NavigationalStatus")
        return Position({
            "mmsi": mmsi, "t": t, "lat": pos[0], "lon": pos[1],
            "sog": _sog(body.get("Sog")), "cog": _angle(body.get("Cog"), 360.0),
            "heading": _heading(body.get("TrueHeading")),
            "nav_status": nav if _is_int(nav) and 0 <= nav <= 14 else None,
            "source": SOURCE, "retrieved_at": received_at})
    mmsi = normalize_mmsi(meta.get("mmsi")) or normalize_mmsi(body.get("UserID"))
    if mmsi is None:
        return Ignored("bad mmsi")
    if mt == "ShipStaticData":
        st, dr = body.get("Type"), body.get("MaximumStaticDraught")
        row = {"mmsi": mmsi, "imo": _imo(body.get("ImoNumber")),
               "name": clean_text(body.get("Name")) or clean_text(meta.get("shipname")),
               "callsign": clean_text(body.get("CallSign")),
               "ship_type": st if _is_int(st) and 1 <= st <= 99 else None,
               "destination": clean_text(body.get("Destination")),
               "draught_m": float(dr) if _is_num(dr) and dr > 0 else None,  # type: ignore[operator]
               "updated_at": t}
    else:  # StaticDataReport: part A (name) and part B (callsign, type) arrive separately
        a, b = body.get("ReportA"), body.get("ReportB")
        a, b = (a if isinstance(a, dict) else {}), (b if isinstance(b, dict) else {})
        st = b.get("ShipType")
        row = {"mmsi": mmsi, "imo": None, "name": clean_text(a.get("Name")),
               "callsign": clean_text(b.get("CallSign")),
               "ship_type": st if _is_int(st) and 1 <= st <= 99 else None,
               "destination": None, "draught_m": None, "updated_at": t}
    if all(row[k] is None for k in ("imo", "name", "callsign", "ship_type", "destination", "draught_m")):
        return Ignored("empty static")
    return Static(row)


# -- status ------------------------------------------------------------------------------------------------------
class AisStreamStatus(_Base):
    updated_at: UtcDatetime
    state: Literal["connected", "connecting", "idle", "backoff"]
    last_ok_at: UtcDatetime | None = None
    last_error: str | None = None
    last_error_at: UtcDatetime | None = None
    boxes: int = 0
    rows_new_total: int = 0
    reconnects: int = 0


def status_path(data_dir: Path) -> Path:
    return data_dir / "status" / "aisstream_ingest.json"


def write_status(data_dir: Path, status: AisStreamStatus) -> None:
    path = status_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    try:
        tmp.write_text(status.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_status(data_dir: Path) -> AisStreamStatus | None:
    try:
        return AisStreamStatus.model_validate_json(status_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# -- ingest ------------------------------------------------------------------------------------------------------
class _RealClock:
    def now(self) -> datetime:
        return utcnow()

    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


@dataclass
class _Outcome:
    kind: str  # closed | idle | stop | rejected | stale | error
    seen: bool = False


class _Stale(Exception):
    pass


class AisStreamIngest:
    def __init__(self, registry: SiteRegistry, data_dir: Path, settings: AisStreamSettings | None = None, *,
                 api_key: str, connect=None, clock=None, stop: threading.Event | None = None,
                 jitter: Callable[[], float] | None = None) -> None:
        self._registry = registry
        self.data_dir = Path(data_dir)
        self.settings = settings or AisStreamSettings()
        self._api_key = api_key
        self._connect = connect
        self._clock = clock or _RealClock()
        self._stop = stop or threading.Event()
        self._jitter = jitter or (lambda: random.uniform(0.0, 0.2))
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # status
        self._state: str = "connecting"
        self._last_ok_at: datetime | None = None
        self._last_error: str | None = None
        self._last_error_at: datetime | None = None
        self._n_boxes = 0
        self._rows_new_total = 0
        self._dirty = True
        self._last_persist: float | None = None
        # boxes cache
        self._rev: int | None = None
        self._boxes_cache: list[Box] = []
        self._warned_rev: int | None = None
        # buffers
        self._pos_rows: list[dict] = []
        self._static_rows: dict[str, dict] = {}
        self._last_flush: float | None = None
        self._last_static_flush: float | None = None
        self._idle_beat: float | None = None
        self._connections = 0

    def __repr__(self) -> str:
        return f"AisStreamIngest(url={self.settings.url!r}, state={self._state!r})"

    # -- public ---------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._thread_main, name="seclayer-aisstream", daemon=False)
        self._thread.start()

    def join(self, timeout: float) -> bool:
        t = self._thread
        if t is None:
            return True
        t.join(timeout)
        return not t.is_alive()

    def status(self) -> AisStreamStatus:
        with self._lock:
            return AisStreamStatus(
                updated_at=self._clock.now(), state=self._state, last_ok_at=self._last_ok_at,  # type: ignore[arg-type]
                last_error=self._last_error, last_error_at=self._last_error_at, boxes=self._n_boxes,
                rows_new_total=self._rows_new_total, reconnects=max(0, self._connections - 1))

    # -- helpers --------------------------------------------------------------------------------------------
    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    def _set_error(self, text: str) -> None:
        with self._lock:
            self._last_error = self._scrub(text)
            self._last_error_at = self._clock.now()
        self._dirty = True

    def _set_state(self, state: str, boxes: int | None = None) -> None:
        with self._lock:
            if state != self._state or (boxes is not None and boxes != self._n_boxes):
                self._dirty = True
            self._state = state
            if boxes is not None:
                self._n_boxes = boxes

    def _frame_ok(self) -> None:
        with self._lock:
            self._last_ok_at = self._clock.now()
            if self._last_error is not None:
                self._last_error = None
                self._dirty = True

    def _persist(self, *, force: bool = False) -> None:
        mono = self._clock.monotonic()
        lp = self._last_persist
        due = lp is None or mono - lp >= self.settings.idle_heartbeat_s
        if not force and not due and not (self._dirty and mono - lp >= 1.0):  # type: ignore[operator]
            return
        try:
            write_status(self.data_dir, self.status())
        except Exception as exc:  # noqa: BLE001
            log.warning("aisstream status write failed: %s", type(exc).__name__)
            return
        self._last_persist = mono
        self._dirty = False

    def _boxes(self) -> list[Box]:
        rev = self._registry.revision
        if rev != self._rev:
            def warn(n: int, cap: int) -> None:
                if self._warned_rev != rev:
                    self._warned_rev = rev
                    log.warning("aisstream: %d boxes requested, keeping the first %d", n, cap)

            self._boxes_cache = subscription_boxes(self._registry.list_ports(), warn)
            self._rev = rev
        return self._boxes_cache

    # -- flushing -------------------------------------------------------------------------------------------
    async def _flush(self, *, force: bool = False) -> None:
        s, mono = self.settings, self._clock.monotonic()
        if self._last_flush is None:
            self._last_flush = mono
        if self._last_static_flush is None:
            self._last_static_flush = mono
        if self._pos_rows and (force or mono - self._last_flush >= s.flush_interval_s):
            rows = list(self._pos_rows)
            try:
                df = (pl.DataFrame({k: [r[k] for r in rows] for k in POSITION_SCHEMA},
                                   schema=POSITION_SCHEMA, strict=False)
                      .unique(subset=["mmsi", "t"], keep="last", maintain_order=True))
                await asyncio.to_thread(write_positions_atomic, df, self.data_dir, flush_at=self._clock.now())
            except Exception as exc:  # noqa: BLE001
                log.warning("aisstream flush failed: %s", type(exc).__name__)
                self._set_error(f"flush failed: {type(exc).__name__}")
                if len(self._pos_rows) > s.max_buffer_rows:
                    del self._pos_rows[: len(self._pos_rows) - s.max_buffer_rows]
            else:
                del self._pos_rows[: len(rows)]
                with self._lock:
                    self._rows_new_total += df.height
                    if self._last_error is not None and self._last_error.startswith("flush failed"):
                        self._last_error = None
                self._dirty = True
            self._last_flush = mono
        if self._static_rows and (force or mono - self._last_static_flush >= s.static_flush_interval_s):
            batch = dict(self._static_rows)
            try:
                df = pl.DataFrame({k: [r[k] for r in batch.values()] for k in STATIC_SCHEMA},
                                  schema=STATIC_SCHEMA, strict=False)
                await asyncio.to_thread(update_static, self.data_dir, df)
            except Exception as exc:  # noqa: BLE001
                log.warning("aisstream static flush failed: %s", type(exc).__name__)
                self._set_error(f"static flush failed: {type(exc).__name__}")
            else:
                for m, r in batch.items():
                    if self._static_rows.get(m) is r:
                        del self._static_rows[m]
                if self._last_error is not None and self._last_error.startswith("static flush failed"):
                    with self._lock:
                        self._last_error = None
            self._last_static_flush = mono

    async def _housekeeping(self) -> None:
        await self._flush()
        self._persist()

    def _handle(self, parsed: ParsedMessage) -> None:
        if isinstance(parsed, Position):
            self._pos_rows.append(parsed.row)
            cap = self.settings.max_buffer_rows
            if len(self._pos_rows) > cap:
                del self._pos_rows[: len(self._pos_rows) - cap]
        elif isinstance(parsed, Static):
            m = parsed.row["mmsi"]
            old = self._static_rows.get(m)
            if old is not None:  # null-fill halves of the same batch; newest wins
                if old["updated_at"] > parsed.row["updated_at"]:
                    parsed = Static({**parsed.row, **{k: v for k, v in old.items() if v is not None}})
                else:
                    parsed = Static({**old, **{k: v for k, v in parsed.row.items() if v is not None}})
            self._static_rows[m] = parsed.row

    # -- waiting --------------------------------------------------------------------------------------------
    async def _wait(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 0 and not self._stop.is_set():
            step = min(1.0, remaining)
            await self._clock.sleep(step)
            remaining -= step
            await self._housekeeping()

    # -- one connection -------------------------------------------------------------------------------------
    async def _open(self):
        # open_timeout 45 s: the AISStream handshake measured ~12 s on 28 Nov (websockets default 10 s timed out).
        kw = dict(ping_interval=self.settings.ping_interval_s, ping_timeout=self.settings.ping_timeout_s,
                  open_timeout=45, logger=_WS_LOGGER)
        connect = self._connect
        if connect is None:
            from websockets.asyncio.client import connect  # noqa: PLC0415
        cm = connect(self.settings.url, **kw)
        if inspect.isawaitable(cm) and not hasattr(cm, "__aenter__"):
            cm = await cm
        return cm

    async def _send_sub(self, ws, boxes: list[Box]) -> None:
        await ws.send(json.dumps(build_subscription(self._api_key, boxes)))

    async def _session(self, boxes: list[Box]) -> _Outcome:
        from websockets.exceptions import ConnectionClosed  # noqa: PLC0415

        s, clk = self.settings, self._clock
        seen = False
        confirmed = False
        opened = clk.monotonic()
        try:
            cm = await self._open()
            async with cm as ws:
                self._connections += 1
                await self._send_sub(ws, boxes)
                sent = [list(map(list, b)) for b in boxes]
                last_send = clk.monotonic()
                last_frame = last_send
                next_registry = last_send + s.registry_poll_s
                pending = False
                self._set_state("connecting", len(boxes))
                try:
                    while not self._stop.is_set():
                        mono = clk.monotonic()
                        if mono >= next_registry or pending:
                            if mono >= next_registry:
                                next_registry = mono + s.registry_poll_s
                            cur = self._boxes()
                            if not cur:
                                await self._close(ws)
                                return _Outcome("idle", seen)
                            if cur == sent:
                                pending = False
                            elif mono - last_send >= s.resubscribe_debounce_s:
                                await self._send_sub(ws, cur)
                                sent, last_send, pending = [list(map(list, b)) for b in cur], mono, False
                                self._set_state(self._state, len(cur))
                            else:
                                pending = True
                        await self._housekeeping()
                        if seen and mono - last_frame > s.stale_after_s:
                            raise _Stale
                        timeout = 1.0
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout)
                        except (asyncio.TimeoutError, TimeoutError):
                            continue
                        last_frame = clk.monotonic()
                        parsed = parse_message(raw, clk.now())
                        if isinstance(parsed, ErrorFrame):
                            self._set_error(parsed.text)
                            await self._close(ws)
                            return _Outcome("rejected" if not seen else "closed", seen)
                        if isinstance(parsed, Confirmation):
                            confirmed = True
                            if not seen:
                                self._set_state("connected")
                            seen = True
                            self._frame_ok()
                        elif isinstance(parsed, (Position, Static)):
                            if not seen:
                                self._set_state("connected")
                                seen = True
                            self._frame_ok()
                            self._handle(parsed)
                    await self._close(ws)
                    return _Outcome("stop", seen)
                except ConnectionClosed:
                    if not seen and clk.monotonic() - opened <= REJECT_WINDOW_S:
                        self._set_error(REJECTED_TEXT)
                        return _Outcome("rejected", seen)
                    self._set_error("connection closed")
                    return _Outcome("closed", seen)
                except _Stale:
                    self._set_error("stream stale")
                    await self._close(ws)
                    return _Outcome("stale", seen)
        except ConnectionClosed:
            self._set_error("connection closed")
            return _Outcome("closed", seen or confirmed)
        except Exception as exc:  # noqa: BLE001
            self._set_error(f"{type(exc).__name__}: {self._scrub(str(exc))}"[:200])
            return _Outcome("error", seen)

    async def _close(self, ws) -> None:
        try:
            await asyncio.wait_for(ws.close(), 2.0)
        except Exception:  # noqa: BLE001
            pass

    # -- main loop ------------------------------------------------------------------------------------------
    async def _main(self) -> None:
        s, clk = self.settings, self._clock
        n = rej = 0
        try:
            while not self._stop.is_set():
                boxes = self._boxes()
                if not boxes:
                    self._set_state("idle", 0)
                    mono = clk.monotonic()
                    if self._idle_beat is None or mono - self._idle_beat >= s.idle_heartbeat_s:
                        self._idle_beat = mono
                        with self._lock:
                            self._last_ok_at = clk.now()
                            self._last_error = None
                        self._persist(force=True)
                    await self._wait(min(1.0, s.registry_poll_s))
                    continue
                self._set_state("connecting", len(boxes))
                out = await self._session(boxes)
                if self._stop.is_set():
                    break
                if out.kind == "idle":
                    continue
                if out.seen:
                    n = rej = 0
                n += 1
                wait = min(s.backoff_max_s, s.backoff_initial_s * 2 ** (n - 1))
                if out.kind == "rejected":
                    rej += 1
                    wait = max(wait, min(s.rejected_backoff_s * 2 ** (rej - 1), max(s.backoff_max_s, s.rejected_backoff_s)))
                wait *= 1.0 + self._jitter()
                self._set_state("backoff")
                self._persist(force=True)
                await self._wait(wait)
        finally:
            try:
                await asyncio.wait_for(self._flush(force=True), 5.0)
            except Exception as exc:  # noqa: BLE001
                log.warning("aisstream final flush abandoned: %s", type(exc).__name__)
            self._persist(force=True)

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception:  # noqa: BLE001
            log.exception("aisstream thread crashed")
            self._set_error("thread crashed")
            self._persist(force=True)


# websockets logs frames at DEBUG (which would include the subscription with the key): pin this logger to INFO.
_WS_LOGGER = logging.getLogger("seclayer.ingest.ais.aisstream.ws")
_WS_LOGGER.setLevel(logging.INFO)
