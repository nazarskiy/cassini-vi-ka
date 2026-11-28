import json

import pytest
from fastapi.testclient import TestClient

from seclayer.airfields import MONITORED
from seclayer.api.app import create_app
from seclayer.config import Settings
from seclayer.sites import SiteRegistry
from seclayer.testing import make_event

API_KEY = "test-key-0123456789"  # same value as the tests/api conftest


def code(r):
    return r.json()["detail"]["code"]


def test_get_airfields_registry_backed(client):
    items = client.get("/v1/airfields").json()
    assert len(items) == 7
    first = items[0]
    assert {k: v for k, v in first.items() if k != "added_at"} == {
        "icao": "EKCH", "name": "Copenhagen Kastrup Airport", "point": [12.656, 55.6179],
        "h3": "871f05818ffffff", "radius_nm": 40.0, "source": "seed"}
    assert first["added_at"].endswith("Z")
    ports = client.get("/v1/ports").json()
    assert len(ports) == 8 and ports[0]["locode"] == "FIHEL"


def test_get_one_case_insensitive_and_404(client):
    assert client.get("/v1/airfields/ekch").json()["icao"] == "EKCH"
    assert client.get("/v1/ports/fihel").json()["locode"] == "FIHEL"
    r = client.get("/v1/airfields/EFHK")  # catalog but not monitored
    assert r.status_code == 404 and code(r) == "airfield_not_found"
    r = client.get("/v1/ports/NOOSL")
    assert r.status_code == 404 and code(r) == "port_not_found"


def test_post_catalog_airfield_201_location_and_persisted(client, settings):
    r = client.post("/v1/airfields", json={"icao": "efhk"})
    assert r.status_code == 201 and r.headers["location"] == "/v1/airfields/EFHK"
    b = r.json()
    assert (b["icao"], b["source"], b["radius_nm"], b["point"]) == ("EFHK", "catalog", 40.0, [24.9633, 60.3184])
    assert len(client.get("/v1/airfields").json()) == 8
    assert "EFHK" in (settings.data_dir / "sites.json").read_text()


def test_post_custom_airfield(client):
    r = client.post("/v1/airfields", json={"icao": "XXXX", "name": "Test strip", "point": [10.0, 50.0], "radius_nm": 20})
    assert r.status_code == 201 and r.json()["source"] == "custom" and r.json()["radius_nm"] == 20.0


def test_post_airfield_409(client):
    r = client.post("/v1/airfields", json={"icao": "EKCH"})
    assert r.status_code == 409 and code(r) == "airfield_exists"


def test_post_airfield_404_not_in_catalog_without_point(client):
    r = client.post("/v1/airfields", json={"icao": "ZZZZ"})
    assert r.status_code == 404 and code(r) == "airfield_not_in_catalog"


def test_post_airfield_cap_422(monkeypatch, build_app, tmp_path):
    monkeypatch.setenv("SECLAYER_MAX_AIRFIELDS", "7")
    app = build_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY))
    with TestClient(app, headers={"X-API-Key": API_KEY}) as c:
        r = c.post("/v1/airfields", json={"icao": "EFHK"})
    assert r.status_code == 422 and code(r) == "site_cap_reached"


def test_post_invalid_radius_422(client):
    r = client.post("/v1/airfields", json={"icao": "EFHK", "radius_nm": 500})
    assert r.status_code == 422 and code(r) == "invalid_radius"


@pytest.mark.parametrize(
    "body",
    [
        {"icao": "EK"}, {"icao": "12AB"}, {"icao": "EFHK", "bogus": 1},
        {"icao": "XXXX", "name": "x", "point": [200, 0]}, {"icao": "XXXX", "name": "x", "point": [0, 91]},
        {"icao": "XXXX", "name": "", "point": [1, 1]},
    ],
)
def test_post_validation_422(client, body):
    assert client.post("/v1/airfields", json=body).status_code == 422


def test_post_custom_without_name_422(client):
    r = client.post("/v1/airfields", json={"icao": "XXXX", "point": [1, 2]})
    assert r.status_code == 422 and code(r) == "name_required"


def test_post_non_json_422(client):
    assert client.post("/v1/airfields", content=b"nope", headers={"Content-Type": "application/json"}).status_code == 422


def test_ports_post_catalog_custom_409_404_cap_radius(client, settings):
    r = client.post("/v1/ports", json={"locode": "fitku"})
    assert r.status_code == 201 and r.headers["location"] == "/v1/ports/FITKU"
    assert r.json()["source"] == "catalog" and r.json()["radius_nm"] == 12.0
    r = client.post("/v1/ports", json={"locode": "FIKOK", "name": "Kokkola", "point": [23.0, 63.85], "radius_nm": 10})
    assert r.status_code == 201 and r.json()["source"] == "custom" and r.json()["point"] == [23.0, 63.85]
    assert code(client.post("/v1/ports", json={"locode": "FIHEL"})) == "port_exists"
    assert client.post("/v1/ports", json={"locode": "FIHEL"}).status_code == 409
    r = client.post("/v1/ports", json={"locode": "NOOSL"})
    assert r.status_code == 404 and code(r) == "port_not_in_catalog"
    assert code(client.post("/v1/ports", json={"locode": "FIHKO", "radius_nm": 61})) == "invalid_radius"
    assert code(client.post("/v1/ports", json={"locode": "FIOUL", "point": [1, 1]})) == "name_required"
    assert client.post("/v1/ports", json={"locode": "AB"}).status_code == 422
    assert "FIKOK" in (settings.data_dir / "sites.json").read_text()


