"""REST, subscription and MCP behaviour for maritime events and the new filter fields."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from seclayer.api.mcp_server import mount_mcp
from seclayer.filters import EventFilter
from seclayer.models import new_event_id
from seclayer.testing import make_event, make_vessel_event

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _factory(app):
    def create(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000",
                                 headers=headers, timeout=timeout, auth=auth, follow_redirects=False)
    return create

AIR_KEYS = {"kind", "icao24", "registration", "callsign", "type_code", "operator", "airfield"}


def _events():
    evs = []
    for i in range(3):
        s = BASE + timedelta(minutes=10 * i)
        evs.append(make_event(start=s, id=new_event_id(s)))
    specs = [("273272850", "9302139", "FIHMN"), ("273999111", "9074729", "FIHEL")]
    for i, (m, imo, p) in enumerate(specs):
        s = BASE + timedelta(minutes=5 + 10 * i)
        evs.append(make_vessel_event(start=s, id=new_event_id(s), mmsi=m, imo=imo, port=p))
    return evs


PARAMS = [
    ({"domain": "maritime"}, {"domain": "maritime"}),
    ({"port": "FIHMN"}, {"port": "FIHMN"}),
    ([("port", "fihmn"), ("port", "FIHEL")], {"port": "fihmn,FIHEL"}),
    ({"mmsi": "273272850"}, {"mmsi": "273272850"}),
    ({"imo": "IMO9302139"}, {"imo": "IMO9302139"}),
    ({"domain": "air"}, {"domain": "air"}),
    ({"domain": "maritime", "port": "FIHMN", "min_score": "0.5"}, {"domain": "maritime", "port": "FIHMN", "min_score": 0.5}),
]


@pytest.mark.parametrize("params,kw", PARAMS)
def test_rest_events_maritime_parity(client, app, seed, params, kw):
    events = _events()
    seed(app, events)
    expected = sorted((e.id for e in events if EventFilter(**kw).matches(e)), reverse=True)
    assert expected
    items = client.get("/v1/events", params=params).json()["items"]
    assert [i["id"] for i in items] == expected


def test_rest_maritime_event_json(client, app, seed):
    v = make_vessel_event()
    seed(app, [v])
    item = client.get("/v1/events", params={"domain": "maritime"}).json()["items"][0]
    assert item == v.model_dump(mode="json")
    assert item["subject"]["mmsi"] == "273272850"


@pytest.mark.parametrize("q", ["mmsi=abc", "imo=123", "imo=IMO", "port=FIH", "domain=sea"])
def test_rest_bad_maritime_filters(client, q):
    r = client.get(f"/v1/events?{q}")
    assert r.status_code == 422 and "invalid_filter" in r.text


def test_rest_unknown_parameter(client):
    r = client.get("/v1/events?portt=X")
    assert r.status_code == 422 and "unknown_parameter" in r.text


def test_subscription_filter_accepts_new_fields(client):
    body = {"url": "http://127.0.0.1:9000/hooks/layer", "secret": "s3cr3t-demo-secret-0123456789",
            "filter": {"domain": ["maritime"], "port": ["fihmn"], "mmsi": ["273272850"]}}
    r = client.post("/v1/subscriptions", json=body)
    assert r.status_code == 201
    (item,) = client.get("/v1/subscriptions").json()
    assert item["filter"]["port"] == ["FIHMN"] and item["filter"]["domain"] == ["maritime"]
    body["filter"] = {"mmsi": ["12"]}
    assert client.post("/v1/subscriptions", json=body).status_code == 422


def _mcp(app, settings, calls):
    mount_mcp(app)

    async def run():
        out = []
        async with app.router.lifespan_context(app):
            async with streamablehttp_client("http://127.0.0.1:8000/mcp", headers={"X-API-Key": settings.api_key.get_secret_value()},
                                             httpx_client_factory=_factory(app)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    for name, args in calls:
                        out.append(await session.call_tool(name, args))
        return out
    return asyncio.run(run())


def test_mcp_query_events_mmsi_and_port(app, settings, seed):
    events = _events()
    seed(app, events)
    vessel = next(e for e in events if e.subject.mmsi == "273272850")
    r_mmsi, r_port, r_air, r_bad = _mcp(app, settings, [
        ("query_events", {"mmsi": "273272850"}), ("query_events", {"port": "FIHMN"}),
        ("query_events", {"domain": "air"}), ("query_events", {"mmsi": "abc"})])
    for r in (r_mmsi, r_port):
        rows = [json.loads(b.text) for b in r.content]
        assert [x["id"] for x in rows] == [vessel.id]
        assert rows[0]["subject"]["mmsi"] == "273272850" and rows[0]["subject"]["name"] == "GEFEST"
        assert rows[0]["subject"]["port"] == "FIHMN"
    rows = [json.loads(b.text) for b in r_air.content]
    assert len(rows) == 3 and all(set(x["subject"]) == AIR_KEYS for x in rows)
    assert r_bad.isError


def test_mcp_explain_event_vessel(app, settings, seed):
    v = make_vessel_event(summary="Listed vessel GEFEST (MMSI 273272850, shadow fleet) in port FIHMN")
    seed(app, [v])
    (r,) = _mcp(app, settings, [("explain_event", {"id": v.id})])
    lines = r.content[0].text.split("\n")
    assert "Subject: vessel GEFEST (MMSI 273272850, IMO 9302139, flag RU) at port FIHMN." in lines
    assert lines[-2] == ("AIS identity is self-reported and can be wrong or spoofed; "
                         "a list match is not proof of sanctions evasion.")
    assert lines[-1] == "Event evidence supports the stated detection and does not establish attribution or intent."
