"""Scripted A2A customer agent for the security event layer (T16c).

A separate "customer" process that talks to the layer ONLY through A2A (public Agent Card + POST /a2a)
using the a2a-sdk client. It does not import `seclayer`. Steps: card, query by data part, query by
text, guardrail, then a watch on the synthetic demo aircraft (icao24 00ffee, registration XX-SYN01;
source: SYNTHETIC_ICAO24 in src/seclayer/detectors/watchlist_flight.py) over push (own local
receiver) or SSE streaming. Ctrl-C cancels the watch.

Usage (use 127.0.0.1, not localhost aliases):
    SECLAYER_API_KEY=demo-key python scripts/demo_a2a_customer.py --layer http://127.0.0.1:8210
    python scripts/demo_a2a_customer.py --layer http://127.0.0.1:8210 --api-key demo-key --mode stream
A customer machine without this repo needs: pip install 'a2a-sdk[http-server]==1.3.1'
Exit codes: 0 clean run (even with zero events), 2 usage error, 1 card/connect/auth failure.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import re
import secrets
import sys
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PUSH_PATH = "/a2a-push"
TOKEN_HEADER = "X-A2A-Notification-Token"
DEDUPE_CAPACITY = 4096
SYNTHETIC_ICAO24 = "00ffee"  # synthetic demo aircraft XX-SYN01 (see module docstring)
_HEX6 = re.compile(r"^[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------- pure helpers

def _hex6(value: str) -> str:
    if not _HEX6.match(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not 6 hex digits")
    return value.lower()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Scripted A2A customer agent for the security event layer.")
    p.add_argument("--layer", default=os.environ.get("SECLAYER_URL", "http://127.0.0.1:8000"),
                   help="layer base URL (env SECLAYER_URL; default http://127.0.0.1:8000)")
    p.add_argument("--api-key", default=None, help="layer API key (env SECLAYER_API_KEY)")
    p.add_argument("--mode", choices=("push", "stream"), default="push", help="watch delivery (default push)")
    p.add_argument("--icao24", type=_hex6, default=SYNTHETIC_ICAO24,
                   help="aircraft to watch, 6 hex digits (default 00ffee, the synthetic XX-SYN01)")
    p.add_argument("--receiver-port", type=int, default=8320, help="local push receiver port (default 8320)")
    p.add_argument("--duration-s", type=float, default=300.0, help="stop watching after this long (default 300)")
    p.add_argument("--max-events", type=int, default=0, help="stop after N distinct events (0 = no limit)")
    p.add_argument("--no-queries", action="store_true", help="skip the query and guardrail steps")
    args = p.parse_args(argv)
    args.api_key = args.api_key or os.environ.get("SECLAYER_API_KEY")
    if not args.api_key:
        p.error("no API key: pass --api-key or set SECLAYER_API_KEY")
    if args.max_events < 0 or args.duration_s <= 0 or not 0 <= args.receiver_port <= 65535:
        p.error("--max-events must be >= 0, --duration-s > 0, --receiver-port 0..65535")
    args.layer = args.layer.rstrip("/")
    return args


def extract_event(body: Mapping) -> dict | None:
    """Event dict from one StreamResponse JSON (push body or MessageToDict of a stream response), else None."""
    try:
        parts = body["artifactUpdate"]["artifact"]["parts"]
    except (KeyError, TypeError):
        return None
    for part in parts if isinstance(parts, list) else []:
        data = part.get("data") if isinstance(part, dict) else None
        if isinstance(data, dict) and isinstance(data.get("event"), dict):
            return data["event"]
    return None


def event_id(event: Mapping) -> str:
    return str(event.get("id", ""))


class Deduper:
    """Bounded set of seen event ids (oldest forgotten first). Thread-safe."""

    def __init__(self, capacity: int = DEDUPE_CAPACITY) -> None:
        self._cap = capacity
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def seen(self, eid: str) -> bool:
        with self._lock:
            if eid in self._seen:
                return True
            self._seen[eid] = None
            if len(self._seen) > self._cap:
                self._seen.popitem(last=False)
            return False


def token_ok(headers: Mapping[str, str], expected: str) -> bool:
    got = next((v for k, v in headers.items() if k.lower() == TOKEN_HEADER.lower()), None)
    if got is None:
        return False
    return hmac.compare_digest(got.encode("utf-8"), expected.encode("utf-8"))


def _num(value, fmt: str = "{:.2f}") -> str:
    return fmt.format(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else "-"


def format_event(event: Mapping, via: str, now: datetime | None = None) -> str:
    subject = event.get("subject") or {}
    stamp = (now or datetime.now()).strftime("%H:%M:%S")
    parts = [f"[{stamp}] EVENT {event_id(event) or '?'} {event.get('type', '?')}"]
    if subject.get("icao24"):
        parts.append(f" icao24={subject['icao24']}")
    parts.append(f" score={_num(event.get('score'))} conf={_num(event.get('confidence'))} via={via}")
    return "".join(parts) + f"\n    {event.get('summary', '')}"


# ---------------------------------------------------------------- push receiver

def make_receiver(token: str, on_event: Callable[[dict], None], *, host: str = "127.0.0.1",
                  port: int = 8320) -> ThreadingHTTPServer:
    """POST /a2a-push only. 401 bad token, 400 bad JSON, 404 other paths, else 204. Dedupe is the callback's job."""

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path != PUSH_PATH:
                self._reply(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if not token_ok(dict(self.headers.items()), token):
                self._reply(401)
                return
            try:
                body = json.loads(raw)
            except ValueError:
                self._reply(400)
                return
            event = extract_event(body) if isinstance(body, dict) else None
            if event is not None:
                try:
                    on_event(event)
                except Exception as exc:  # never fail the layer's push because of a printing problem
                    print(f"receiver callback error: {exc}", file=sys.stderr)
            self._reply(204)

        def log_message(self, *a) -> None:  # silence default access log
            pass

    return ThreadingHTTPServer((host, port), Handler)


# ---------------------------------------------------------------- rendering of A2A replies

def render_card(card) -> list[str]:
    """Lines describing the Agent Card (takes the protobuf AgentCard)."""
    url = card.supported_interfaces[0].url if card.supported_interfaces else "?"
    auth = ", ".join(
        f"{name}(header {s.api_key_security_scheme.name})" if s.HasField("api_key_security_scheme") else name
        for name, s in card.security_schemes.items()) or "none"
    lines = [f"{card.name} {card.version} @ {url}  streaming={card.capabilities.streaming} "
             f"push={card.capabilities.push_notifications}  auth={auth}"]
    for skill in card.skills:
        example = skill.examples[0] if skill.examples else ""
        lines.append(f"  skill {skill.id} - {example}")
    return lines


def first_text(task) -> str:
    for art in task.artifacts:
        for part in art.parts:
            if part.WhichOneof("content") == "text":
                return part.text
    return ""


def data_of(task) -> dict:
    from google.protobuf.json_format import MessageToDict
    for art in task.artifacts:
        for part in art.parts:
            if part.WhichOneof("content") == "data":
                return MessageToDict(part.data)
    return {}


def status_text(task) -> str:
    msg = task.status.message
    return next((p.text for p in msg.parts if p.WhichOneof("content") == "text"), "")


def state_name(task) -> str:
    from a2a.types.a2a_pb2 import TaskState
    return TaskState.Name(task.status.state)


def describe_query_reply(task) -> str:
    """One line: count (floats on the wire -> int) and first text line, or the state if not completed."""
    state = state_name(task)
    if state != "TASK_STATE_COMPLETED":
        return f"{state}: {status_text(task).splitlines()[0] if status_text(task) else ''}"
    text = first_text(task).splitlines()
    head = text[0] if text else ""
    count = data_of(task).get("count")
    return f"count={int(count)} | {head}" if isinstance(count, (int, float)) else head


def watch_not_enabled(task) -> bool:
    return state_name(task) == "TASK_STATE_INPUT_REQUIRED" and "not enabled" in status_text(task)


# ---------------------------------------------------------------- run

class _Fail(Exception):
    pass


def _user_message(*, text: str | None = None, data: dict | None = None):
    from a2a.helpers.proto_helpers import new_data_part, new_text_part
    from a2a.types.a2a_pb2 import Message, Role
    part = new_text_part(text) if text is not None else new_data_part(data)
    return Message(message_id=str(uuid.uuid4()), role=Role.ROLE_USER, parts=[part])


async def _send_once(client, message, configuration=None):
    """Non-streaming send; return the first Task in the reply (or None for a lone Message)."""
    from a2a.types.a2a_pb2 import SendMessageRequest
    req = SendMessageRequest(message=message)
    if configuration is not None:
        req.configuration.CopyFrom(configuration)
    async for sr in client.send_message(req):
        if sr.WhichOneof("payload") == "task":
            return sr.task
    return None


def _banner(n: int, title: str) -> None:
    print(f"== {n}. {title}", flush=True)


def _explain_failure(exc: Exception) -> str:
    text = str(exc)
    if "401" in text or "Unauthorized" in text or "invalid_api_key" in text:
        return "auth failed (check --api-key)"
    return f"{type(exc).__name__}: {text}"[:300]


async def _query_steps(one_shot) -> None:
    _banner(2, "query_events (data part)")
    task = await _send_once(one_shot, _user_message(data={
        "skill": "query_events", "filter": {"type": ["watchlist_flight"]}, "limit": 3}))
    print(f"   -> {describe_query_reply(task) if task else 'no task in reply'}")
    _banner(3, 'query_events (text: "events at EKCH last 24h")')
    task = await _send_once(one_shot, _user_message(text="events at EKCH last 24h"))
    print(f"   -> {describe_query_reply(task) if task else 'no task in reply'}")
    _banner(4, 'guardrail ("registration XX-SYN01")')
    task = await _send_once(one_shot, _user_message(text="registration XX-SYN01"))
    if task is None:
        print("   -> no task in reply")
    else:
        lines = status_text(task).splitlines()[:2]
        print(f"   -> {state_name(task)}: {' / '.join(lines)}")


async def run(args) -> int:
    import httpx
    from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
    from a2a.types.a2a_pb2 import (CancelTaskRequest, SendMessageConfiguration,
                                   SendMessageRequest, TaskPushNotificationConfig)
    from google.protobuf.json_format import MessageToDict

    http = httpx.AsyncClient(headers={"X-API-Key": args.api_key}, timeout=30)
    one_shot = watcher = server = None
    task_id: str | None = None
    distinct = duplicates = 0
    dedupe = Deduper()
    rc = 0
    try:
        _banner(1, "Agent Card")
        try:
            card = await A2ACardResolver(http, args.layer).get_agent_card()
        except Exception as exc:
            print(f"error: cannot fetch the Agent Card from {args.layer}: {_explain_failure(exc)}")
            return 1
        for line in render_card(card):
            print(line)
        skill_ids = {s.id for s in card.skills}
        watch_ready = "watch" in skill_ids and card.capabilities.push_notifications
        one_shot = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        watcher = ClientFactory(ClientConfig(httpx_client=http, streaming=(args.mode == "stream"))).create(card)

        if not args.no_queries:
            try:
                await _query_steps(one_shot)
            except Exception as exc:
                print(f"error: {_explain_failure(exc)}")
                return 1

        _banner(5, f"watch icao24 {args.icao24} ({args.mode})")
        if not watch_ready:
            print("watch is not enabled on this server (card lists no 'watch' skill or push is off); "
                  "queries above worked, nothing to watch.")
            return 1

        def on_event(event: dict, via: str = "push") -> None:
            nonlocal distinct, duplicates
            if dedupe.seen(event_id(event)):
                duplicates += 1
                print(f"[{datetime.now():%H:%M:%S}] (duplicate {event_id(event)} ignored)", flush=True)
            else:
                distinct += 1
                print(format_event(event, via), flush=True)

        message = _user_message(text=f"watch icao24 {args.icao24}")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + args.duration_s

        def done() -> bool:
            return bool(args.max_events) and distinct >= args.max_events

        if args.mode == "push":
            token = secrets.token_urlsafe(16)
            try:
                server = make_receiver(token, lambda e: on_event(e, "push"), port=args.receiver_port)
            except OSError as exc:
                print(f"error: cannot start the push receiver on port {args.receiver_port}: {exc}")
                return 1
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{port}{PUSH_PATH}"
            cfg = SendMessageConfiguration(
                return_immediately=True,
                task_push_notification_config=TaskPushNotificationConfig(url=url, token=token))
            task = await _send_once(watcher, message, cfg)
            if task is None:
                print("error: no task in the watch reply")
                return 1
            if watch_not_enabled(task):
                print("watch is not enabled on this server (skill replied input-required: "
                      f"{status_text(task)})")
                return 1
            task_id = task.id
            if state_name(task) in ("TASK_STATE_REJECTED", "TASK_STATE_FAILED"):
                print(f"watch refused: {state_name(task)}: {status_text(task)}")
                return 1
            print(f"watch task {task_id} open (push -> {url}); waiting for events (Ctrl-C to stop) ...", flush=True)
            while loop.time() < deadline and not done():
                await asyncio.sleep(0.2)
        else:
            async def consume() -> None:
                nonlocal task_id
                async for sr in watcher.send_message(SendMessageRequest(message=message)):
                    kind = sr.WhichOneof("payload")
                    if kind == "task":
                        task_id = task_id or sr.task.id
                        if watch_not_enabled(sr.task):
                            raise _Fail("watch is not enabled on this server "
                                        f"(skill replied input-required: {status_text(sr.task)})")
                        if state_name(sr.task) in ("TASK_STATE_REJECTED", "TASK_STATE_FAILED"):
                            raise _Fail(f"watch refused: {state_name(sr.task)}: {status_text(sr.task)}")
                    elif kind == "status_update":
                        task_id = task_id or sr.status_update.task_id
                    elif kind == "artifact_update":
                        ev = extract_event(MessageToDict(sr))
                        if ev is not None:
                            on_event(ev, "stream")
                            if done():
                                return

            print("opening stream watch; waiting for events (Ctrl-C to stop) ...", flush=True)
            try:
                await asyncio.wait_for(consume(), timeout=args.duration_s)
            except TimeoutError:
                pass
            except _Fail as exc:
                print(str(exc))
                return 1
        return rc
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\ninterrupted")
        return 0
    except Exception as exc:
        print(f"error: {_explain_failure(exc)}")
        return 1
    finally:
        if task_id and one_shot is not None:
            _banner(6, "cancel")
            try:
                final = await asyncio.shield(one_shot.cancel_task(CancelTaskRequest(id=task_id)))
                print(f"   -> {state_name(final)}")
            except BaseException as exc:  # noqa: BLE001 - shutdown path: report, never raise
                print(f"   cancel failed: {_explain_failure(exc) if isinstance(exc, Exception) else type(exc).__name__}")
        if server is not None:
            server.shutdown()
            server.server_close()
        for c in (one_shot, watcher):
            if c is not None:
                try:
                    await c.close()
                except Exception:
                    pass
        await http.aclose()
        print(f"done: {distinct} distinct event(s), {duplicates} duplicate delivery(ies)")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