def test_ports_cap_422(monkeypatch, build_app, tmp_path):
    monkeypatch.setenv("SECLAYER_MAX_PORTS", "8")
    app = build_app(Settings(_env_file=None, data_dir=tmp_path, api_key=API_KEY))
    with TestClient(app, headers={"X-API-Key": API_KEY}) as c:
        r = c.post("/v1/ports", json={"locode": "FITKU"})
    assert r.status_code == 422 and code(r) == "site_cap_reached"


def test_delete_204_then_404_and_list_shrinks(client, app, seed):
    seed(app, [make_event()])
    assert client.delete("/v1/airfields/ekch").status_code == 204
    r = client.delete("/v1/airfields/EKCH")
    assert r.status_code == 404 and code(r) == "airfield_not_found"
    assert len(client.get("/v1/airfields").json()) == 6
    assert len(client.get("/v1/events").json()["items"]) == 1
    assert client.delete("/v1/ports/fihel").status_code == 204 and client.delete("/v1/ports/FIHEL").status_code == 404
    assert len(client.get("/v1/ports").json()) == 7


def test_airfield_catalog_search(client):
    r = client.get("/v1/airfields/catalog?q=ef&country=fi&limit=2")
    assert r.status_code == 200 and len(r.json()) == 2
    assert set(r.json()[0]) == {"icao", "name", "country", "point"}
    assert client.get("/v1/airfields/catalog?limit=0").status_code == 422
    assert client.get("/v1/airfields/catalog?limit=101").status_code == 422
    r = client.get("/v1/airfields/catalog?bogus=1")
    assert r.status_code == 422 and code(r) == "unknown_parameter"
    assert isinstance(client.get("/v1/airfields/catalog").json(), list)
    assert client.get("/v1/airfields?x=1").status_code == 422
    assert "EFHK" in [i["icao"] for i in client.get("/v1/airfields/catalog?q=hel").json()]


def test_ports_catalog_search(client):
    assert client.get("/v1/ports/catalog?q=hel").json()[0]["locode"] == "FIHEL"
    assert {i["country"] for i in client.get("/v1/ports/catalog?country=ee").json()} == {"EE"}
    assert len(client.get("/v1/ports/catalog?country=ee").json()) == 4


SITE_ROUTES = [
    ("GET", "/v1/airfields", None), ("GET", "/v1/airfields/catalog", None), ("GET", "/v1/airfields/EKCH", None),
    ("POST", "/v1/airfields", {"icao": "EFHK"}), ("DELETE", "/v1/airfields/EFHK", None),
    ("GET", "/v1/ports", None), ("GET", "/v1/ports/catalog", None), ("GET", "/v1/ports/FIHEL", None),
    ("POST", "/v1/ports", {"locode": "FITKU"}), ("DELETE", "/v1/ports/FITKU", None),
]


@pytest.mark.parametrize("method,path,body", SITE_ROUTES)
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}], ids=["none", "wrong"])
def test_auth_matrix_sites(anon, client, method, path, body, headers):
    r = anon.request(method, path, json=body, headers=headers)
    assert r.status_code == 401 and code(r) == "invalid_api_key"
    assert client.request(method, path, json=body).status_code != 401


def test_baselines_accepts_catalog_airfield(client):
    assert client.get("/v1/baselines?airfield=EFHK&metric=holds_per_hour").status_code == 200
    r = client.get("/v1/baselines?airfield=XXXX&metric=holds_per_hour")
    assert r.status_code == 404 and code(r) == "airfield_not_found"


def test_openapi_lists_site_paths(client):
    paths = client.get("/openapi.json").json()["paths"]
    for p in ("/v1/airfields", "/v1/airfields/catalog", "/v1/airfields/{icao}", "/v1/ports",
              "/v1/ports/catalog", "/v1/ports/{locode}"):
        assert p in paths
    assert set(paths["/v1/airfields"]) == {"get", "post"}


def test_corrupt_sites_file_503_on_write(settings, build_app):
    (settings.data_dir / "sites.json").write_text("garbage")
    app = build_app()
    with TestClient(app, headers={"X-API-Key": API_KEY}) as c:
        assert c.get("/v1/airfields").status_code == 200
        r = c.post("/v1/airfields", json={"icao": "EFHK"})
        assert r.status_code == 503 and code(r) == "sites_file_corrupt"
        assert c.delete("/v1/airfields/EKCH").status_code == 503
    assert (settings.data_dir / "sites.json").read_text() == "garbage"


def test_create_app_uses_injected_registry(settings, tmp_path):
    reg = SiteRegistry(tmp_path / "other" / "sites.json")
    app = create_app(settings, site_registry=reg)
    try:
        assert app.state.site_registry is reg
        assert not (settings.data_dir / "sites.json").exists()
    finally:
        app.state.dispatcher.close(0.1)
    assert [a.icao for a in reg.list_airfields()] == list(MONITORED)
