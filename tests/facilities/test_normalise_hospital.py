import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from seclayer.facilities import normalise as nm

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
FIX = Path(__file__).parents[1] / "fixtures" / "facilities"


def hosp(tags, lat=50.08, lon=14.42, helipads=None, type="node", id=1):
    el = {"type": type, "id": id, "tags": {"amenity": "hospital", **tags}}
    if type == "node":
        el.update(lat=lat, lon=lon)
    else:
        el["center"] = {"lat": lat, "lon": lon}
    return nm.normalise_element(el, "hospital", retrieved_at=T, helipads=helipads)


def sub(name, **extra):
    return hosp({"name": name, **extra}).subtype


@pytest.mark.parametrize(
    "name,want",
    [
        ("Fakultní nemocnice v Motole", "university"),
        ("Psychiatrická nemocnice Bohnice", "psychiatric"),
        ("Dětská nemocnice", "children"),
        ("Fakultní dětská nemocnice", "children"),
        ("Léčebna dlouhodobě nemocných Praha", "rehabilitation"),
        ("Rehabilitační ústav Kladruby", "rehabilitation"),
        ("Nemocnice Na Bulovce", "general"),
        ("Nemocnice Třebíč", "general"),
        ("Ostrovská nemocnice", "general"),
        ("Onkologické centrum", "specialised"),
        ("Ortopedická klinika", "specialised"),
        ("Oční klinika", "specialised"),
        ("Fakultní nemocnice Brno", "university"),
        ("FN u sv. Anny", "university"),
        ("Revmatologický ústav", "specialised"),
        ("LDN", "other"),
        ("Zdravotní středisko", "other"),
        ("Lázně Luhačovice", "rehabilitation"),
        ("Spa Resort", "rehabilitation"),
        ("Hospital Dresden", "general"),
    ],
)
def test_subtype_by_name(name, want):
    assert sub(name) == want


def test_university_beats_leccebna_in_official_name():
    assert sub("Fakultní nemocnice Brno", official_name="Léčebna dlouhodobě nemocných") == "university"


def test_nemocnice_never_infers_ophthalmology_or_specialised():
    f = hosp({"name": "Nemocnice Třebíč"})
    assert f.subtype == "general" and f.specialities is None


def test_poliklinika_needs_healthcare_hospital_tag():
    assert sub("Poliklinika Praha", healthcare="hospital") == "general"
    assert sub("Poliklinika Praha") == "other"


def test_emergency_yes_makes_general():
    assert sub("Zdravotní středisko", emergency="yes") == "general"


def test_tag_override_psychiatry_only():
    assert sub("Nemocnice Třebíč", **{"healthcare:speciality": "psychiatry"}) == "psychiatric"
    assert sub("Nemocnice X", **{"healthcare:speciality": "child_psychiatry"}) == "psychiatric"
    assert sub("Nemocnice X", **{"healthcare:speciality": "paediatrics"}) == "children"
    assert sub("Nemocnice X", **{"healthcare:speciality": "rehabilitation"}) == "rehabilitation"
    assert sub("Nemocnice X", **{"healthcare:speciality": "psychiatry;surgery"}) == "general"


# ---- specialities from OSM tags

def test_speciality_osm_plastic_surgery():
    f = hosp({"name": "AMEM klinika", "healthcare:speciality": "plastic_surgery;estetická_medicína"})
    assert f.specialities == ["plastic_surgery"] and f.speciality_source == "osm"


def test_speciality_osm_long_string_sorted_deterministic():
    raw = "dermatology;dermatovenereology;emergency;diagnostic_radiology;gastroenterology;infectious_diseases;internal;intensive;occupational;palliative;plastic_surgery;radiology;"
    f = hosp({"name": "FNKV", "healthcare:speciality": raw})
    assert f.specialities == sorted(f.specialities)
    assert set(f.specialities) == {"dermatology", "emergency", "gastroenterology", "infectious_diseases", "intensive_care",
                                   "internal_medicine", "palliative_care", "plastic_surgery", "radiology"}
    assert f.speciality_source == "osm"


