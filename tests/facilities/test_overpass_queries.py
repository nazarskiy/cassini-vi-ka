from seclayer.facilities import overpass as op

HOSP_CZ = """[out:json][timeout:180];
area["ISO3166-1"="CZ"][admin_level=2]->.a;
(
  nwr["amenity"="hospital"](area.a);
);
out tags center;
"""

POLICE_RING = """[out:json][timeout:180];
(
  nwr["amenity"="police"](around:50000,50.10080,14.26320);
);
out tags center;
"""


def test_area_query_exact_text_hospital_cz():
    assert op.kind_query_area("CZ", "hospital") == HOSP_CZ


def test_around_query_exact_text_police():
    assert op.kind_query_around(50.1008, 14.2632, 50000, "police") == POLICE_RING


def test_fire_station_selector():
    assert 'nwr["amenity"="fire_station"](area.a);' in op.kind_query_area("CZ", "fire_station")


def test_helipad_queries_include_landing_site():
    a = op.helipad_query_area("CZ")
    r = op.helipad_query_around(55.6181, 12.6561, 50000)
    for q in (a, r):
        assert 'nwr["aeroway"="helipad"]' in q and 'nwr["emergency"="landing_site"]' in q
    assert "(area.a)" in a and "(around:50000,55.61810,12.65610)" in r


def test_all_queries_end_with_out_tags_center():
    qs = [op.kind_query_area("CZ", k) for k in ("hospital", "police", "fire_station")]
    qs += [op.kind_query_around(1.0, 2.0, 1000, k) for k in ("hospital", "police", "fire_station")]
    qs += [op.helipad_query_area("CZ"), op.helipad_query_around(50.0, 14.0, 1000)]
    for q in qs:
        assert q.startswith("[out:json][timeout:180];\n")
        assert q.endswith("out tags center;\n")


def test_mirror_order_mail_ru_first():
    assert op.MIRRORS[0].startswith("https://maps.mail.ru/")
    assert op.MIRRORS[1] == "https://overpass-api.de/api/interpreter"
    assert len(op.MIRRORS) == 4
