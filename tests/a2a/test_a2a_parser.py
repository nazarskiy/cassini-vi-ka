"""T16p: A2A request parser (pure, no SDK, no I/O)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, SkillRequest, parse_message
from seclayer.filters import BBox, EventFilter

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
EID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"


def p(text: str = "", data: dict | None = None) -> SkillRequest:
    return parse_message(text, data, NOW)


def test_events_at_airfield_last_24h():
    r = p("events at EKCH last 24h")
    assert r.skill == "query_events" and r.limit == 50
    assert r.filter.airfield == ["EKCH"]
    assert r.filter.since == NOW - timedelta(hours=24)


def test_watch_icao24():
    r = p("watch icao24 4b1814")
    assert r.skill == "watch" and r.filter.icao24 == ["4b1814"]


def test_explain():
    r = p(f"explain {EID}")
    assert r.skill == "explain_event" and r.event_id == EID and r.filter is None
    for bad in ("explain evt_xyz", "explain", f"explain {EID} {EID}"):
        with pytest.raises(NeedInput):
            p(bad)


def test_upper_case_keywords_and_lists():
    r = p("EVENTS TYPE watchlist_flight ICAO24 00FFEE,4b1814 limit 10 min_score 0.5")
    assert r.filter.type == ["watchlist_flight"]
    assert r.filter.icao24 == ["00ffee", "4b1814"]
    assert r.limit == 10 and r.filter.min_score == 0.5


def test_aliases_and_fillers():
    r = p("events watchlist at ekch in the last 90m")
    assert r.filter.type == ["watchlist_flight"]
    assert r.filter.airfield == ["EKCH"]
    assert r.filter.since == NOW - timedelta(minutes=90)


@pytest.mark.parametrize("text", ["watch icao24 4b1814 last 2h", "watch limit 5"])
def test_watch_rejects_last_limit(text):
    with pytest.raises(NeedInput, match="quer"):
        p(text)


@pytest.mark.parametrize(
    "text,token", [("registration XX-SYN01", "registration"), ("show me suspicious planes", "suspicious"), ("", None)]
)
def test_unparseable_text(text, token):
    with pytest.raises(NeedInput) as ei:
        p(text)
    msg = str(ei.value)
    if token:
        assert token in msg
    for ex in EXAMPLES:
        assert ex in msg
    assert msg.endswith("Examples:\n- " + "\n- ".join(EXAMPLES))


def test_registration_hint():
    with pytest.raises(NeedInput, match="icao24"):
        p("registration XX-SYN01")


@pytest.mark.parametrize("text", ["events icao24 12345", "events limit 0", "events limit 101", "events last 0h"])
def test_bad_values(text):
    with pytest.raises(NeedInput):
        p(text)


def test_filler_after_verb():
    assert p("events events at EKCH").filter.airfield == ["EKCH"]


def test_data_filters():
    r = p(data={"skill": "query_events", "filter": {"bbox": [10, 50, 12, 52]}})
    assert r.filter.bbox == BBox(10, 50, 12, 52)
    r = p(data={"skill": "query_events", "filter": {"since": "2026-11-28T00:00:00Z", "icao24": ["00FFEE"]}})
    assert r.filter.since == datetime(2026, 11, 28, tzinfo=UTC)
    assert r.filter.icao24 == ["00ffee"]
    r = p(data={"skill": "watch", "filter": {"airfield": "EKCH,EDDM"}})
    assert r.filter.airfield == ["EKCH", "EDDM"]


def test_data_forms():
    r = p(data={"skill": "query_events", "filter": {"airfield": ["EKCH"]}, "limit": 20.0})
    assert r.limit == 20 and isinstance(r.limit, int)
    r = p(data={"skill": "explain_event", "id": EID})
    assert r.event_id == EID and r.filter is None
    assert p(data={"skill": "watch", "filter": {}}).skill == "watch"
    bad = [
        {"skill": "query_events", "limit": 2.5},
        {"skill": "query_events", "limit": 101.0},
        {"skill": "bogus"},
        {},
        {"filter": {}},
        {"skill": "watch", "foo": 1},
        {"skill": "query_events", "filter": {"bogus": 1}},
        {"skill": "explain_event"},
        {"skill": "explain_event", "id": "evt_xyz"},
    ]
    for d in bad:
        with pytest.raises(NeedInput) as ei:
            p(data=d)
        assert "Examples:" in str(ei.value)


def test_data_wins_over_text():
    r = p("watch icao24 4b1814", {"skill": "query_events"})
    assert r.skill == "query_events"


def test_filter_default_is_event_filter():
    """Orchestrator decision: query_events and watch always carry an EventFilter."""
    for r in (
        p("events"),
        p("watch"),
        p(data={"skill": "query_events"}),
        p(data={"skill": "watch"}),
        p(data={"skill": "watch", "filter": {}}),
        p(data={"skill": "query_events", "filter": None}),
    ):
        assert isinstance(r.filter, EventFilter)
        assert r.filter == EventFilter()
    assert p(data={"skill": "explain_event", "id": EID}).filter is None


def test_status_text_and_data():
    for t in ("status", "STATUS", "Status"):
        r = p(t)
        assert r.skill == "status" and r.filter is None and r.event_id is None
    assert p(data={"skill": "status"}).skill == "status"
    for bad in ("status now",):
        with pytest.raises(NeedInput, match="no arguments"):
            p(bad)
    for bad in ({"skill": "status", "limit": 5}, {"skill": "status", "filter": {}}):
        with pytest.raises(NeedInput, match="no other fields"):
            p(data=bad)
    with pytest.raises(NeedInput, match="status"):
        p(data={"skill": "nope"})


def test_maritime_tokens():
    r = p("watch mmsi 273272850")
    assert r.skill == "watch" and r.filter.mmsi == ["273272850"]
    r = p("events mmsi 273272850,273272851 last 2h")
    assert r.filter.mmsi == ["273272850", "273272851"] and r.filter.since == NOW - timedelta(hours=2)
    for bad in ("events mmsi 12345", "events mmsi abcdefghi", "events imo 123", "events at port FIH", "events at port",
                "events port"):
        with pytest.raises(NeedInput) as ei:
            p(bad)
        assert "Examples:" in str(ei.value)
    assert "'12345' is not a 9-digit MMSI." in str(pytest.raises(NeedInput, p, "events mmsi 12345").value)
    r = p("events at port FIHEL last 24h")
    assert r.skill == "query_events" and r.filter.port == ["FIHEL"] and r.filter.airfield is None
    assert r.filter.since == NOW - timedelta(hours=24)
    assert p("events at port fihel").filter.port == ["FIHEL"]
    assert p("events port FIHEL,FIHMN").filter.port == ["FIHEL", "FIHMN"]
    r = p("events at EKCH")
    assert r.filter.airfield == ["EKCH"] and r.filter.port is None
    assert p("events type watchlist_vessel").filter.type[0].value == "watchlist_vessel"
    assert p("events vessel").filter.type[0].value == "watchlist_vessel"
    assert p("events watchlist").filter.type[0].value == "watchlist_flight"
    assert p("events imo 9302139").filter.imo == ["9302139"]
    assert p("events imo IMO9302139").filter.imo == ["9302139"]


def test_new_examples_parse():
    assert EXAMPLES[:3] == (
        "events at EKCH last 24h",
        "events type watchlist_flight icao24 00ffee limit 10",
        "explain evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
    )
    assert EXAMPLES[-3:] == ("events at port FIHEL last 24h", "watch mmsi 273123456", "status")
    for ex in EXAMPLES[-3:]:
        p(ex)