def test_speciality_osm_mapping_cardiology_psychology_internal():
    f = hosp({"name": "X", "healthcare:speciality": "cardiology;psychology;internal"})
    assert f.specialities == ["cardiology", "internal_medicine", "psychiatry"]


def test_speciality_osm_child_psychiatry_adds_paediatrics():
    assert nm.map_osm_specialities("child_psychiatry") == ["paediatrics", "psychiatry"]


def test_speciality_osm_all_unknown_treated_absent_and_inference_runs():
    f = hosp({"name": "Onkologické centrum", "healthcare:speciality": "foo;general;bar"})
    assert f.specialities == ["oncology"] and f.speciality_source == "inferred_from_name"


def test_tag_present_blocks_inference():
    f = hosp({"name": "Onkologické centrum", "healthcare:speciality": "surgery"})
    assert f.specialities == ["surgery"] and f.speciality_source == "osm"


# ---- inferred specialities

@pytest.mark.parametrize(
    "name,want",
    [
        ("Onkologie", ["oncology"]),
        ("Kardiocentrum", ["cardiology"]),
        ("Ortopedická klinika", ["orthopaedics"]),
        ("Oční klinika", ["ophthalmology"]),
        ("Dětská", ["paediatrics"]),
        ("Porodnice Obilní trh", ["obstetrics_gynaecology"]),
        ("Léčebna dlouhodobě nemocných Praha", ["long_term_care"]),
        ("LDN", ["long_term_care"]),
        ("Revmatologický ústav", ["rheumatology"]),
        ("IKEM", ["cardiology"]),
        ("ORL klinika", ["ent"]),
        ("Plicní oddělení", ["pulmonology"]),
    ],
)
def test_speciality_inferred(name, want):
    f = hosp({"name": name})
    assert f.specialities == want and f.speciality_source == "inferred_from_name"


def test_word_boundary_cases_no_false_ent_or_orl():
    for name in ("Ostrovská nemocnice", "Nemocnice Orlová", "Klientská nemocnice", "Nemocnice Třebíč", "Nemocnice Na Bulovce"):
        assert hosp({"name": name}).specialities is None, name


def test_no_keywords_gives_none_none():
    f = hosp({"name": "Nemocnice Na Bulovce"})
    assert (f.specialities, f.speciality_source) == (None, None)


# ---- curated overrides

def test_override_homolka_beats_keywords():
    f = hosp({"name": "Nemocnice Na Homolce"})
    assert f.subtype == "specialised" and f.specialities == ["cardiology", "neurosurgery"]
    assert f.speciality_source == "inferred_from_name"


def test_override_ikem_full_name():
    f = hosp({"name": "Institut klinické a experimentální medicíny"})
    assert f.subtype == "specialised" and f.specialities == ["cardiology"]


def test_override_fn_u_sv_anny_v_brne():
    f = hosp({"name": "FN u sv. Anny v Brně"})
    assert f.subtype == "university" and f.specialities is None


def test_override_ustav_pro_peci_o_matku_a_dite():
    f = hosp({"name": "Ústav pro péči o matku a dítě"})
    assert f.subtype == "specialised" and f.specialities == ["neonatology", "obstetrics_gynaecology"]


def test_override_not_applied_when_speciality_tag_present():
    f = hosp({"name": "IKEM", "healthcare:speciality": "surgery"})
    assert f.specialities == ["surgery"] and f.speciality_source == "osm"


def test_override_table_size():
    assert len(nm.HOSPITAL_OVERRIDES) <= 15


# ---- emergency / beds

def test_emergency_yes_no_absent():
    assert hosp({"name": "A", "emergency": "yes"}).emergency is True
    assert hosp({"name": "A", "emergency": "no"}).emergency is False
    assert hosp({"name": "A"}).emergency is None


def test_emergency_inferred_from_speciality_tag():
    assert hosp({"name": "A", "healthcare:speciality": "emergency;surgery"}).emergency is True
    assert hosp({"name": "A", "emergency": "no", "healthcare:speciality": "emergency"}).emergency is False


