import pytest
from pydantic import ValidationError

from seclayer.facilities.model import FacilityQuery
from seclayer.facilities.testing import make_facility

S13_KEYS = {
    "id", "kind", "name", "name_en", "point", "h3", "country", "address", "operator", "operator_type",
    "phone", "website", "email", "opening_hours", "wikidata", "subtype", "specialities",
    "speciality_source", "emergency", "beds", "helipad", "description", "source",
}


@pytest.mark.parametrize("bbox", [(1, 0, 1, 2), (2, 0, 1, 2), (0, 2, 1, 2), (0, 3, 1, 2)])
def test_bbox_min_ge_max_is_validation_error(bbox):
    with pytest.raises(ValidationError):
        FacilityQuery(bbox=bbox)


def test_bbox_valid():
    assert FacilityQuery(bbox=(12, 48, 19, 52)).bbox == (12, 48, 19, 52)


def test_validation_error_distinguishable_from_cursor_error():
    # pydantic's ValidationError is a ValueError subclass: callers must catch it by type.
    assert issubclass(ValidationError, ValueError)


@pytest.mark.parametrize("kw", [{"radius_km": 100.1}, {"radius_km": 0}, {"limit": 501}, {"limit": 0}])
def test_bounds_rejected(kw):
    with pytest.raises(ValidationError):
        FacilityQuery(**kw)


def test_defaults():
    q = FacilityQuery()
    assert q.radius_km == 25 and q.limit == 100 and q.cursor is None


def test_facility_json_has_all_keys_and_null_hospital_fields_for_police():
    d = make_facility(id="osm-node-9", kind="police").model_dump(mode="json")
    assert set(d) == S13_KEYS
    for k in ("specialities", "speciality_source", "emergency", "beds", "helipad"):
        assert k in d and d[k] is None
    assert d["source"]["retrieved_at"].endswith("Z")
    assert set(d["address"]) == {"street", "housenumber", "postcode", "city"}


def test_point_rounded_and_name_not_empty():
    assert make_facility(point=(14.123456789, 50.1)).point == (14.123457, 50.1)
    with pytest.raises(ValidationError):
        make_facility(name="  ")
