"""GET /v1/live/aircraft and /v1/live/vessels (T31)."""

from datetime import timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient

from seclayer.api import live_positions as lp
from seclayer.api.live_positions import clear_live_cache, nav_status_label, ship_type_category
from seclayer.ingest.ais.normalize import POSITION_SCHEMA, STATIC_SCHEMA
from seclayer.ingest.ais.writer import write_positions_atomic, write_static_atomic
from seclayer.ingest.schema import STATE_SCHEMA
from seclayer.ingest.writer import write_states_atomic
from seclayer.models import utcnow
from seclayer.watchlist.build import WATCHLIST_SCHEMA, write_watchlist
from seclayer.watchlist.vessels import VESSEL_WATCHLIST_SCHEMA, write_vessel_watchlist

AC, VS = "/v1/live/aircraft", "/v1/live/vessels"


@pytest.fixture(autouse=True)
def _clear():
    clear_live_cache()
    yield
    clear_live_cache()


def _site(app, kind, key):
    reg = app.state.site_registry
    return next(s for s in (reg.list_airfields() if kind == "air" else reg.list_ports())
                if (s.icao if kind == "air" else s.locode) == key)


def _ac(data_dir, rows):
    base = {"on_ground": False, "source": "adsb.fi"}
    full = [{**base, **r} for r in rows]
    cols = {k: [r.get(k, base.get(k)) for r in full] for k in STATE_SCHEMA}
    df = pl.DataFrame(cols, schema=STATE_SCHEMA)
    write_states_atomic(df, data_dir)


def _state(icao24, ago, lat, lon, **kw):
    return {"icao24": icao24, "t": utcnow() - timedelta(seconds=ago), "lat": lat, "lon": lon, **kw}


def _ves(data_dir, rows):
    now = utcnow()
    base = {"sog": 0.0, "cog": 0.0, "heading": 0.0, "nav_status": None, "source": "digitraffic", "retrieved_at": now}
    full = [{**base, **r, "t": now - timedelta(seconds=r.pop("ago", 10))} for r in rows]
    cols = {k: [r[k] for r in full] for k in POSITION_SCHEMA}
    write_positions_atomic(pl.DataFrame(cols, schema=POSITION_SCHEMA), data_dir)


def _static(data_dir, rows):
    base = {"imo": None, "name": None, "callsign": None, "ship_type": None, "destination": None,
            "draught_m": None, "updated_at": utcnow()}
    full = [{**base, **r} for r in rows]
    cols = {k: [r[k] for r in full] for k in STATIC_SCHEMA}
    write_static_atomic(pl.DataFrame(cols, schema=STATIC_SCHEMA), data_dir)


def _get(client, url, code=200):
    r = client.get(url)
    assert r.status_code == code, r.text
    return r.json()


def test_aircraft_latest_per_icao24(app, client, settings):
    lppt = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 60, lppt.lat, lppt.lon),
                            _state("aaaaaa", 10, lppt.lat + 0.1, lppt.lon)])
    items = _get(client, AC)["items"]
    assert len(items) == 1 and items[0]["point"] == [lppt.lon, pytest.approx(lppt.lat + 0.1)]


def test_aircraft_numbers_rounded(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon, gs_kt=168.3, track_deg=214.0,
                                   alt_baro_ft=3200, baro_rate_fpm=-768, callsign="  ")])
    it = _get(client, AC)["items"][0]
    assert it["gs_kt"] == 168.3 and it["track_deg"] == 214.0
    assert it["alt_ft"] == 3200 and isinstance(it["alt_ft"], int) and it["vrate_fpm"] == -768
    assert it["source"] == "adsb.fi" and it["callsign"] is None


def test_aircraft_max_age_filters_old(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 300, e.lat, e.lon)])
    assert _get(client, AC)["items"] == []
    assert len(_get(client, AC + "?max_age_s=600")["items"]) == 1


def test_aircraft_airfield_assignment_nearest(app, client, settings):
    e = _site(app, "air", "EKCH")
    app.state.site_registry.add_airfield("XXAA", name="Near", point=(e.lon + 0.2, e.lat), radius_nm=40)
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon + 0.15),  # nearer XXAA (0.05 deg) than EKCH
                            _state("bbbbbb", 5, 0.0, 0.0)])
    items = {i["icao24"]: i for i in _get(client, AC)["items"]}
    assert items["aaaaaa"]["airfield"] == "XXAA"
    assert items["bbbbbb"]["airfield"] is None


def test_aircraft_airfield_filter_and_unknown_404(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon), _state("bbbbbb", 5, 0.0, 0.0)])
    assert [i["icao24"] for i in _get(client, AC + "?airfield=ekch")["items"]] == ["aaaaaa"]
    body = _get(client, AC + "?airfield=ZZZZ", 404)
    assert body["detail"]["code"] == "airfield_not_found"


def test_aircraft_bbox_filter(app, client, settings):
    _ac(settings.data_dir, [_state("aaaaaa", 5, 50.0, 10.0), _state("bbbbbb", 5, 60.0, 20.0)])
    assert [i["icao24"] for i in _get(client, AC + "?bbox=9,49,11,51")["items"]] == ["aaaaaa"]


