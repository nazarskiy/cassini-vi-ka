import copy
from datetime import UTC, datetime

import pytest

from seclayer.hazards.effis import fetch_effis, parse_effis
from seclayer.hazards.http import HttpError

from .fakes import EFFIS_HOST, NOW, FakeTransport, load_bytes, load_json, make_http


def by_id(records):
    return {r.hazard.id: r for r in records}


def test_parse_month_fixture_fields():
    recs = by_id(parse_effis(load_json("effis_month.json"), now=NOW))
    assert len(recs) == 6  # 7 features, one without FIREDATE
    r = recs["effis-ba-871176"]
    h = r.hazard
    assert (h.kind, h.status, h.country, h.severity, h.area_ha) == ("burnt_area", "recent", "PT", "high", 1327.0)
    assert h.name == "Burnt area, Maceira, Beiras e Serra da Estrela"
    assert h.observed_at == datetime(2026, 11, 3, 1, 21, tzinfo=UTC)
    assert h.updated_at == datetime(2026, 11, 3, 8, 36, 50, tzinfo=UTC)
    assert r.ref_at == h.observed_at and r.is_current is True
    assert h.source.name == "EFFIS" and h.source.url == "https://effis.jrc.ec.europa.eu"
    assert h.geometry["type"] == "Polygon" and h.bbox[0] <= h.point[0] <= h.bbox[2]
    assert recs["effis-ba-871316"].hazard.geometry["type"] == "MultiPolygon"
    assert recs["effis-ba-871372"].hazard.country == "GR"
    assert recs["effis-ba-871370"].hazard.country == "GB"
    zero = recs["effis-ba-871227"].hazard
    assert zero.area_ha == 0.0 and zero.severity == "low"
    assert recs["effis-ba-871278"].hazard.country == "DZ"  # North Africa rows are kept


def test_name_omits_na_and_falls_back():
    p = load_json("effis_month.json")
    f = copy.deepcopy(p["features"][0])
    f["properties"].update(id="1", COMMUNE="N.A.", PROVINCE="Faro")
    g = copy.deepcopy(p["features"][0])
    g["properties"].update(id="2", COMMUNE="", PROVINCE="N.A.", COUNTRY="PT")
    recs = by_id(parse_effis({"features": [f, g]}, now=NOW))
    assert recs["effis-ba-1"].hazard.name == "Burnt area, Faro"
    assert recs["effis-ba-2"].hazard.name == "Burnt area (PT)"


def test_skips_missing_firedate_and_bad_geometry():
    p = load_json("effis_month.json")
    base = p["features"][0]
    point = copy.deepcopy(base)
    point["properties"]["id"] = "p1"
    point["geometry"] = {"type": "Point", "coordinates": [1, 2]}
    nogeom = copy.deepcopy(base)
    nogeom["properties"]["id"] = "p2"
    nogeom["geometry"] = None
    badate = copy.deepcopy(base)
    badate["properties"].update(id="p3", FIREDATE="not a date")
    dup = copy.deepcopy(base)  # same id as the first feature
    p["features"] += [point, nogeom, badate, dup]
    ids = {r.hazard.id for r in parse_effis(p, now=NOW)}
    assert ids == {f"effis-ba-{i}" for i in ("871176", "871316", "871372", "871370", "871227", "871278")}


def test_request_params_bbox_lat_lon_order():
    t = FakeTransport().add(EFFIS_HOST, load_bytes("effis_month.json"))
    recs = fetch_effis(make_http(t), now=NOW)
    assert len(recs) == 6
    (url, params), = t.calls
    assert url.startswith("https://maps.effis.emergency.copernicus.eu/effis")
    assert params["bbox"] == "34,-25,72,45,urn:ogc:def:crs:EPSG::4326"
    assert params["outputFormat"] == "application/json; subtype=geojson"
    assert params["typeNames"] == "ms:modis.ba.poly.month"
    assert params["version"] == "2.0.0" and params["request"] == "GetFeature" and params["service"] == "WFS"


def test_empty_feature_collection():
    t = FakeTransport().add(EFFIS_HOST, load_bytes("effis_empty.json"))
    assert fetch_effis(make_http(t), now=NOW) == []


def test_exception_report_body_is_failure():
    t = FakeTransport().add(EFFIS_HOST, (200, load_bytes("effis_exception.xml")))
    with pytest.raises(HttpError):
        fetch_effis(make_http(t), now=NOW)
    assert len(t.calls) == 3  # retried
