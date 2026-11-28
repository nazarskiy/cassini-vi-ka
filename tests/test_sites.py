import json
import os
import re
import threading
from datetime import UTC, datetime
from importlib import resources

import h3
import pytest

from seclayer import sites
from seclayer.airfields import MONITORED, Airfield
from seclayer.config import Settings
from seclayer.sites import (
    CapReached,
    SiteExists,
    SiteNotFound,
    SiteRegistry,
    SitesFileCorrupt,
    load_airfield_catalog,
    load_port_catalog,
    lookup_airfield,
    search_airfields,
    search_ports,
)

NOW = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
PORT_ORDER = ["FIHEL", "FIVUO", "FIKTK", "FIHMN", "FISKV", "EETLL", "EEMUG", "EESLM"]
COUNTRIES = set("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH".split())


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "sites.json"


def make(path, **kw):
    return SiteRegistry(path, now=lambda: NOW, **kw)


def test_seed_on_first_start(path):
    r = make(path)
    assert [a.icao for a in r.list_airfields()] == list(MONITORED)
    assert all(a.source == "seed" and a.radius_nm == 40 and a.added_at == NOW for a in r.list_airfields())
    assert [p.locode for p in r.list_ports()] == PORT_ORDER
    assert all(p.radius_nm == 12 and p.source == "seed" for p in r.list_ports())
    assert json.loads(path.read_text())["version"] == 1
    assert r.revision == 0 and not r.corrupt
    assert json.loads(path.read_text())["airfields"][0]["added_at"] == "2026-11-28T14:00:00Z"


def test_persistence_round_trip(path):
    r = make(path)
    r.add_airfield("EFHK")
    r.add_port("FIKOK", name="Kokkola", point=(23.0, 63.85), radius_nm=10)
    r2 = make(path)
    assert r2.list_airfields() == r.list_airfields()
    assert r2.list_ports() == r.list_ports()
    assert len(r2.list_airfields()) == 8 and len(r2.list_ports()) == 9
    assert r2.revision == 0


def test_revision_bumps_on_add_and_remove_only(path):
    r = make(path)
    r.add_airfield("EFHK")
    assert r.revision == 1
    with pytest.raises(SiteExists):
        r.add_airfield("EFHK")
    assert r.revision == 1
    r.remove_airfield("EFHK")
    assert r.revision == 2
    with pytest.raises(SiteNotFound):
        r.remove_airfield("EFHK")
    assert r.revision == 2


def test_cap_airfields_and_ports(path):
    r = make(path, max_airfields=8, max_ports=9)
    r.add_airfield("EFHK")
    with pytest.raises(CapReached):
        r.add_airfield("EETN")
    r.remove_airfield("EFHK")
    r.add_airfield("EETN")
    r.add_port("FITKU")
    with pytest.raises(CapReached):
        r.add_port("FINLI")
    r.remove_port("FITKU")
    r.add_port("FINLI")


def test_error_precedence(path):
    r = make(path, max_airfields=7)
    with pytest.raises(SiteExists):  # exists wins over cap and radius
        r.add_airfield("EKCH", radius_nm=500)
    with pytest.raises(SiteNotFound):  # not in catalog wins over cap
        r.add_airfield("ZZZZ")
    with pytest.raises(ValueError, match="invalid_radius"):
        r.add_airfield("EFHK", radius_nm=500)
    with pytest.raises(ValueError, match="name_required"):
        r.add_airfield("ZZZZ", point=(1.0, 2.0))
    with pytest.raises(CapReached):
        r.add_airfield("EFHK")


def test_add_airfield_catalog_vs_custom(path):
    r = make(path)
    a = r.add_airfield("efhk")
    assert (a.icao, a.source, a.name, a.radius_nm) == ("EFHK", "catalog", "Helsinki Vantaa Airport", 40.0)
    assert (a.lon, a.lat) == (24.9633, 60.3184)
    r.remove_airfield("EFHK")
    c = r.add_airfield("EFHK", name="My Helsinki", point=(25.0, 60.0), radius_nm=10)
    assert (c.source, c.name, c.lon, c.lat) == ("custom", "My Helsinki", 25.0, 60.0)
    with pytest.raises(ValueError, match="name_required"):
        r.add_airfield("QQQQ", point=(1.0, 2.0))
    o = r.add_airfield("EETN", name="Tallinn X", radius_nm=20)
    assert o.source == "catalog" and o.name == "Tallinn X" and o.radius_nm == 20
    r.remove_airfield("EKCH")  # a removed seed airfield can be re-added without a point
    assert r.add_airfield("EKCH").source == "catalog"