@pytest.mark.parametrize("raw,want", [("2 200", 2200), ("1200;", 1200), ("approx 300", None), ("0", None), ("99999", None), ("350", 350), ("", None)])
def test_beds_parsing(raw, want):
    assert hosp({"name": "A", "beds": raw}).beds == want


# ---- helipad

def _pads(*pts):
    return nm.HelipadIndex(pts)


def test_helipad_within_300m_true():
    # about 120 m north
    f = hosp({"name": "A"}, lat=50.0755, lon=14.3280, helipads=_pads((14.3280, 50.0766)))
    assert f.helipad is True


def test_helipad_at_400m_false():
    f = hosp({"name": "A"}, lat=50.0755, lon=14.3280, helipads=_pads((14.3280, 50.0755 + 0.0036)))
    assert f.helipad is False


def test_helipad_none_when_part_missing():
    assert hosp({"name": "A"}, helipads=None).helipad is None


def test_helipad_tag_on_hospital_itself():
    assert hosp({"name": "A", "helipad": "yes"}, helipads=None).helipad is True
    assert hosp({"name": "A", "emergency:helipad": "yes"}, helipads=_pads()).helipad is True


def test_helipad_index_from_fixture_elements():
    els = json.loads((FIX / "helipads_sample.json").read_text())["elements"]
    idx = nm.HelipadIndex.from_elements(els)
    assert len(idx) == 3 and idx.near(14.3280, 50.0755)


# ---- real fixture names

def _fixture():
    els = json.loads((FIX / "cz_hospitals_sample.json").read_text())["elements"]
    return {e["tags"].get("name"): nm.normalise_element(e, "hospital", retrieved_at=T) for e in els if "name" in e["tags"]}


def test_real_czech_names():
    f = _fixture()
    assert f["Fakultní Nemocnice Motol a Homolka"].subtype == "university"
    assert f["Psychiatrická nemocnice Bohnice"].subtype == "psychiatric"
    assert f["Thomayerova nemocnice"].subtype == "general"
    assert f["FN u sv. Anny"].subtype == "university"
    ikem = f["IKEM"]
    assert ikem.subtype == "specialised" and "cardiology" in ikem.specialities
    ldn = f["LDN"]
    assert ldn.subtype == "other" and ldn.specialities == ["long_term_care"]
    assert f["Revmatologický ústav"].subtype == "specialised" and f["Revmatologický ústav"].specialities == ["rheumatology"]
    # hand-built elements (not in the trimmed fixture)
    assert hosp({"name": "Nemocnice Na Homolce"}).specialities == ["cardiology", "neurosurgery"]
    assert hosp({"name": "Nemocnice Na Bulovce"}).subtype == "general"
    assert hosp({"name": "Nemocnice Třebíč"}).subtype == "general"


def test_fixture_data_examples():
    f = _fixture()["Ústav leteckého zdravotnictví Praha"]
    assert f.id == "osm-node-296788406" and f.name_en == "Institute of Aviation Medicine" and f.country == "CZ"
    assert f.subtype == "other" and f.specialities is None and f.emergency is None
    assert f.description == "Hospital in Praha 6 (Institute of Aviation Medicine)."


def test_motol_example_with_helipad():
    el = {"type": "way", "id": 123, "center": {"lat": 50.0755, "lon": 14.3280},
          "tags": {"amenity": "hospital", "name": "Fakultní nemocnice v Motole", "name:en": "Motol University Hospital",
                   "emergency": "yes", "beds": "2 200", "addr:city": "Praha 5"}}
    pads = nm.HelipadIndex([(14.3280, 50.0766)])
    f = nm.normalise_element(el, "hospital", retrieved_at=T, helipads=pads)
    assert (f.subtype, f.emergency, f.beds, f.helipad) == ("university", True, 2200, True)
    assert f.description == "University hospital in Praha 5 (Motol University Hospital). Emergency department; helipad on site; 2200 beds."
