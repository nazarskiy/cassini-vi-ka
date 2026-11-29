"""MCP find_facilities / get_event_context / explain_event responders section (T29)."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from facilities_fixture import (
    FIRE_EKCH, HOSP_CZ, HOSP_EM_A, HOSP_EM_B, HOSP_NEAR_NONEM, POLICE_EKCH, build_store, empty_store,
)
from seclayer.api.mcp_server import mount_mcp
from seclayer.testing import make_event, make_vessel_event

COMPACT_KEYS = {"id", "kind", "name", "subtype", "specialities", "emergency", "distance_km", "city", "phone", "description"}
KEY = "test-key-0123456789"


def _factory(app):
    def create(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                 headers=headers, timeout=timeout, auth=auth, follow_redirects=False)
    return create


def mcp_run(app, fn):
    if not getattr(app.state, "_mcp_mounted", False):
        mount_mcp(app)
        app.state._mcp_mounted = True

    async def go():
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": KEY},
                                             httpx_client_factory=_factory(app)) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return await fn(session)
    return asyncio.run(go())


@pytest.fixture
def fapp(build_app, tmp_path):
    return build_app(facility_store=build_store(tmp_path))


def rows(result):
    assert not result.isError, result.content
    return [json.loads(b.text) for b in result.content]


def calls(app, *specs):
    async def fn(s):
        return [await s.call_tool(n, a) for n, a in specs]
    return mcp_run(app, fn)


def call(app, name, args):
    return calls(app, (name, args))[0]


def test_mcp_lists_new_tools(fapp):
    async def fn(s):
        return {t.name for t in (await s.list_tools()).tools}
    assert mcp_run(fapp, fn) == {"query_events", "get_event", "explain_event", "compare_to_baseline", "get_evidence",
                                 "get_status", "find_facilities", "get_event_context", "find_hazards", "get_weather"}


def _sorted_compact(rs):
    assert rs and all(set(r) == COMPACT_KEYS and r["distance_km"] is not None for r in rs)
    d = [r["distance_km"] for r in rs]
    assert d == sorted(d)


def test_find_facilities_by_airfield(fapp):
    r1, r2 = calls(fapp, ("find_facilities", {"airfield": "EKCH", "kind": "hospital"}),
                   ("find_facilities", {"airfield": "LKPR", "radius_km": 10}))
    rs = rows(r1)
    _sorted_compact(rs)
    assert [r["id"] for r in rs] == [HOSP_NEAR_NONEM, HOSP_EM_A, HOSP_EM_B]
    assert [r["id"] for r in rows(r2)] == [HOSP_CZ]


def test_find_facilities_by_port(fapp):
    # catalog-only port (not monitored) is accepted: no data around it
    from seclayer.sites import load_port_catalog
    reg = fapp.state.site_registry
    other = next(p for p in load_port_catalog() if reg.get_port(p) is None)
    r1, r2, r3 = calls(fapp, ("find_facilities", {"port": "FIHEL", "radius_km": 10}),
                       ("find_facilities", {"port": "fihel", "kind": "police,fire_station", "radius_km": 10}),
                       ("find_facilities", {"port": other, "radius_km": 1}))
    rs, rs2 = rows(r1), rows(r2)
    _sorted_compact(rs)
    assert {r["kind"] for r in rs} == {"police", "fire_station"}
    assert {r["id"] for r in rs2} == {r["id"] for r in rs}
    assert not r3.isError


def test_find_facilities_by_near_string_and_list(fapp):
    ra, rb = calls(fapp, ("find_facilities", {"near": "12.656, 55.618", "kind": ["police", "fire_station"]}),
                   ("find_facilities", {"near": [12.656, 55.618], "kind": "police,fire_station"}))
    a, b = rows(ra), rows(rb)
    _sorted_compact(a)
    assert a == b and {r["id"] for r in a} == {POLICE_EKCH, FIRE_EKCH}


def test_find_facilities_by_event_id(fapp):
    ev = make_event()
    fapp.state.event_store.append([ev])
    rs = rows(call(fapp, "find_facilities", {"event_id": ev.id, "kind": "hospital"}))
    _sorted_compact(rs)
    assert rs[0]["id"] == HOSP_NEAR_NONEM


def test_find_facilities_filters(fapp):
    r1, r2, r3 = calls(fapp, ("find_facilities", {"airfield": "EKCH", "speciality": "trauma"}),
                       ("find_facilities", {"airfield": "EKCH", "emergency": True}),
                       ("find_facilities", {"airfield": "EKCH", "limit": 2}))
    assert [r["id"] for r in rows(r1)] == [HOSP_EM_A]
    assert {r["id"] for r in rows(r2)} == {HOSP_EM_A, HOSP_EM_B}
    assert len(rows(r3)) == 2


@pytest.mark.parametrize("args,code", [
    ({}, "invalid_location"),
    ({"airfield": "EKCH", "port": "FIHEL"}, "invalid_location"),
    ({"airfield": "EKCH", "limit": 51}, "invalid_limit"),
    ({"airfield": "EKCH", "limit": 0}, "invalid_limit"),
    ({"airfield": "EKCH", "radius_km": 0}, "invalid_radius"),
    ({"airfield": "EKCH", "kind": "bogus"}, "invalid_kind"),
    ({"near": [1]}, "invalid_near"),
    ({"near": "abc"}, "invalid_near"),
    ({"airfield": "ZZZZ"}, "airfield_not_found"),
    ({"port": "ZZZZZ"}, "port_not_found"),
    ({"event_id": "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"}, "event_not_found"),
])
def test_find_facilities_errors(fapp, args, code):
    res = call(fapp, "find_facilities", args)
    assert res.isError and code in res.content[0].text.split("\n")[0] and f": {code}" in res.content[0].text


def test_find_facilities_empty(fapp):
    res = call(fapp, "find_facilities", {"near": [-40.0, 0.0]})
    assert not res.isError and [b.text for b in res.content] == ["no facilities match"]
    assert res.structuredContent == {"result": []}


def test_get_event_context_equals_rest(fapp):
    from fastapi.testclient import TestClient
    ev = make_event()
    fapp.state.event_store.append([ev])
    with TestClient(fapp, headers={"X-API-Key": KEY}) as c:
        rest = c.get(f"/v1/events/{ev.id}/context").json()
    res, bad = calls(fapp, ("get_event_context", {"id": ev.id}),
                     ("get_event_context", {"id": "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"}))
    assert not res.isError and json.loads(res.content[0].text) == rest
    assert bad.isError and "event_not_found" in bad.content[0].text


def _explain(app, ev):
    res = call(app, "explain_event", {"id": ev.id})
    assert not res.isError
    return res.content[0].text


SECTION = (
    "Nearby responders (OpenStreetMap, within 25 km of the event point; no live availability or capacity):\n"
    "- Hospital: Hvidovre Hospital, 4.5 km (emergency; trauma, cardiology; tel +45 3862 3862)\n"
    "- Hospital: Roskilde Sygehus, 17.9 km (emergency; emergency)\n"
    "- Hospital: Klinik Amager, 2.0 km\n"
    "- Police: Taarnby Politi, 2.6 km (state)\n"
    "- Fire station: Station Amager, 1.0 km (professional)"
)


def test_explain_event_with_dataset_has_responders_section(fapp):
    ev = make_event()
    fapp.state.event_store.append([ev])
    lines = _explain(fapp, ev).split("\n")
    assert lines[-1].startswith("Event evidence supports")
    start = next(i for i, l in enumerate(lines) if l.startswith("Nearby responders"))
    assert "\n".join(lines[start:-1]) == SECTION


def test_explain_event_without_dataset_unchanged(build_app, tmp_path):
    app = build_app(facility_store=empty_store(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    text = _explain(app, ev)
    assert "Nearby responders" not in text and text.splitlines()[-1].startswith("Event evidence supports")


def test_explain_event_all_empty_prints_none_within(fapp):
    ev = make_event(lon=-40.0, lat=0.0)
    fapp.state.event_store.append([ev])
    lines = _explain(fapp, ev).split("\n")
    i = next(i for i, l in enumerate(lines) if l.startswith("Nearby responders"))
    assert lines[i + 1:i + 4] == ["- Hospital: none within 25 km", "- Police: none within 25 km",
                                  "- Fire station: none within 25 km"]


def test_explain_vessel_event_section_order(fapp):
    ev = make_vessel_event(lon=24.96, lat=60.17, port="FIHEL")
    fapp.state.event_store.append([ev])
    lines = _explain(fapp, ev).split("\n")
    assert lines[-1].startswith("Event evidence supports") and lines[-2].startswith("AIS identity")
    i = next(i for i, l in enumerate(lines) if l.startswith("Nearby responders"))
    assert i < len(lines) - 2 and any("Helsinki" in l for l in lines[i:])
