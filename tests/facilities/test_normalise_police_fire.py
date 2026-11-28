import json
from datetime import UTC, datetime
from pathlib import Path

from seclayer.facilities import normalise as nm

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
FIX = Path(__file__).parents[1] / "fixtures" / "facilities"


def mk(kind, tags, lat=50.08, lon=14.42):
    amenity = "police" if kind == "police" else "fire_station"
    el = {"type": "node", "id": 1, "lat": lat, "lon": lon, "tags": {"amenity": amenity, **tags}}
    return nm.normalise_element(el, kind, retrieved_at=T)


def police(tags, **kw):
    return mk("police", tags, **kw)


def fire(tags, **kw):
    return mk("fire_station", tags, **kw)


def test_police_pcr_obvodni_oddeleni_state():
    assert police({"name": "Policie České republiky, Obvodní oddělení Praha 6"}).subtype == "state"
    assert police({"name": "Obvodní oddělení Hradec Králové 2"}).subtype == "state"
    assert police({"name": "Policie ČR - místní oddělení Letná"}).subtype == "state"
    assert police({"name": "PČR Bílina"}).subtype == "state"


def test_police_operator_policie_cr_state():
    assert police({"name": "Služebna", "operator": "Policie České republiky"}).subtype == "state"
    assert police({"name": "Služebna X", "operator": "Policie", "operator:type": "government"}).subtype == "state"
    assert police({"name": "Policie Brno"}).subtype == "state"


def test_police_municipal():
    assert police({"name": "Městská policie Brno"}).subtype == "municipal"
    assert police({"name": "Obecní policie Líbeznice"}).subtype == "municipal"
    assert police({"name": "x", "operator": "Stadtpolizei Zürich"}).subtype == "municipal"
    assert police({"name": "MP Moravské Budějovice"}).subtype == "municipal"


def test_police_border():
    assert police({"name": "Cizinecká policie Cheb"}).subtype == "border"
    assert police({"name": "Hraniční přechod", "police": "border_control"}).subtype == "border"
    assert police({"name": "Grenzpolizei"}).subtype == "border"


def test_police_unknown_operator_other():
    assert police({"name": "Služebna Foo", "operator": "Neznámý provozovatel"}).subtype == "other"
    assert police({"amenity": "police"}).subtype == "other"


def test_police_generic_polizei_style_state():
    f = police({"name": "Polizeirevier Dresden-Mitte", "operator": "Polizei Sachsen"}, lat=51.05, lon=13.74)
    assert f.subtype == "state" and f.country is None
    assert police({"name": "X", "operator": "Gendarmerie nationale"}, lat=48.0, lon=2.0).subtype == "state"
    assert police({"name": "X", "operator": "Polizei", "operator:type": "private"}).subtype == "other"


def test_police_substring_traps_do_not_match():
    assert police({"name": "Nepolitická služebna"}).subtype == "other"  # "politi" is exact-token only
    assert police({"name": "Polisen Foo"}).subtype == "other"  # prefix of exact "polis" must not match
    assert police({"name": "Impolizeit"}).subtype == "other"


def test_fire_professional_hzs():
    assert fire({"name": "Hasičský záchranný sbor hl. m. Prahy, stanice Řepy", "operator": "HZS hl. m. Prahy"}).subtype == "professional"
    assert fire({"name": "HZS Kraje stanice 5"}).subtype == "professional"
    assert fire({"name": "Berufsfeuerwehr Dresden-Altstadt"}, lat=51.045, lon=13.75).subtype == "professional"
    assert fire({"name": "X", "fire_station:type": "professional"}).subtype == "professional"


def test_fire_company_beats_professional():
    f = fire({"name": "HZS podniku Škoda Auto", "operator": "Škoda Auto a.s."})
    assert f.subtype == "company"
    assert fire({"name": "Werkfeuerwehr BASF"}).subtype == "company"
    assert fire({"name": "Hasičský záchranný sbor podniku Z"}).subtype == "company"
    assert fire({"name": "Hasiči Továrna", "operator:type": "private"}).subtype == "company"


def test_fire_volunteer():
    assert fire({"name": "SDH Líbeznice"}).subtype == "volunteer"
    assert fire({"name": "Sbor dobrovolných hasičů Hrušky"}).subtype == "volunteer"
    assert fire({"name": "Hasičská zbrojnice Jinonice"}).subtype == "volunteer"
    assert fire({"name": "Freiwillige Feuerwehr Foo"}).subtype == "volunteer"


def test_fire_zbrojnice_with_hzs_operator_is_professional():
    assert fire({"name": "Hasičská zbrojnice Jinonice", "operator": "HZS Praha"}).subtype == "professional"


def test_fire_no_signals_other():
    assert fire({"name": "Požární stanice"}).subtype == "other"
    assert fire({"amenity": "fire_station"}).subtype == "other"


def test_hospital_only_fields_none_on_police_and_fire():
    for f in (police({"name": "Policie ČR"}), fire({"name": "SDH X"})):
        assert (f.specialities, f.speciality_source, f.emergency, f.beds, f.helipad) == (None,) * 5
        d = f.model_dump(mode="json")
        assert all(k in d and d[k] is None for k in ("specialities", "speciality_source", "emergency", "beds", "helipad"))


def test_fixtures_subtypes():
    def run(name, kind):
        els = json.loads((FIX / name).read_text())["elements"]
        return {e["tags"].get("name"): nm.normalise_element(e, kind, retrieved_at=T) for e in els}

    p = run("cz_police_sample.json", "police")
    assert p["Městská policie Brno"].subtype == "municipal"
    assert p["Cizinecká policie Cheb"].subtype == "border"
    assert p["Hraniční přechod Náchod"].subtype == "border"
    assert p["Kasárna"] is None and p["Parkoviště odtažených vozidel"] is None
    assert p["Policie České republiky, Obvodní oddělení Praha 6"].subtype == "state"
    f = run("cz_fire_sample.json", "fire_station")
    assert f["SDH Líbeznice"].subtype == "volunteer" and f["HZS podniku Škoda Auto"].subtype == "company"
    assert f["Stará hasičárna"] is None
