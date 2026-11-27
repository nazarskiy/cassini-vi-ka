from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from seclayer.filters import BBox, EventFilter
from seclayer.models import EventType
from seclayer.testing import make_event


def t(h, m=0, s=0):
    return datetime(2026, 11, 28, h, m, s, tzinfo=UTC)


def test_filter_comma_string_parsing():
    f = EventFilter(airfield="ekch, EDDM", type="airport_disruption,watchlist_flight",
                    bbox="12.0,55.0,13.0,56.0")
    assert f.airfield == ["EKCH", "EDDM"]
    assert f.type == [EventType.airport_disruption, EventType.watchlist_flight]
    assert f.bbox == BBox(12.0, 55.0, 13.0, 56.0)
    assert EventFilter(icao24="4CA7B3").icao24 == ["4ca7b3"]


def test_filter_empty_list_is_none():
    f = EventFilter(type=[], airfield="", icao24=" , ", h3=[])
    assert f.type is None and f.airfield is None and f.icao24 is None and f.h3 is None


def test_filter_bbox_string_and_validation():
    assert EventFilter(bbox="12,55,13,56").bbox == BBox(12, 55, 13, 56)
    assert EventFilter(bbox=[12, 55, 13, 56]).bbox == BBox(12, 55, 13, 56)
    for bad in ("13,55,12,56", "12,56,13,55", "12,55,13,95", "1,2,3", "a,b,c,d"):
        with pytest.raises(ValidationError):
            EventFilter(bbox=bad)


def test_filter_h3_rejects_res8_and_invalid():
    with pytest.raises(ValidationError):
        EventFilter(h3="881f058181fffff")
    with pytest.raises(ValidationError):
        EventFilter(h3="zzz")
    assert EventFilter(h3="871f05818ffffff").h3 == ["871f05818ffffff"]


def test_filter_h3_uppercase_lowercased():
    assert EventFilter(h3="841F059FFFFFFFF").h3 == ["841f059ffffffff"]


def test_filter_since_after_until_rejected():
    with pytest.raises(ValidationError):
        EventFilter(since=t(15), until=t(14))


def test_filter_min_score_range():
    with pytest.raises(ValidationError):
        EventFilter(min_score=1.5)
    with pytest.raises(ValidationError):
        EventFilter(min_confidence=-0.1)


def test_matches_each_field():
    e = make_event(start=t(13), end=t(15), icao24="4ca7b3", score=0.8, confidence=0.5)
    cases = [
        (dict(type="airport_disruption"), dict(type="watchlist_flight")),
        (dict(airfield="EKCH"), dict(airfield="EDDM")),
        (dict(icao24="4ca7b3"), dict(icao24="aaaaaa")),
        (dict(h3="871f05818ffffff"), dict(h3="871f8d0f1ffffff")),
        (dict(h3="831f05fffffffff"), dict(h3="831f8dfffffffff")),
        (dict(bbox="12,55,13,56"), dict(bbox="0,0,1,1")),
        (dict(bbox="12.656,55.6179,12.656,55.6179"), dict(bbox="12.657,55,13,56")),
        (dict(since=t(14), until=t(14)), dict(since=t(16))),
        (dict(until=t(14)), dict(until=t(12))),
        (dict(min_score=0.8), dict(min_score=0.81)),
        (dict(min_confidence=0.5), dict(min_confidence=0.51)),
    ]
    for ok, bad in cases:
        assert EventFilter(**ok).matches(e), ok
        assert not EventFilter(**bad).matches(e), bad
    assert EventFilter().matches(e)
    assert EventFilter(type="airport_disruption", airfield="EKCH", min_score=0.5).matches(e)
    assert not EventFilter(type="airport_disruption", airfield="EDDM", min_score=0.5).matches(e)
    no_af = make_event(type=EventType.watchlist_flight, airfield=None, icao24="4ca7b3")
    assert not EventFilter(airfield="EKCH").matches(no_af)


def test_matches_since_until_boundaries():
    e = make_event(start=t(13), end=t(15))
    assert EventFilter(since=t(15, 0, 0)).matches(e)
    assert EventFilter(until=t(13, 0, 0)).matches(e)
    assert not EventFilter(since=t(15, 0, 1)).matches(e)
    assert not EventFilter(until=t(12, 59, 59)).matches(e)
