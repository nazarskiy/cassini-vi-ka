import gzip
import json

import httpx
import pytest

from seclayer.ingest.ais.client import AisHttpError, DigitrafficClient, make_client
from seclayer.ingest.ais.settings import AisSettings


def make(handler):
    s = AisSettings()
    http = make_client(s, transport=httpx.MockTransport(handler))
    return DigitrafficClient(http, s)


def ok(request):
    if request.url.path.endswith("/vessels"):
        return httpx.Response(200, json=[])
    return httpx.Response(200, json={"features": []})


def test_headers_sent():
    seen = []

    def h(request):
        seen.append(request)
        return ok(request)

    c = make(h)
    c.fetch_locations()
    c.fetch_vessels()
    for r in seen:
        assert r.headers["Digitraffic-User"] == "seclayer/0.1"
        assert "gzip" in r.headers["Accept-Encoding"]
        assert r.url.path.startswith("/api/ais/v1/")


def test_from_param_passed():
    seen = []

    def h(request):
        seen.append(str(request.url))
        return ok(request)

    c = make(h)
    c.fetch_locations(1795874000000)
    c.fetch_locations()
    assert seen[0].endswith("/locations?from=1795874000000")
    assert "from" not in seen[1]


def test_gzip_body_decoded():
    body = gzip.compress(json.dumps({"features": [{"a": 1}]}).encode())
    c = make(lambda r: httpx.Response(200, content=body, headers={"Content-Encoding": "gzip"}))
    data, headers = c.fetch_locations()
    assert data == {"features": [{"a": 1}]}


@pytest.mark.parametrize("fn", ["fetch_locations", "fetch_vessels"])
def test_errors_map_to_ais_http_error(fn):
    def err(resp):
        c = make(lambda r: resp)
        with pytest.raises(AisHttpError) as ei:
            getattr(c, fn)()
        return ei.value

    assert err(httpx.Response(406, text="Use of gzip")).status == 406
    e = err(httpx.Response(429, headers={"Retry-After": "30"}))
    assert e.status == 429 and e.retry_after_s == 30.0
    assert err(httpx.Response(503)).status == 503
    assert "invalid JSON" in str(err(httpx.Response(200, content=b"<html>")))
    assert "shape" in str(err(httpx.Response(200, json="x")))
    assert "shape" in str(err(httpx.Response(200, json={"features": {}} if fn == "fetch_locations" else {})))

    def timeout(request):
        raise httpx.ConnectTimeout("slow", request=request)

    c = make(timeout)
    with pytest.raises(AisHttpError) as ei:
        getattr(c, fn)()
    assert ei.value.status is None


def test_retry_after_http_date_ignored():
    c = make(lambda r: httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
    with pytest.raises(AisHttpError) as ei:
        c.fetch_locations()
    assert ei.value.retry_after_s is None
