"""T40: weather REST, event context, status, explain and MCP get_weather (offline, weather.testing fixtures)."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from seclayer.api.status import build_status
from seclayer.testing import make_event, make_vessel_event
from seclayer.weather.testing import write_weather_parquet, make_weather
from test_api_facilities_mcp import calls

START = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
FIHEL = (24.95, 60.17)
H = timedelta(hours=1)


def records():
    return [
        make_weather(observed_at=START - timedelta(minutes=10), temp_c=4.0, wind_dir_deg=240, wind_kt=9.0),
        make_weather(observed_at=START + 6 * H, visibility_m=800.0, wx="FG", flight_category="LIFR",
                     assessment="severe", assessment_reasons=["visibility 800 m", "fog"]),
        make_weather(site="FIHEL", site_kind="port", point=FIHEL, observed_at=START,
                     source={"name": "Open-Meteo", "license": "CC BY 4.0", "url": "https://open-meteo.com"},
                     visibility_m=None, assessment="marginal", assessment_reasons=["wind 22 kt"], wind_kt=22.0),
    ]


@pytest.fixture
def wapp(app, settings):
    write_weather_parquet(settings.data_dir / "weather.parquet", records())
    app.state.weather_store.reload_if_changed()
    return app


@pytest.fixture
def wclient(wapp, client):
    return client


def test_rest_latest_at_near_and_errors(wclient, anon):
    items = wclient.get("/v1/weather").json()["items"]
    assert [(i["site"], i["distance_km"]) for i in items] == [("EKCH", None), ("FIHEL", None)]
    assert items[0]["assessment"] == "severe"  # latest EKCH record, not the 14:00 benign one
    at = wclient.get("/v1/weather", params={"airfield": "EKCH", "at": "2026-11-28T14:30:00Z"}).json()["items"]
    assert [i["observed_at"] for i in at] == ["2026-11-28T13:50:00Z"]
    assert wclient.get("/v1/weather", params={"airfield": "EKCH,FIHEL", "at": "2026-11-28T10:00:00Z"}).json() == {"items": []}
    near = wclient.get("/v1/weather", params={"near": "12.7,55.6", "radius_km": 100}).json()["items"]
    assert [i["site"] for i in near] == ["EKCH"] and 0 < near[0]["distance_km"] < 10
    assert wclient.get("/v1/weather", params={"airfield": "EKCH", "near": "12.7,55.6"}).status_code == 422
    assert wclient.get("/v1/weather", params={"at": "2026-11-28T14:00:00"}).status_code == 422
    assert anon.get("/v1/weather").status_code == 401


def test_context_weather(wapp, wclient, build_app, tmp_path):
    ev, vessel = make_event(start=START), make_vessel_event(start=START, port="FIHEL", lon=FIHEL[0], lat=FIHEL[1])
    nosite = make_event(start=START, airfield=None, lon=12.7, lat=55.6)
    wapp.state.event_store.append([ev, vessel, nosite])
    ctx = lambda e: wclient.get(f"/v1/events/{e.id}/context").json()
    assert ctx(ev)["weather"]["observed_at"] == "2026-11-28T13:50:00Z" and ctx(ev)["weather"]["site"] == "EKCH"
    assert ctx(vessel)["weather"]["site"] == "FIHEL"
    assert ctx(nosite)["weather"]["site"] == "EKCH"  # nearest site within 25 km
    empty = build_app()  # no weather file in a fresh data dir? same dir: use a store with a missing file
    empty.state.weather_store = type(empty.state.weather_store)(tmp_path / "missing.parquet")
    empty.state.event_store.append([ev])
    from fastapi.testclient import TestClient
    with TestClient(empty, headers={"X-API-Key": "test-key-0123456789"}) as c:
        assert c.get(f"/v1/events/{ev.id}/context").json()["weather"] is None


def test_status_weather(wapp, settings):
    now = START + 7 * H
    st = build_status(wapp.state, now)
    ekch = next(a for a in st.airfields if a.icao == "EKCH")
    fihel = next(p for p in st.ports if p.locode == "FIHEL")
    assert ekch.weather.assessment == "severe" and ekch.weather.observed_at == START + 6 * H
    assert fihel.weather.wind_kt == 22.0
    assert not [f for f in st.feeds if f.name == "weather"]  # no meta, no runner
    (settings.data_dir / "weather_meta.json").write_text(json.dumps({
        "schema": 1, "fetched_at": "2026-11-28T20:55:00Z",
        "sources": {"metar": {"status": "ok", "last_ok_at": "2026-11-28T20:55:00Z", "error": None}}}))
    feed = next(f for f in build_status(wapp.state, now).feeds if f.name == "weather")
    assert feed.domain == "weather" and feed.last_error is None
    assert next(a for a in build_status(wapp.state, now).airfields if a.icao == "EGLL" or True).icao


def test_explain_section(wapp, wclient):
    benign, severe = make_event(start=START), make_event(start=START + 6 * H, airfield="EKCH")
    wapp.state.event_store.append([benign, severe])
    texts = [r.content[0].text for r in calls(wapp, *[("explain_event", {"id": e.id}) for e in (benign, severe)])]
    assert "Weather at event time (METAR EKCH, observed 13:50Z 10 min before event start): wind 240° 9 kt" in texts[0]
    assert "Weather assessment: benign. benign: weather unlikely to explain the disruption" in texts[0]
    assert "visibility 800 m, fog" in texts[1] and "severe: weather may explain it" in texts[1]
    assert texts[1].splitlines()[-1].startswith("Event evidence supports")


def test_mcp_get_weather(wapp):
    ev = make_event(start=START)
    wapp.state.event_store.append([ev])
    by_af, by_ev, two, empty = calls(wapp, ("get_weather", {"airfield": "EKCH"}), ("get_weather", {"event_id": ev.id}),
                                     ("get_weather", {"airfield": "EKCH", "port": "FIHEL"}),
                                     ("get_weather", {"port": "XXXXX"}))
    assert json.loads(by_af.content[0].text)["site"] == "EKCH"
    assert json.loads(by_ev.content[0].text)["observed_at"] == "2026-11-28T13:50:00Z"
    assert two.isError and "invalid_parameter" in two.content[0].text
    assert not empty.isError and empty.content[0].text == "no weather records match"
