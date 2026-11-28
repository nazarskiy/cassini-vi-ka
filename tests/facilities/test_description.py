from datetime import UTC, datetime

from seclayer.facilities import normalise as nm
from seclayer.facilities.testing import make_facility

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def test_motol_example_exact():
    f = make_facility(name="Fakultní nemocnice v Motole", name_en="Motol University Hospital", subtype="university",
                      address={"city": "Praha 5"}, emergency=True, helipad=True, beds=2200, specialities=None,
                      speciality_source=None)
    assert nm.describe(f) == "University hospital in Praha 5 (Motol University Hospital). Emergency department; helipad on site; 2200 beds."


def test_aviation_medicine_example_exact():
    f = make_facility(name="Ústav leteckého zdravotnictví Praha", name_en="Institute of Aviation Medicine", subtype="other",
                      address={"city": "Praha 6"}, emergency=None, helipad=False, beds=None, specialities=None, speciality_source=None)
    assert nm.describe(f) == "Hospital in Praha 6 (Institute of Aviation Medicine)."


def test_inferred_specialities_wording():
    f = make_facility(name="Fakultní nemocnice v Motole", subtype="university", address={"city": "Praha 5"}, emergency=True,
                      helipad=True, beds=None, specialities=["paediatrics"], speciality_source="inferred_from_name")
    assert nm.describe(f) == ("University hospital in Praha 5 (Fakultní nemocnice v Motole). "
                              "Emergency department; helipad on site; Specialities (inferred from name): paediatrics.")


def test_six_specialities_plus_2_more():
    f = make_facility(name="H", subtype="general", emergency=None, helipad=False, beds=None,
                      specialities=["cardiology", "ent", "surgery", "trauma", "urology", "oncology"], speciality_source="osm")
    assert nm.describe(f) == "General hospital in Praha (H). Specialities: cardiology, ent, surgery, trauma, +2 more.".replace("ent,", "ENT,")


def test_no_emergency_department_and_lower_first():
    f = make_facility(name="H", subtype="general", emergency=False, helipad=True, beds=10, specialities=None, speciality_source=None)
    assert nm.describe(f) == "General hospital in Praha (H). No emergency department; helipad on site; 10 beds."


def test_first_part_capitalised_when_emergency_unknown():
    f = make_facility(name="H", subtype="general", emergency=None, helipad=True, beds=None, specialities=None, speciality_source=None)
    assert nm.describe(f) == "General hospital in Praha (H). Helipad on site."


def test_children_label():
    f = make_facility(name="Dětská nemocnice", subtype="children", emergency=None, helipad=False, specialities=None,
                      speciality_source=None, beds=None)
    assert nm.describe(f).startswith("Children's hospital in Praha (")


def test_hospital_labels():
    labels = {"general": "General hospital", "university": "University hospital", "psychiatric": "Psychiatric hospital",
              "children": "Children's hospital", "rehabilitation": "Rehabilitation hospital",
              "specialised": "Specialised hospital", "other": "Hospital"}
    for st, lab in labels.items():
        f = make_facility(subtype=st, emergency=None, helipad=False, beds=None, specialities=None, speciality_source=None, name="N")
        assert nm.describe(f) == f"{lab} in Praha (N)."


def test_police_municipal_with_operator():
    f = make_facility(kind="police", subtype="municipal", name="Městská policie Brno", address={"city": "Brno"},
                      operator="Město Brno", opening_hours="24/7")
    assert nm.describe(f) == "Municipal police station in Brno (Městská policie Brno). Operated by Město Brno. Open: 24/7."


def test_police_long_opening_hours_omitted_and_other_label():
    f = make_facility(kind="police", subtype="other", name="P", operator=None, opening_hours="Mo-Fr 08:00-16:00; " * 5)
    assert nm.describe(f) == "Police station in Praha (P)."


def test_fire_volunteer_without_operator():
    f = make_facility(kind="fire_station", subtype="volunteer", name="SDH Líbeznice", address={"city": "Líbeznice"})
    assert nm.describe(f) == "Volunteer fire station in Líbeznice (SDH Líbeznice)."


def test_missing_city_falls_back_to_coordinates():
    f = make_facility(kind="fire_station", subtype="professional", name="HZS", address={}, point=(14.4203, 50.0801))
    assert nm.describe(f) == "Professional fire station in 50.080, 14.420 (HZS)."


def test_name_en_preferred_in_parentheses():
    f = make_facility(kind="police", subtype="state", name="Policie", name_en="Police", address={"city": "X"})
    assert nm.describe(f) == "State police station in X (Police)."


def test_idempotent_and_max_length():
    f = make_facility(name="N" * 200, subtype="general", emergency=True, helipad=True, beds=1000,
                      specialities=["cardiology", "ent", "surgery", "trauma", "urology", "oncology"], speciality_source="osm")
    assert nm.describe(f) == nm.describe(f)
    assert len(nm.describe(f)) <= 260


def test_normalise_element_sets_description():
    el = {"type": "node", "id": 5, "lat": 50.0, "lon": 14.0, "tags": {"amenity": "police", "name": "Městská policie X", "addr:city": "X"}}
    assert nm.normalise_element(el, "police", retrieved_at=T).description == "Municipal police station in X (Městská policie X)."
