"""T29: A2A find_facilities parsing (pure)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, parse_message

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
EID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"


def p(text: str = "", data: dict | None = None):
    return parse_message(text, data, NOW)


def bad(text: str = "", data: dict | None = None) -> str:
    with pytest.raises(NeedInput) as ei:
        p(text, data)
    return str(ei.value)


@pytest.mark.parametrize("text,kinds,site", [
    ("hospitals near LKPR", ("hospital",), ("airfield", "LKPR")),
    ("Hospital near lkpr", ("hospital",), ("airfield", "LKPR")),
    ("police near FIHEL", ("police",), ("port", "FIHEL")),
    ("fire stations near EKCH", ("fire_station",), ("airfield", "EKCH")),
    ("fire station near EKCH", ("fire_station",), ("airfield", "EKCH")),
    ("fire near EKCH", ("fire_station",), ("airfield", "EKCH")),
    ("find hospitals near LKPR", ("hospital",), ("airfield", "LKPR")),
    ("show police at port FIHEL", ("police",), ("port", "FIHEL")),
    ("list firefighters around airport EKCH", ("fire_station",), ("airfield", "EKCH")),
    ("emergency hospitals near LKPR", ("hospital",), ("airfield", "LKPR")),
])
def test_text_forms(text, kinds, site):
    r = p(text)
    assert r.skill == "find_facilities" and r.kinds == kinds
    assert getattr(r, site[0]) == site[1]
    assert r.radius_km == 25.0 and r.limit == 10
    assert r.emergency == (True if text.startswith("emergency") else None)


@pytest.mark.parametrize("tail", ["within 10km", "within 10 km", "radius 10", "within 10"])
def test_radius_forms(tail):
    assert p(f"hospitals near EKCH {tail}").radius_km == 10.0


def test_radius_decimal_and_example():
    assert p("hospitals near EKCH within 10.5km").radius_km == 10.5
    r = p("fire stations near EKCH within 10km")
    assert (r.kinds, r.airfield, r.radius_km, r.limit) == (("fire_station",), "EKCH", 10.0, 10)


@pytest.mark.parametrize("tail", ["within 0", "within 101", "within abc", "within"])
def test_radius_errors(tail):
    assert "Examples" in bad(f"hospitals near EKCH {tail}")


def test_responders():
    r = p(f"responders for {EID}")
    assert r.event_id == EID and r.kinds is None and r.radius_km == 25.0
    assert "event id" in bad("responders for evt_bad")
    r = p("responders near FIHEL")
    assert r.port == "FIHEL" and r.kinds is None
    assert p("responders near FIHEL limit 3").limit == 3


def test_near_lonlat_and_bad_site():
    assert p("hospitals near 14.26,50.10").near == (14.26, 50.10)
    assert p("hospitals near 14.26, 50.10").near == (14.26, 50.10)
    for t in ("hospitals near XY", "hospitals near", "hospitals"):
        assert "Examples" in bad(t)
    assert "ICAO" in bad("hospitals near XY")


def test_limit_text():
    assert p("hospitals near LKPR limit 5").limit == 5
    assert p("hospitals near LKPR").limit == 10
    bad("hospitals near LKPR limit 51")


def test_emergency_rules():
    assert "hospitals only" in bad("emergency police near EKCH")
    assert "hospitals only" in bad("emergency fire near EKCH")
    assert "hospitals only" in bad("emergency responders near EKCH")


def test_data_forms():
    r = p(data={"skill": "find_facilities", "airfield": "lkpr", "kind": "hospital", "limit": 5})
    assert (r.kinds, r.airfield, r.limit, r.radius_km) == (("hospital",), "LKPR", 5, 25.0)
    assert p(data={"skill": "find_facilities", "near": [14.26, 50.1]}).near == (14.26, 50.1)
    assert p(data={"skill": "find_facilities", "near": "14.26,50.1"}).near == (14.26, 50.1)
    r = p(data={"skill": "find_facilities", "port": "fihel", "kind": ["hospital", "police"]})
    assert r.kinds == ("hospital", "police") and r.limit == 10 and r.port == "FIHEL"
    r = p(data={"skill": "find_facilities", "event_id": EID, "radius_km": 10, "speciality": ["Trauma"], "emergency": True})
    assert r.event_id == EID and r.radius_km == 10.0 and r.speciality == ("trauma",) and r.emergency is True
    assert p(data={"skill": "find_facilities", "airfield": "EKCH", "kind": "hospital,police"}).kinds == ("hospital", "police")


@pytest.mark.parametrize("data", [
    {"airfield": "EKCH", "port": "FIHEL"},
    {},
    {"airfield": "EKCH", "bogus": 1},
    {"airfield": "EKCH", "limit": 51},
    {"airfield": "EKCH", "limit": True},
    {"airfield": "EKCH", "radius_km": 0},
    {"airfield": "EKCH", "radius_km": True},
    {"airfield": "EKCH", "kind": "x"},
    {"airfield": "EKCH", "emergency": "yes"},
    {"airfield": "EKCH", "speciality": 5},
    {"airfield": "EK"},
    {"event_id": "evt_bad"},
    {"near": [200, 1]},
    {"near": [1]},
])
def test_data_errors(data):
    assert "Examples" in bad(data={"skill": "find_facilities", **data})


def test_filter_key_gets_facilities_key_list():
    msg = bad(data={"skill": "find_facilities", "filter": {}})
    assert "Allowed: skill, near, airfield, port, event_id, kind, radius_km, speciality, emergency, limit" in msg
    assert "skill, filter, limit, id" not in msg


def test_regression_query_verbs_and_examples():
    assert p("find events at EKCH").skill == "query_events"
    assert p("show events at EKCH").filter.airfield == ["EKCH"]
    for ex in ("hospitals near LKPR", "police near FIHEL", f"responders for {EID}"):
        assert ex in EXAMPLES and p(ex).skill == "find_facilities"
