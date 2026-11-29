"""Fake transport and fixture loaders for the T35b fetch tests (recorded real responses, no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from seclayer.hazards.http import HttpClient

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "hazards"
NOW = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)
EFFIS_HOST = "maps.effis.emergency.copernicus.eu"
GDACS_LIST = "geteventlist"
GDACS_GEOM = "getgeometry"
CEMS_LIST = "public-activations-info"
CEMS_DETAIL = "public-activations/"


def load_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def load_json(name: str) -> Any:
    return json.loads(load_bytes(name))


def jbytes(obj: Any) -> bytes:
    return json.dumps(obj).encode()


class FakeTransport:
    """Routes by URL substring (first match wins). A route value is bytes, (status, bytes), or a callable
    `(url, params) -> bytes | (status, bytes)`. Every call is recorded in `calls`."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, Any]] = []
        self.calls: list[tuple[str, dict]] = []

    def add(self, match: str, response: Any) -> FakeTransport:
        self.routes.append((match, response))
        return self

    def __call__(self, url: str, params: dict, timeout_s: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(params)))
        for match, resp in self.routes:
            if match in url:
                if callable(resp):
                    resp = resp(url, params)
                return resp if isinstance(resp, tuple) else (200, resp)
        return 404, b"not routed"

    def calls_to(self, match: str) -> list[tuple[str, dict]]:
        return [c for c in self.calls if match in c[0]]


def make_http(transport: Callable) -> HttpClient:
    return HttpClient(transport=transport, sleep=lambda s: None)


def standard_transport() -> FakeTransport:
    """EFFIS month fixture, GDACS list (one short page) + geometries, CEMS list + EMSR935 detail."""
    t = FakeTransport()
    t.add(EFFIS_HOST, load_bytes("effis_month.json"))
    t.add(GDACS_LIST, load_bytes("gdacs_list_p1.json"))
    t.add(f"{GDACS_GEOM}?eventtype=FL", load_bytes("gdacs_geom_fl.json"))
    t.add(f"{GDACS_GEOM}?eventtype=WF", load_bytes("gdacs_geom_wf.json"))
    t.add(CEMS_LIST, load_bytes("cems_list.json"))
    t.add(CEMS_DETAIL, lambda url, params: load_bytes("cems_detail_EMSR935.json")
          if params.get("code") == "EMSR935" else (404, b"{}"))
    return t
