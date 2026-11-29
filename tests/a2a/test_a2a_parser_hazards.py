"""T36b: A2A find_hazards parsing (pure)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, parse_message

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
EID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"
FIRES = ("wildfire", "burnt_area")


def p(text: str = "", data: dict | None = None):
    return parse_message(text, data, NOW)


def bad(text: str = "", data: dict | None = None) -> str:
    with pytest.raises(NeedInput) as ei:
        p(text, data)
    return str(ei.value)


@pytest.mark.parametrize("text,kinds,statuses,site", [
    ("hazards near LPFR", None, None, ("airfield", "LPFR")),
    ("Hazards near lpfr", None, None, ("airfield", "LPFR")),
    ("find hazards near LPFR", None, None, ("airfield", "LPFR")),
    ("fires near FIHEL", FIRES, None, ("port", "FIHEL")),
    ("wildfires near EKCH", FIRES, None, ("airfield", "EKCH")),
    ("wildfire around EKCH", FIRES, None, ("airfield", "EKCH")),
    ("floods near EKCH", ("flood",), None, ("airfield", "EKCH")),
    ("flood at EKCH", ("flood",), None, ("airfield", "EKCH")),
    ("hazard near port FIHEL", None, None, ("port", "FIHEL")),
    ("hazards near 14.26,50.10", None, None, ("near", (14.26, 50.10))),
    ("active fires near FIHEL", FIRES, ("active",), ("port", "FIHEL")),
    ("show active hazards near LPFR", None, ("active",), ("airfield", "LPFR")),
])
def test_text_forms(text, kinds, statuses, site):
    r = p(text)
    assert r.skill == "find_hazards" and r.kinds == kinds and r.statuses == statuses
    assert getattr(r, site[0]) == site[1]
    assert r.radius_km == 50.0 and r.limit == 10 and r.emergency is None and r.speciality is None


@pytest.mark.parametrize("tail,radius", [("within 100km", 100.0), ("within 100 km", 100.0), ("radius 100.5", 100.5),
                                         ("within 500", 500.0)])
def test_radius_forms(tail, radius):
    r = p(f"fires near FIHEL {tail}")
    assert r.radius_km == radius and r.port == "FIHEL" and r.kinds == FIRES


@pytest.mark.parametrize("tail", ["within 0", "within 501", "within abc", "within"])
def test_radius_errors(tail):
    assert "Examples" in bad(f"fires near FIHEL {tail}")


def test_radius_message_names_500():
    assert "at most 500 km" in bad("hazards near LPFR within 501")


def test_limit_and_event_form():
    assert p("hazards near LPFR limit 5").limit == 5
    bad("hazards near LPFR limit 51")
    r = p(f"hazards for {EID}")
    assert r.event_id == EID and r.kinds is None and r.radius_km == 50.0
    r = p(f"active floods for {EID} within 80 km limit 3")
    assert (r.event_id, r.kinds, r.statuses, r.radius_km, r.limit) == (EID, ("flood",), ("active",), 80.0, 3)
    assert "event id" in bad("hazards for evt_bad")


@pytest.mark.parametrize("text", ["hazards near XY", "hazards near", "hazards", "fires", "active hazards"])
def test_unparsable_site(text):
    assert "Examples" in bad(text)


def test_examples_inserted():
    for ex in ("hazards near LPFR", "fires near FIHEL", "floods near EKCH"):
        assert ex in EXAMPLES and p(ex).skill == "find_hazards"
    assert EXAMPLES[:3][0] == "events at EKCH last 24h" and EXAMPLES[-3:] == ("events at port FIHEL last 24h",
                                                                              "watch mmsi 273123456", "status")


def test_data_forms():
    r = p(data={"skill": "find_hazards", "airfield": "lpfr", "kind": "wildfire", "limit": 5})
    assert (r.skill, r.airfield, r.kinds, r.limit, r.radius_km, r.statuses) == ("find_hazards", "LPFR", ("wildfire",), 5, 50.0, None)
    assert p(data={"skill": "find_hazards", "near": [14.26, 50.1]}).near == (14.26, 50.1)
    assert p(data={"skill": "find_hazards", "near": "14.26,50.1"}).near == (14.26, 50.1)
    assert p(data={"skill": "find_hazards", "port": "fihel"}).port == "FIHEL"
    assert p(data={"skill": "find_hazards", "event_id": EID}).event_id == EID
    assert p(data={"skill": "find_hazards", "airfield": "EKCH", "kind": "flood,Wildfire"}).kinds == ("flood", "wildfire")
    assert p(data={"skill": "find_hazards", "airfield": "EKCH", "kind": ["flood", "other"]}).kinds == ("flood", "other")
    r = p(data={"skill": "find_hazards", "airfield": "EKCH", "status": "active", "radius_km": 100})
    assert r.statuses == ("active",) and r.radius_km == 100.0
    assert p(data={"skill": "find_hazards", "airfield": "EKCH", "status": ["Recent", "past"]}).statuses == ("recent", "past")


@pytest.mark.parametrize("data", [
    {"airfield": "EKCH", "port": "FIHEL"},
    {},
    {"airfield": "EKCH", "limit": 51},
    {"airfield": "EKCH", "limit": 0},
    {"airfield": "EKCH", "limit": True},
    {"airfield": "EKCH", "radius_km": 0},
    {"airfield": "EKCH", "radius_km": 501},
    {"airfield": "EKCH", "radius_km": True},
    {"airfield": "EKCH", "kind": "x"},
    {"airfield": "EKCH", "kind": 5},
    {"airfield": "EKCH", "status": "old"},
    {"airfield": "EK"},
    {"event_id": "evt_bad"},
    {"near": [200, 1]},
])
def test_data_errors(data):
    assert "Examples" in bad(data={"skill": "find_hazards", **data})


@pytest.mark.parametrize("key", ["filter", "id", "speciality"])
def test_unknown_key_gets_hazards_key_list(key):
    msg = bad(data={"skill": "find_hazards", "airfield": "EKCH", key: {}})
    assert f"Unknown key(s) in data part: {key}" in msg
    assert "Allowed: skill, near, airfield, port, event_id, kind, status, radius_km, limit" in msg
    assert "skill, filter, limit, id" not in msg


def test_data_error_names_skill():
    assert "find_hazards needs exactly one of" in bad(data={"skill": "find_hazards"})


def test_regression_facilities_and_events():
    assert p("fire near EKCH").skill == "find_facilities" and p("fire near EKCH").kinds == ("fire_station",)
    r = p("fire stations near EKCH")
    assert r.skill == "find_facilities" and r.kinds == ("fire_station",) and r.statuses is None
    assert p("find events at EKCH").skill == "query_events"
    assert p("hospitals near LKPR").radius_km == 25.0
    assert "hospitals only" in bad("emergency fire near X") or "Examples" in bad("emergency fire near X")
    assert "at most 100 km" in bad("hospitals near EKCH within 101")
    assert "Unknown skill" in bad(data={"skill": "nope"}) and "find_hazards" in bad(data={"skill": "nope"})