@pytest.mark.parametrize("radius,ok", [(5, True), (100, True), (4.9, False), (100.1, False), (float("nan"), False)])
def test_airfield_radius_bounds(path, radius, ok):
    r = make(path)
    if ok:
        assert r.add_airfield("EFHK", radius_nm=radius).radius_nm == radius
    else:
        with pytest.raises(ValueError, match="invalid_radius"):
            r.add_airfield("EFHK", radius_nm=radius)


@pytest.mark.parametrize("radius,ok", [(1, True), (60, True), (0.9, False), (60.1, False)])
def test_port_radius_bounds(path, radius, ok):
    r = make(path)
    if ok:
        assert r.add_port("FITKU", radius_nm=radius).radius_nm == radius
    else:
        with pytest.raises(ValueError, match="invalid_radius"):
            r.add_port("FITKU", radius_nm=radius)


def test_h3_is_res7_and_matches_point(path):
    r = make(path)
    a = r.add_airfield("EFHK")
    assert h3.get_resolution(a.h3) == 7 and a.h3 == h3.latlng_to_cell(a.lat, a.lon, 7)
    p = r.add_port("FIKOK", name="Kokkola", point=(23.0, 63.85))
    assert p.h3 == h3.latlng_to_cell(63.85, 23.0, 7) and p.radius_nm == 12.0
    assert all(h3.get_resolution(x.h3) == 7 for x in r.list_ports())


def test_remove_unknown_raises_and_seed_removal(path):
    r = make(path)
    with pytest.raises(SiteNotFound):
        r.remove_port("NOOSL")
    r.remove_airfield("ekch")
    assert r.get_airfield("EKCH") is None and len(r.list_airfields()) == 6


def test_atomic_write_keeps_bak(path, monkeypatch):
    r = make(path)
    first = path.read_text()
    r.add_airfield("EFHK")
    assert (path.parent / "sites.json.bak").read_text() == first
    assert not (path.parent / "sites.json.tmp").exists()
    before = path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        r.add_airfield("EETN")
    assert r.revision == 1 and r.get_airfield("EETN") is None
    assert path.read_bytes() == before
    assert not (path.parent / "sites.json.tmp").exists()


def _bad_variants(valid: dict):
    v = json.loads(json.dumps(valid))
    del v["airfields"][0]["h3"]
    yield "missing_h3", json.dumps(v)
    yield "garbage", "{not json"
    yield "v2", json.dumps({**valid, "version": 2})
    v = json.loads(json.dumps(valid))
    v["airfields"].append(v["airfields"][0])
    yield "duplicate", json.dumps(v)
    v = json.loads(json.dumps(valid))
    v["ports"][0]["added_at"] = "2026-11-28T14:00:00"
    yield "naive_time", json.dumps(v)
    v = json.loads(json.dumps(valid))
    v["airfields"][0]["radius_nm"] = 500
    yield "radius", json.dumps(v)
    v = json.loads(json.dumps(valid))
    del v["ports"]
    yield "no_ports", json.dumps(v)


def test_corrupt_file(path):
    make(path)
    valid = json.loads(path.read_text())
    for label, text in _bad_variants(valid):
        path.write_text(text)
        r = make(path)
        assert r.corrupt is True, label
        assert path.read_text() == text, label
        assert (path.parent / "sites.json.corrupt").read_text() == text
        assert [a.icao for a in r.list_airfields()] == list(MONITORED)
        for call in (lambda: r.add_airfield("EFHK"), lambda: r.add_port("FITKU"),
                     lambda: r.remove_airfield("EKCH"), lambda: r.remove_port("FIHEL")):
            with pytest.raises(SitesFileCorrupt):
                call()
        assert path.read_text() == text


def test_empty_lists_and_extra_keys_accepted(path):
    make(path)
    d = json.loads(path.read_text())
    d["airfields"], d["ports"] = [], []
    path.write_text(json.dumps(d))
    r = make(path)
    assert not r.corrupt and r.list_airfields() == [] and r.list_ports() == []


