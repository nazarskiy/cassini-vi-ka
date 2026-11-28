from datetime import UTC, datetime

import h3
import pytest

from seclayer.facilities import normalise as nm

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def node(tags, lat=50.08, lon=14.42, id=1):
    return {"type": "node", "id": id, "lat": lat, "lon": lon, "tags": tags}


def norm(tags, kind="hospital", **kw):
    return nm.normalise_element(node(tags, **kw), kind, retrieved_at=T)


def test_id_and_source_from_node_way_relation():
    for typ in ("node", "way", "relation"):
        el = {"type": typ, "id": 42, "center": {"lat": 50.0, "lon": 14.0}, "tags": {"amenity": "hospital", "name": "X"}}
        f = nm.normalise_element(el, "hospital", retrieved_at=T)
        assert f.id == f"osm-{typ}-42" and f.source.osm_id == f"{typ}/42"
        assert f.source.retrieved_at == T and f.source.license == "ODbL"


def test_point_from_center_for_way():
    el = {"type": "way", "id": 1, "center": {"lat": 50.0755, "lon": 14.3280}, "tags": {"name": "A"}}
    assert nm.normalise_element(el, "hospital", retrieved_at=T).point == (14.328, 50.0755)


def test_point_rounded_to_6_decimals():
    f = norm({"name": "A"}, lat=50.12345678, lon=14.98765432)
    assert f.point == (14.987654, 50.123457)


def test_h3_res7():
    f = norm({"name": "A"})
    assert f.h3 == h3.latlng_to_cell(50.08, 14.42, 7) and h3.get_resolution(f.h3) == 7


def test_name_fallbacks():
    assert norm({"name": "  A   B "}).name == "A B"
    assert norm({"official_name": "Off"}).name == "Off"
    assert norm({"name:en": "En"}).name == "En"
    assert norm({"operator": "Op"}).name == "Op"
    assert norm({"amenity": "hospital"}).name == "Hospital (unnamed)"
    assert norm({"amenity": "police"}, "police").name == "Police station (unnamed)"
    assert norm({"amenity": "fire_station"}, "fire_station").name == "Fire station (unnamed)"
    assert len(norm({"name": "x" * 500}).name) == 200


def test_name_en():
    assert norm({"name": "A", "name:en": "Eng"}).name_en == "Eng"
    assert norm({"name": "A", "int_name": "Ascii"}).name_en == "Ascii"
    assert norm({"name": "A", "int_name": "Čeština"}).name_en is None


def test_address_fallbacks():
    f = norm({"name": "A", "addr:place": "Náves", "addr:housenumber": "5", "addr:postcode": "", "addr:village": "Ves"})
    assert (f.address.street, f.address.housenumber, f.address.postcode, f.address.city) == ("Náves", "5", None, "Ves")
    f = norm({"name": "A", "addr:street": "S", "addr:city": "C", "addr:town": "T"})
    assert f.address.street == "S" and f.address.city == "C"
    assert norm({"name": "A", "addr:suburb": "Sub", "addr:town": "T"}).address.city == "Sub"


def test_contact_fallbacks_and_semicolon_phone():
    f = norm({"name": "A", "contact:phone": "+420 111; +420 222", "contact:website": "https://w", "contact:email": "a@b.cz",
              "opening_hours": " Mo-Fr 08:00-16:00 "})
    assert f.phone == "+420 111" and f.website == "https://w" and f.email == "a@b.cz"
    assert f.opening_hours == "Mo-Fr 08:00-16:00"
    assert norm({"name": "A", "url": "https://u"}).website == "https://u"
    assert len(norm({"name": "A", "opening_hours": "x" * 300}).opening_hours) == 200


def test_wikidata_must_match_Q_pattern():
    assert norm({"name": "A", "wikidata": "Q123"}).wikidata == "Q123"
    assert norm({"name": "A", "wikidata": "xyz"}).wikidata is None


def test_country_from_addr_country():
    assert norm({"name": "A", "addr:country": "de"}, lat=50.08, lon=14.42).country == "DE"
    assert norm({"name": "A", "is_in:country_code": "pl"}).country == "PL"
    assert norm({"name": "A", "addr:country": "Germany"}).country == "CZ"  # not 2 letters: falls to polygon


CZ_IN = {"Prague": (14.42, 50.08), "Brno": (16.61, 49.20), "Ostrava": (18.29, 49.82), "Cheb": (12.37, 50.08),
         "Decin": (14.21, 50.78), "Znojmo": (16.05, 48.86), "Cesky Tesin": (18.62, 49.745), "Varnsdorf": (14.62, 50.91)}