@pytest.mark.parametrize("url", [AC, VS])
def test_bbox_invalid_422(client, url):
    for bad in ("1,2,3", "a,b,c,d", "5,5,1,1"):
        r = client.get(f"{url}?bbox={bad}")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_parameter"
        assert bad not in r.text


def test_aircraft_watchlisted_flag(app, client, settings):
    e = _site(app, "air", "EKCH")
    row = {"entity_id": "e1", "registration_norm": "RA1", "registration_raw": "RA-1", "icao24": "aaaaaa",
           "icao24_source": "tar1090-db", "name": None, "operator": None, "model": None, "type_code": None,
           "programs": [], "countries": [], "ru_registration": True, "source_url": None,
           "retrieved_at": utcnow(), "synthetic": False}
    write_watchlist(pl.DataFrame([row], schema=WATCHLIST_SCHEMA), {"built_at": "x"}, settings.data_dir)
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon), _state("bbbbbb", 5, e.lat, e.lon)])
    items = {i["icao24"]: i["watchlisted"] for i in _get(client, AC)["items"]}
    assert items == {"aaaaaa": True, "bbbbbb": False}


def test_missing_watchlist_file_ok(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon)])
    assert _get(client, AC)["items"][0]["watchlisted"] is False


def test_aircraft_on_ground_alt_null(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon, on_ground=True, alt_baro_ft=100)])
    it = _get(client, AC)["items"][0]
    assert it["on_ground"] is True and it["alt_ft"] is None


def test_alt_falls_back_to_geom(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon, alt_geom_ft=4100)])
    assert _get(client, AC)["items"][0]["alt_ft"] == 4100


def test_aircraft_order_and_cap(app, client, settings):
    e = _site(app, "air", "EKCH")
    rows = [_state(f"{i:06x}", 20 + (i % 5), e.lat, e.lon) for i in range(2005)]
    _ac(settings.data_dir, rows)
    items = _get(client, AC)["items"]
    assert len(items) == 2000
    keys = [(i["seen_at"], i["icao24"]) for i in items]
    assert all(a[0] > b[0] or (a[0] == b[0] and a[1] < b[1]) for a, b in zip(keys, keys[1:], strict=False))


def test_vessels_join_static_and_labels(app, client, settings):
    p = _site(app, "port", "FIHEL")
    _ves(settings.data_dir, [
        {"mmsi": "230123000", "lat": p.lat, "lon": p.lon, "nav_status": 5, "sog": 0.1, "cog": 211.0},
        {"mmsi": "230123001", "lat": p.lat, "lon": p.lon, "source": "aisstream"},
        {"mmsi": "230123002", "lat": p.lat, "lon": p.lon, "nav_status": None},
    ])
    now = utcnow()
    _static(settings.data_dir, [
        {"mmsi": "230123000", "imo": "9399337", "name": "OLD", "ship_type": 60, "destination": "X",
         "updated_at": now - timedelta(hours=1)},
        {"mmsi": "230123000", "imo": "9399337", "name": "FINNLADY", "ship_type": 60, "destination": "FIHEL",
         "updated_at": now},
    ])
    items = {i["mmsi"]: i for i in _get(client, VS)["items"]}
    assert len(items) == 3
    a = items["230123000"]
    assert (a["imo"], a["name"], a["destination"], a["nav_status"], a["ship_type"], a["source"]) == \
        ("9399337", "FINNLADY", "FIHEL", "moored", "passenger", "digitraffic")
    assert a["cog_deg"] == 211.0 and a["sog_kn"] == 0.1
    b = items["230123001"]
    assert b["imo"] is None and b["name"] is None and b["ship_type"] is None and b["source"] == "aisstream"


def test_vessels_port_assignment_and_filter(app, client, settings):
    p = _site(app, "port", "FIHEL")
    app.state.site_registry.add_port("XXNEA", name="Near", point=(p.lon + 0.1, p.lat), radius_nm=12)
    _ves(settings.data_dir, [{"mmsi": "230000001", "lat": p.lat, "lon": p.lon + 0.08},
                             {"mmsi": "230000002", "lat": p.lat, "lon": p.lon},
                             {"mmsi": "230000003", "lat": 0.0, "lon": 0.0}])
    items = {i["mmsi"]: i["port"] for i in _get(client, VS)["items"]}
    assert items == {"230000001": "XXNEA", "230000002": "FIHEL", "230000003": None}
    assert [i["mmsi"] for i in _get(client, VS + "?port=fihel")["items"]] == ["230000002"]
    assert _get(client, VS + "?port=ZZZZZ", 404)["detail"]["code"] == "port_not_found"