def test_thread_safety(path):
    r = make(path)
    ids = ["EFHK", "EETN", "EFOU", "EFTU", "ESSA", "ESGG", "EGLL", "LFPG"]
    cat = load_airfield_catalog()
    ids = [i for i in ids if i in cat][:8]
    assert len(ids) == 8
    errors = []

    def go(i):
        try:
            r.add_airfield(i)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(r.list_airfields()) == 15 and r.revision == 8
    assert {a.icao for a in make(path).list_airfields()} >= set(ids)


def test_same_airfield_concurrently_one_wins(path):
    r = make(path)
    results = []

    def go():
        try:
            r.add_airfield("EFHK")
            results.append("ok")
        except SiteExists:
            results.append("exists")

    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["exists"] * 5 + ["ok"]


def test_airfield_catalog_loading_and_search():
    cat = load_airfield_catalog()
    assert 700 <= len(cat) <= 900
    assert {"EKCH", "EFHK", "EETN", *MONITORED} <= set(cat)
    for c in cat.values():
        assert re.fullmatch(r"[A-Z]{4}", c.icao) and c.country in COUNTRIES
        assert 27 <= c.lat <= 80 and -32 <= c.lon <= 45
    res = search_airfields("EF", None, limit=500)
    codes = [c.icao for c in res]
    assert "EFHK" in codes
    first_non_prefix = next((i for i, c in enumerate(res) if not c.icao.startswith("EF")), len(res))
    assert all(c.icao.startswith("EF") for c in res[:first_non_prefix])
    assert not any(c.icao.startswith("EF") for c in res[first_non_prefix:])
    assert first_non_prefix > 0
    assert "EFHK" in [c.icao for c in search_airfields("helsinki", None)]
    assert "EFHK" in [c.icao for c in search_airfields("HELSINKI", None)]
    assert {c.country for c in search_airfields("a", "fi", 100)} == {"FI"}
    assert len(search_airfields(None, None, limit=3)) == 3
    assert search_airfields("zzzzqqqq", None) == []


def test_port_catalog():
    cat = load_port_catalog()
    assert list(cat)[:17] == ["FIHEL", "FIVUO", "FIKTK", "FIHMN", "FISKV", "FITKU", "FINLI", "FIHKO", "FIRAU", "FIPOR",
                              "FIOUL", "FIMHQ", "EETLL", "EEMUG", "EEPLA", "EESLM", "SESTO"]
    assert set(PORT_ORDER) <= set(cat)
    for c in (c for c in cat.values() if c.country != "PT"):
        assert c.radius_nm == 12 and 59.0 <= c.lat <= 65.5 and 18.0 <= c.lon <= 28.0
    assert "EETLL" in [c.locode for c in search_ports("tal", None)]
    assert len(search_ports(None, "EE", 50)) == 4


def test_lookup_airfield():
    assert lookup_airfield("ekch") is MONITORED["EKCH"]
    a = lookup_airfield(" EFHK ")
    assert isinstance(a, Airfield) and h3.get_resolution(a.h3) == 7 and a.elev_ft == 179
    assert lookup_airfield("ZZZZ") is None and lookup_airfield("") is None


def test_as_airfield_elevation_fallback(path):
    r = make(path)
    assert r.get_airfield("EKCH").as_airfield().elev_ft == 17
    c = r.add_airfield("ZZZZ", name="Nowhere", point=(1.0, 2.0))
    assert c.as_airfield().elev_ft == 0


def test_catalog_resource_in_package():
    root = resources.files("seclayer.catalogs")
    for n in ("airfields_catalog.csv", "ports_catalog.csv"):
        assert (root / n).is_file()


def test_settings_caps_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith("SECLAYER_"):
            monkeypatch.delenv(k)
    s = Settings(_env_file=None)
    assert (s.max_airfields, s.max_ports) == (25, 50)
    monkeypatch.setenv("SECLAYER_MAX_AIRFIELDS", "7")
    assert Settings(_env_file=None).max_airfields == 7
    monkeypatch.setenv("SECLAYER_MAX_AIRFIELDS", "0")
    with pytest.raises(Exception):
        Settings(_env_file=None)


def test_from_settings_path(tmp_path):
    r = SiteRegistry.from_settings(Settings(_env_file=None, data_dir=tmp_path, max_airfields=9))
    assert r.path == tmp_path / "sites.json" and r.max_airfields == 9 and sites.SITES_VERSION == 1