CZ_OUT = {"Dresden": (13.74, 51.05), "Wroclaw": (17.04, 51.11), "Vienna": (16.37, 48.21), "Linz": (14.29, 48.31),
          "Bratislava": (17.11, 48.15), "Nuremberg": (11.08, 49.45)}


@pytest.mark.parametrize("name", CZ_IN)
def test_country_cz_polygon_points_inside(name):
    assert nm._in_czechia(*CZ_IN[name])


@pytest.mark.parametrize("name", CZ_OUT)
def test_country_cz_polygon_points_outside(name):
    assert not nm._in_czechia(*CZ_OUT[name])


def test_country_cz_polygon_points():
    assert all(nm._in_czechia(*p) for p in CZ_IN.values())
    assert not any(nm._in_czechia(*p) for p in CZ_OUT.values())
    assert len(CZ_IN) + len(CZ_OUT) == 14


def test_country_null_outside_cz_without_addr_country():
    f = norm({"name": "Polizei"}, "police", lat=51.05, lon=13.74)
    assert f.country is None


def test_skip_without_coordinates():
    assert nm.normalise_element({"type": "node", "id": 1, "tags": {"name": "A"}}, "hospital", retrieved_at=T) is None
    assert nm.normalise_element({"type": "way", "id": 1, "tags": {"name": "A"}}, "hospital", retrieved_at=T) is None


def test_skip_no_tags_zero_coords_and_out_of_bounds():
    assert nm.normalise_element({"type": "node", "id": 1, "lat": 50, "lon": 14}, "hospital", retrieved_at=T) is None
    assert norm({"name": "A"}, lat=0.0, lon=0.0) is None
    assert norm({"name": "A"}, lat=10.0, lon=14.0) is None
    assert norm({"name": "A"}, lat=50.0, lon=60.0) is None


def test_skip_abandoned_and_disused():
    assert norm({"name": "A", "abandoned": "yes"}) is None
    assert norm({"name": "A", "disused": "yes"}, "fire_station") is None


def test_skip_police_barracks_and_car_pound():
    for v in ("barracks", "car_pound", "training", "checkpoint"):
        assert norm({"name": "P", "police": v}, "police") is None
    assert norm({"name": "P", "access": "private"}, "police") is None
    assert norm({"name": "H", "access": "private"}, "hospital") is not None  # hospitals are kept


def test_operator_type_aliases():
    cases = {"public": "public", "private": "private", "government_facility-public": "government",
             "government": "government", "state_primary_health_care": "public", "Weird_Kind": "weird_kind",
             "religious": "religious"}
    for raw, want in cases.items():
        assert norm({"name": "A", "operator:type": raw}).operator_type == want
    assert norm({"name": "A", "government": "ministry"}).operator_type == "government"
    assert len(norm({"name": "A", "operator:type": "x" * 90}).operator_type) == 40
    assert norm({"name": "A"}).operator_type is None


def test_non_hospital_fields_are_none_for_police_and_fire():
    for kind, tags in (("police", {"amenity": "police", "name": "P"}), ("fire_station", {"name": "F"})):
        f = norm(tags, kind)
        assert (f.specialities, f.speciality_source, f.emergency, f.beds, f.helipad) == (None,) * 5


def test_cz_operator_type_defaults_for_police_fire():
    assert norm({"name": "Policie ČR OO"}, "police").operator_type == "government"
    assert norm({"name": "Městská policie Brno"}, "police").operator_type == "government"
    assert norm({"name": "SDH Líbeznice"}, "fire_station").operator_type == "community"
    assert norm({"name": "HZS podniku Škoda"}, "fire_station").operator_type is None
    # outside CZ no default is invented
    assert norm({"name": "Polizei Dresden", "operator": "Polizei Sachsen"}, "police", lat=51.05, lon=13.74).operator_type is None


def test_fixtures_normalise_without_error():
    import json
    from pathlib import Path

    d = Path(__file__).parents[1] / "fixtures" / "facilities"
    for name, kind in (("cz_hospitals_sample.json", "hospital"), ("cz_police_sample.json", "police"), ("cz_fire_sample.json", "fire_station")):
        els = json.loads((d / name).read_text())["elements"]
        out = [nm.normalise_element(e, kind, retrieved_at=T) for e in els]
        assert sum(o is not None for o in out) >= len(els) - 3
        assert all(o.description for o in out if o)