def test_vessels_watchlist_risk(app, client, settings):
    p = _site(app, "port", "FIHEL")

    def wl(eid, mmsi, imo, cls):
        return {"entity_id": eid, "name": eid, "aliases": [], "imo": imo, "mmsi": mmsi, "flag": None,
                "countries": [], "risk_tags": [], "risk_class": cls, "datasets": [], "source_url": None,
                "retrieved_at": utcnow(), "synthetic": False}

    df = pl.DataFrame([wl("a", "230000001", None, "sanction"), wl("b", None, "9399337", "shadow_fleet"),
                       wl("c", "230000003", None, "shadow_fleet"), wl("d", None, "9074729", "sanction")],
                      schema=VESSEL_WATCHLIST_SCHEMA)
    write_vessel_watchlist(df, {"built_at": "x"}, settings.data_dir)
    _ves(settings.data_dir, [{"mmsi": m, "lat": p.lat, "lon": p.lon}
                             for m in ("230000001", "230000002", "230000003", "230000004")])
    _static(settings.data_dir, [{"mmsi": "230000002", "imo": "9399337"},
                                {"mmsi": "230000003", "imo": "9074729"}])
    items = {i["mmsi"]: (i["watchlisted"], i["risk"]) for i in _get(client, VS)["items"]}
    assert items == {"230000001": (True, "sanction"), "230000002": (True, "shadow_fleet"),
                     "230000003": (True, "sanction"), "230000004": (False, None)}


def test_vessels_max_age_default_600(app, client, settings):
    p = _site(app, "port", "FIHEL")
    _ves(settings.data_dir, [{"mmsi": "230000001", "lat": p.lat, "lon": p.lon, "ago": 500},
                             {"mmsi": "230000002", "lat": p.lat, "lon": p.lon, "ago": 700}])
    assert [i["mmsi"] for i in _get(client, VS)["items"]] == ["230000001"]
    assert len(_get(client, VS + "?max_age_s=900")["items"]) == 2


def test_empty_data_dir_returns_empty_200(client):
    for url in (AC, VS):
        body = _get(client, url)
        assert body["items"] == [] and "generated_at" in body


def test_no_live_runner_on_state_ok(app, client):
    assert not hasattr(app.state, "live_runner")
    assert _get(client, AC)["items"] == []


def test_response_cache(app, client, settings, monkeypatch):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon)])
    calls = []
    real = lp.scan_states
    monkeypatch.setattr(lp, "scan_states", lambda *a, **k: calls.append(1) or real(*a, **k))
    clock = [1000.0]
    monkeypatch.setattr(lp.time, "monotonic", lambda: clock[0])
    _get(client, AC)
    _get(client, AC)
    assert len(calls) == 1
    clock[0] += 6
    _get(client, AC)
    assert len(calls) == 2
    app.state.site_registry.add_airfield("XXAA", name="N", point=(0.0, 0.0))
    _get(client, AC)
    assert len(calls) == 3


def test_max_age_out_of_range_422(client):
    for url in (AC, VS):
        for v in (0, 3601):
            assert client.get(f"{url}?max_age_s={v}").status_code == 422


def test_demo_synthetic_never_listed(app, client):
    assert all(i["icao24"] != "xx" for i in _get(client, AC)["items"])
    assert all(i["mmsi"] != "999000001" for i in _get(client, VS)["items"])


def test_requires_api_key(anon, client, build_app, settings):
    for url in (AC, VS):
        assert anon.get(url).status_code == 401
        unconfigured = build_app(settings.model_copy(update={"api_key": None}))
        assert TestClient(unconfigured, headers={"X-API-Key": "x"}).get(url).status_code == 503


def test_unknown_param_422(client):
    for url in (AC, VS):
        r = client.get(url + "?foo=1")
        assert r.status_code == 422 and "unknown_parameter" in r.text


def test_nav_status_ship_type_maps():
    assert [nav_status_label(c) for c in (0, 1, 5, 9, 10, 11, 12, 13, 14, 15, None)] == [
        "under_way_engine", "at_anchor", "moored", "reserved", "reserved", "towing_astern",
        "pushing_or_towing_alongside", "reserved", "ais_sart", None, None]
    cases = {30: "fishing", 31: "towing", 32: "towing", 35: "military", 52: "tug", 55: "law_enforcement",
             58: "medical", 59: "other", 25: "wing_in_ground", 45: "high_speed", 65: "passenger",
             70: "cargo", 84: "tanker", 99: "other", 0: None, 19: None, 38: None, 54: None, 57: None, None: None}
    for code, label in cases.items():
        assert ship_type_category(code) == label, code


def test_corrupt_parquet_is_empty_not_500(app, client, settings):
    e = _site(app, "air", "EKCH")
    _ac(settings.data_dir, [_state("aaaaaa", 5, e.lat, e.lon)])
    hour = next((settings.data_dir / "states").rglob("*.parquet")).parent
    (hour / "part-garbage.parquet").write_bytes(b"not parquet")
    assert _get(client, AC)["items"] == []
    p = _site(app, "port", "FIHEL")
    _ves(settings.data_dir, [{"mmsi": "230000001", "lat": p.lat, "lon": p.lon}])
    vhour = next((settings.data_dir / "vessels").rglob("*.parquet")).parent
    (vhour / "part-garbage.parquet").write_bytes(b"nope")
    assert _get(client, VS)["items"] == []


def test_openapi_has_live_paths(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert AC in paths and VS in paths
