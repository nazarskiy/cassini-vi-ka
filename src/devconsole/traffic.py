"""In-memory traffic recorder: ring buffer of TrafficEntry dicts, SSE fan-out, frame parser."""

import asyncio
import base64
import codecs
import collections
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

REQ_CAP = 64 * 1024
HOOK_CAP = 256 * 1024
RESP_CAP = 64 * 1024
JSONRPC_PARSE_CAP = 1024 * 1024
MAX_FRAMES = 500
QUEUE_SIZE = 1000

REDACT_HEADERS = {"x-api-key", "authorization", "proxy-authorization", "cookie", "set-cookie"}
BODY_KEYS = ("request_body", "response_body", "request_body_b64", "frames")
_LINE_END = re.compile(r"\r\n|\r|\n")
_TEXT_TYPES = ("application/json", "application/geo+json", "application/xml", "application/x-ndjson")


def redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        k.lower(): ("***" if k.lower() in REDACT_HEADERS else v) for k, v in headers.items()
    }


def redact_json_body(text: str) -> str:
    """Replace values of keys named `secret` or `token` by "***"; unchanged text when none found."""
    try:
        value = json.loads(text)
    except ValueError:
        return text
    changed = False

    def walk(node: Any) -> Any:
        nonlocal changed
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k in ("secret", "token"):
                    changed = True
                    out[k] = "***"
                else:
                    out[k] = walk(v)
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    result = walk(value)
    if not changed:
        return text
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False)


def cut_utf8(data: bytes, cap: int) -> tuple[str, bool]:
    """Decode at most `cap` bytes on a UTF-8 boundary; (text, truncated)."""
    if len(data) <= cap:
        return data.decode("utf-8", errors="replace"), False
    cut = data[:cap]
    for _ in range(4):
        try:
            return cut.decode("utf-8"), True
        except UnicodeDecodeError:
            cut = cut[:-1]
    return data[:cap].decode("utf-8", errors="ignore"), True


