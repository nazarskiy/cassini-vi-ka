import json
import os
from pathlib import Path

import httpx
import pytest

from seclayer.ingest.providers import (
    PROVIDER_PRESETS,
    BadRequest,
    Forbidden,
    Point,
    QuotaInfo,
    RateLimited,
    Unavailable,
    build_providers,
    make_client,
)
from seclayer.ingest.settings import IngestSettings

FIXTURE_TEXT = (Path(__file__).parents[1] / "fixtures" / "live" / "adsbfi_v3_point_lkpr.json").read_text()
LKPR = Point("LKPR", 50.1008, 14.26, 40)
LOL_HEADERS = {"x-ratelimit-limit": "500, 500;w=86400", "x-ratelimit-remaining": "491", "x-ratelimit-reset": "3272"}
CONTACT = '{"error": "Please contact us at contact@airplanes.live. Your email MUST include any links"}'


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)


def client_for(handler, settings=None):
    return make_client(settings or IngestSettings(), transport=httpx.MockTransport(handler))


def ok(request):
    return httpx.Response(200, text=FIXTURE_TEXT)


@pytest.mark.parametrize(
    "name,path,key_expected",
    [("adsb.fi", "/api/v3/lat/50.1008/lon/14.2600/dist/40", False), ("adsb.lol", "/v2/point/50.1008/14.2600/40", True)],
)
def test_url_headers_and_key(monkeypatch, name, path, key_expected):
    seen = []
    client = client_for(lambda r: (seen.append(r), ok(r))[1])
    for key in (None, "k3y"):
        if key:
            monkeypatch.setenv("SECLAYER_INGEST_ADSBLOL_API_KEY", key)
        prov = {p.name: p for p in build_providers(IngestSettings())}[name]
        prov.fetch_point(LKPR, client)
        req = seen[-1]
        assert req.url.path == path
        assert req.headers["user-agent"] == "seclayer-ingest/0.1"
        assert ("x-api-key" in req.headers) == (key_expected and key is not None)


def test_parse_fixture_and_quota():
    prov = PROVIDER_PRESETS["adsb.fi"]
    res = prov.fetch_point(LKPR, client_for(ok))
    assert res.now_ms == 1795821216001 and len(res.aircraft) == 3 and res.quota is None and res.provider == "adsb.fi"
    alt = json.dumps({"now": 1795821216.5, "aircraft": [{"hex": "abcdef"}]})
    res = prov.fetch_point(LKPR, client_for(lambda r: httpx.Response(200, text=alt)))
    assert res.aircraft == [{"hex": "abcdef"}] and res.now_ms == 1795821216500
    lol = PROVIDER_PRESETS["adsb.lol"]
    res = lol.fetch_point(LKPR, client_for(lambda r: httpx.Response(200, text=FIXTURE_TEXT, headers=LOL_HEADERS)))
    assert res.quota == QuotaInfo(500, 491, 3272.0)


@pytest.mark.parametrize(
    "headers,expected",
    [({"retry-after": "120"}, 120), ({"x-ratelimit-reset": "500"}, 500), ({}, 60)],
)
def test_429_maps_to_rate_limited(headers, expected):
    prov = PROVIDER_PRESETS["adsb.lol"]
    with pytest.raises(RateLimited) as e:
        prov.fetch_point(LKPR, client_for(lambda r: httpx.Response(429, headers=headers)))
    assert e.value.retry_after_s == expected


def _raise(exc):
    def h(request):
        raise exc

    return h


@pytest.mark.parametrize(
    "handler,error",
    [
        (lambda r: httpx.Response(403, text=CONTACT), Forbidden),
        (lambda r: httpx.Response(401, text="no"), Forbidden),
        (lambda r: httpx.Response(400, text="bad"), BadRequest),
        (lambda r: httpx.Response(500), Unavailable),
        (lambda r: httpx.Response(503), Unavailable),
        (_raise(httpx.ReadTimeout("slow")), Unavailable),
        (_raise(httpx.ConnectError("down")), Unavailable),
        (lambda r: httpx.Response(200, text="{not json"), Unavailable),
        (lambda r: httpx.Response(200, text='{"now": 1}'), Unavailable),
    ],
)
def test_error_mapping(handler, error):
    with pytest.raises(error) as e:
        PROVIDER_PRESETS["adsb.fi"].fetch_point(LKPR, client_for(handler))
    assert type(e.value) is error


def test_forbidden_message_has_excerpt():
    with pytest.raises(Forbidden, match="contact us"):
        PROVIDER_PRESETS["airplanes.live"].fetch_point(LKPR, client_for(lambda r: httpx.Response(403, text=CONTACT)))


def test_radius_checked_before_request():
    calls = []
    client_for(lambda r: (calls.append(r), ok(r))[1])  # transport that would record any request
    with pytest.raises(ValueError):
        Point("X", 50.0, 14.0, radius_nm=300)  # a Point cannot exist with a bad radius, so nothing is sent
    assert calls == []


def test_providers_csv_from_env(monkeypatch):
    assert [p.name for p in build_providers(IngestSettings())] == ["adsb.fi", "adsb.lol"]
    monkeypatch.setenv("SECLAYER_INGEST_PROVIDERS", "adsb.lol, adsb.fi")
    assert [p.name for p in build_providers(IngestSettings())] == ["adsb.lol", "adsb.fi"]
    monkeypatch.setenv("SECLAYER_INGEST_PROVIDERS", "nope")
    with pytest.raises(ValueError, match="nope"):
        build_providers(IngestSettings())
    # an empty env var is ignored (env_ignore_empty), so build directly with an empty/blank string
    with pytest.raises(ValueError):
        build_providers(IngestSettings(providers=" , "))
