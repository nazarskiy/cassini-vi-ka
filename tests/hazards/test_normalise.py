from datetime import UTC, datetime, timedelta

import h3
import pytest

from seclayer.hazards import normalise as n
from seclayer.hazards.model import SOURCE_LICENSES, HazardSource

NOW = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)


def src(retrieved=NOW):
    return HazardSource(name="GDACS", license=SOURCE_LICENSES["GDACS"], url=None, retrieved_at=retrieved)


def rec(**kw):
    base = dict(id="x-1", kind="wildfire", name="n", geometry=None, point=(-7.93, 37.02), country="PT",
                severity="low", area_ha=None, observed_at=NOW - timedelta(days=1), updated_at=NOW,
                ref_at=NOW - timedelta(hours=1), is_current=True, source=src(), now=NOW)
    base.update(kw)
    return n.build_record(**base)


def test_status_active_recent_past_boundaries():
    st = n.compute_status
    assert st(NOW - timedelta(hours=72), True, NOW) == "active"
    assert st(NOW - timedelta(hours=72, seconds=1), True, NOW) == "recent"
    assert st(NOW - timedelta(days=30), True, NOW) == "recent"
    assert st(NOW - timedelta(days=30, seconds=1), True, NOW) == "past"
    assert st(NOW + timedelta(days=2), True, NOW) == "active"  # future ref_at counts as age 0


def test_status_not_current_is_recent():
    assert n.compute_status(NOW - timedelta(hours=1), False, NOW) == "recent"


def test_severity_gdacs_mapping():
    assert [n.severity_from_gdacs(x) for x in ("Green", "Orange", "Red", "red", None, "Blue")] == \
        ["low", "medium", "high", "high", None, None]


def test_severity_effis_thresholds():
    assert [n.severity_from_area_ha(x) for x in (99.9, 100, 999, 1000, 0.0, None)] == \
        ["low", "medium", "medium", "high", "low", None]


def test_effis_country_el_uk():
    assert n.effis_country("EL") == "GR" and n.effis_country("UK") == "GB"
    assert n.effis_country("pt") == "PT" and n.effis_country("DZ") == "DZ"
    assert n.effis_country("") is None and n.effis_country(None) is None


def test_country_from_name_table():
    assert n.country_from_name("Portugal") == "PT"
    assert n.country_from_name("  CZECHIA ") == "CZ"
    assert n.country_from_name("Türkiye") == "TR" and n.country_from_name("Turkey") == "TR"
    assert n.country_from_name("Kosovo") == "XK"
    assert n.country_from_name("Bosnia and Herzegovina") == "BA"
    assert n.country_from_name("Ecuador") is None
    assert n.country_from_name(None) is None


def test_parse_dt_formats():
    assert n.parse_dt("2026-11-12T01:00:00") == datetime(2026, 11, 12, 1, tzinfo=UTC)
    assert n.parse_dt("2026-10-30 00:00:00") == datetime(2026, 10, 30, tzinfo=UTC)
    d = n.parse_dt("2026-11-03 08:36:50.949183")
    assert d is not None and d.microsecond == 949183 and d.tzinfo is not None
    assert n.parse_dt("2026-11-03T08:00:00Z") == datetime(2026, 11, 3, 8, tzinfo=UTC)
    assert n.parse_dt("2026-11-03T10:00:00+02:00") == datetime(2026, 11, 3, 8, tzinfo=UTC)
    assert n.parse_dt("garbage") is None and n.parse_dt(None) is None and n.parse_dt("") is None


def test_build_record_h3_bbox_point_and_point_geometry_fallback():
    r = rec()
    h = r.hazard
    assert h.geometry == {"type": "Point", "coordinates": [-7.93, 37.02]}
    assert h.point == (-7.93, 37.02) and h.bbox == (-7.93, 37.02, -7.93, 37.02)
    assert h.h3 == h3.latlng_to_cell(37.02, -7.93, 7)
    assert h.status == "active"
    poly = {"type": "Polygon", "coordinates": [[[0, 40], [2, 40], [2, 42], [0, 42], [0, 40]]]}
    p = rec(geometry=poly, point=None).hazard
    assert p.geometry["type"] == "Polygon" and p.bbox == (0, 40, 2, 42) and p.point == (1.0, 41.0)
    with pytest.raises(ValueError):
        rec(geometry=None, point=None)


def test_build_record_truncates_times_to_seconds():
    t = n.parse_dt("2026-11-03 08:36:50.949183")
    r = rec(observed_at=t, updated_at=t, source=src(t))
    assert r.hazard.updated_at == datetime(2026, 11, 3, 8, 36, 50, tzinfo=UTC)
    assert r.hazard.observed_at.microsecond == 0 and r.hazard.source.retrieved_at.microsecond == 0
    assert r.hazard.model_dump(mode="json")["updated_at"].endswith("08:36:50Z")


def test_licence_constants_used():
    for name, text in SOURCE_LICENSES.items():
        assert text and "CC BY" not in text, name
    assert rec().hazard.source.license == SOURCE_LICENSES["GDACS"]