def is_text_type(content_type: str) -> bool:
    ct = content_type.split(";")[0].strip().lower()
    return ct.startswith("text/") or ct in _TEXT_TYPES or ct.endswith("+json") or ct.endswith("+xml")


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SseFrameParser:
    """Incremental SSE parser (\\n, \\r\\n, \\r); frames end at a blank line."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buf = ""
        self._reset()

    def _reset(self) -> None:
        self._raw = ""
        self._data: list[str] = []
        self._event: str | None = None
        self._id: str | None = None
        self._comment_lines = 0
        self._lines = 0

    def push(self, chunk: bytes) -> list[dict]:
        self._buf += self._decoder.decode(chunk)
        return self._drain()

    def flush(self) -> list[dict]:
        self._buf += self._decoder.decode(b"", final=True)
        frames = self._drain(final=True)
        if self._lines and (self._data or self._comment_lines):
            frames.append(self._emit())
        return frames

    def _drain(self, final: bool = False) -> list[dict]:
        frames: list[dict] = []
        while True:
            m = _LINE_END.search(self._buf)
            if m is None:
                break
            if m.group() == "\r" and m.end() == len(self._buf) and not final:
                break  # may be the first half of \r\n
            line = self._buf[: m.start()]
            self._raw += self._buf[: m.end()]
            self._buf = self._buf[m.end() :]
            if line == "":
                if self._lines:
                    frames.append(self._emit())
                else:
                    self._raw = ""
                continue
            self._lines += 1
            if line.startswith(":"):
                self._comment_lines += 1
                continue
            name, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if name == "data":
                self._data.append(value)
            elif name == "event":
                self._event = value
            elif name == "id":
                self._id = value
        return frames

    def _emit(self) -> dict:
        comment = self._lines == self._comment_lines
        frame = {
            "event": None if comment else self._event,
            "id": None if comment else self._id,
            "data": "" if comment else "\n".join(self._data),
            "raw": self._raw,
            "comment": comment,
        }
        self._reset()
        return frame


class TrafficEntryHandle:
    def __init__(self, recorder: "TrafficRecorder", entry: dict, t0: float, body_cap: int) -> None:
        self._rec = recorder
        self._entry = entry
        self._t0 = t0
        self._body_cap = RESP_CAP
        self._req_cap = body_cap
        self._buf = bytearray()
        self._json_buf = bytearray()
        self._keep_json = False
        self._parser: SseFrameParser | None = None
        self._finished = False

    @property
    def entry(self) -> dict:
        return self._entry

    def set_response(self, status: int, headers: Mapping[str, str]) -> None:
        e = self._entry
        lower = {k.lower(): v for k, v in headers.items() if k.lower() != "set-cookie"}
        e["status"] = status
        e["response_headers"] = redact_headers(lower)
        ct = lower.get("content-type", "")
        e["response_content_type"] = ct or None
        base = ct.split(";")[0].strip().lower()
        if base == "text/event-stream":
            e["sse"] = True
            self._parser = SseFrameParser()
        elif ct and not is_text_type(ct):
            e["binary"] = True
        elif not ct:
            e["binary"] = False
        if e["channel"] in ("a2a", "mcp") and "json" in base:
            self._keep_json = True

    def add_chunk(self, data: bytes) -> None:
        e = self._entry
        e["response_body_size"] += len(data)
        if self._parser is not None:
            for fr in self._parser.push(data):
                self._add_frame(fr)
            return
        if e["binary"]:
            return
        if self._keep_json and len(self._json_buf) < JSONRPC_PARSE_CAP:
            self._json_buf += data[: JSONRPC_PARSE_CAP - len(self._json_buf)]
        if len(self._buf) < self._body_cap:
            self._buf += data[: self._body_cap - len(self._buf)]
            self._refresh_body()
        if e["response_body_size"] > self._body_cap:
            e["response_body_truncated"] = True

    def _refresh_body(self) -> None:
        text, _ = cut_utf8(bytes(self._buf), self._body_cap)
        self._entry["response_body"] = text

    def _add_frame(self, fr: dict) -> None:
        e = self._entry
        if len(e["frames"]) >= MAX_FRAMES:
            e["frames_dropped"] += 1
            return
        frame = {
            "i": len(e["frames"]) + e["frames_dropped"],
            "t_offset_ms": int((time.monotonic() - self._t0) * 1000),
            **fr,
        }
        e["frames"].append(frame)
        e["frames_count"] = len(e["frames"])
        self._rec._publish("frame", {"id": e["id"], "frame": frame})

    def finish(self, *, error: str | None = None, note: str | None = None) -> None:
        if self._finished:
            return
        self._finished = True
        e = self._entry
        if self._parser is not None:
            for fr in self._parser.flush():
                self._add_frame(fr)
        elif self._buf and not e["binary"]:
            self._refresh_body()
        e["duration_ms"] = int((time.monotonic() - self._t0) * 1000)
        e["state"] = "error" if error else "done"
        if error:
            e["error"] = error
        if note:
            e["note"] = note
        if self._keep_json and self._json_buf and not e["sse"]:
            try:
                doc = json.loads(bytes(self._json_buf))
            except ValueError:
                doc = None
            if isinstance(doc, list) and doc:
                doc = doc[0]
            if isinstance(doc, dict):
                result = doc.get("result")
                e["jsonrpc_response"] = {
                    "error": doc.get("error") if isinstance(doc.get("error"), dict) else None,
                    "result_keys": sorted(result) if isinstance(result, dict) else [],
                }
        self._rec._publish("entry", self._rec._summary(e))


class TrafficRecorder:
    def __init__(self, capacity: int = 500) -> None:
        self._entries: collections.deque[dict] = collections.deque(maxlen=capacity)
        self._by_id: dict[str, dict] = {}
        self._seq = 0
        self._subscribers: list[asyncio.Queue] = []

    # ---- recording -----------------------------------------------------
    def start(
        self,
        *,
        direction: str,
        upstream: str,
        channel: str,
        method: str,
        path: str,
        query: str = "",
        tag: str | None = None,
        request_headers: Mapping[str, str] | None = None,
        key_injected: bool = False,
        request_body: bytes | None = None,
        request_body_size: int | None = None,
        redact_body: bool = False,
        body_cap: int = REQ_CAP,
        status: int | None = None,
    ) -> TrafficEntryHandle:
        self._seq += 1
        seq = self._seq
        body_text: str | None = None
        body_b64: str | None = None
        truncated = False
        size = request_body_size if request_body_size is not None else (
            len(request_body) if request_body is not None else 0
        )
        jsonrpc = None
        if request_body:
            inbound = direction == "inbound"
            try:
                full_text: str | None = request_body.decode("utf-8")
            except UnicodeDecodeError:
                full_text = None
                if inbound:
                    body_b64 = base64.b64encode(request_body[:body_cap]).decode("ascii")
                    truncated = len(request_body) > body_cap
                else:
                    full_text = request_body.decode("utf-8", errors="replace")
            if full_text is not None:
                if channel in ("a2a", "mcp"):
                    jsonrpc = _parse_jsonrpc(full_text)
                if redact_body and channel in ("rest", "a2a"):
                    full_text = redact_json_body(full_text)
                body_text, truncated = cut_utf8(full_text.encode("utf-8"), body_cap)
            if request_body_size is not None and request_body_size > len(request_body):
                truncated = True
        entry = {
            "id": f"tr_{seq:08d}",
            "seq": seq,
            "ts": _now_iso(),
            "direction": direction,
            "upstream": upstream,
            "channel": channel,
            "tag": tag,
            "method": method,
            "path": path,
            "query": query,
            "status": status,
            "duration_ms": None,
            "state": "open",
            "error": None,
            "note": None,
            "request_headers": dict(request_headers or {}),
            "key_injected": key_injected,
            "request_body": body_text,
            "request_body_truncated": truncated,
            "request_body_size": size,
            "request_body_b64": body_b64,
            "response_headers": {},
            "response_content_type": None,
            "response_body": None,
            "response_body_truncated": False,
            "response_body_size": 0,
            "binary": False,
            "sse": False,
            "frames": [],
            "frames_count": 0,
            "frames_dropped": 0,
            "jsonrpc": jsonrpc,
            "jsonrpc_response": None,
        }
        if len(self._entries) == self._entries.maxlen:
            old = self._entries[0]
            self._by_id.pop(old["id"], None)
        self._entries.append(entry)
        self._by_id[entry["id"]] = entry
        handle = TrafficEntryHandle(self, entry, time.monotonic(), body_cap)
        self._publish("entry", self._summary(entry))
        return handle

    # ---- queries -------------------------------------------------------
    @staticmethod
    def _summary(entry: dict) -> dict:
        return {k: v for k, v in entry.items() if k not in BODY_KEYS}

    @staticmethod
    def _full(entry: dict) -> dict:
        out = dict(entry)
        out["frames"] = list(entry["frames"])
        return out

    def get(self, entry_id: str) -> dict | None:
        e = self._by_id.get(entry_id)
        return self._full(e) if e else None

    def list(
        self,
        *,
        channel: str | None = None,
        upstream: str | None = None,
        tag: str | None = None,
        q: str | None = None,
        limit: int = 100,
        include_body: bool = False,
    ) -> list[dict]:
        needle = q.lower() if q else None
        out: list[dict] = []
        for e in reversed(self._entries):
            if channel and e["channel"] != channel:
                continue
            if upstream and e["upstream"] != upstream:
                continue
            if tag and e["tag"] != tag:
                continue
            if needle and not self._matches(e, needle):
                continue
            out.append(self._full(e) if include_body else self._summary(e))
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def _matches(e: dict, needle: str) -> bool:
        hay = [e["path"], e["query"], e["method"], (e["jsonrpc"] or {}).get("method"),
               e["request_body"], e["response_body"]]
        return any(isinstance(h, str) and needle in h.lower() for h in hay)

    def clear(self) -> int:
        n = len(self._entries)
        self._entries.clear()
        self._by_id.clear()
        self._publish("cleared", {})
        return n

    # ---- fan-out -------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def _publish(self, name: str, data: dict) -> None:
        for q in self._subscribers:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait((name, data))


def _parse_jsonrpc(text: str) -> dict | None:
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    if isinstance(doc, list) and doc:
        doc = doc[0]
    if isinstance(doc, dict) and isinstance(doc.get("method"), str):
        return {"method": doc["method"], "id": doc.get("id")}
    return None
