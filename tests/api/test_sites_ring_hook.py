import threading

from fastapi.testclient import TestClient

from seclayer.api.app import create_app

API_KEY = "test-key-0123456789"


class FakeFetcher:
    def __init__(self, boom=False):
        self.calls, self.boom = [], boom

    def schedule(self, *, code, lat, lon):
        self.calls.append((code, lat, lon))
        if self.boom:
            raise RuntimeError("boom")
        return True

    def close(self, timeout=3.0):
        pass


def _client(settings, fetcher):
    app = create_app(settings)
    if fetcher is not None:
        app.state.ring_fetcher = fetcher
    return TestClient(app, headers={"X-API-Key": API_KEY})


def test_hook_calls_fetcher_after_201_and_never_changes_response(settings):
    fake = FakeFetcher()
    with _client(settings, fake) as c:
        assert c.post("/v1/airfields", json={"icao": "EFHK"}).status_code == 201
        assert c.post("/v1/ports", json={"locode": "FITKU"}).status_code == 201
        assert c.post("/v1/airfields", json={"icao": "EFHK"}).status_code == 409  # no schedule on errors
        assert c.delete("/v1/airfields/EFHK").status_code == 204
    assert [x[0] for x in fake.calls] == ["EFHK", "FITKU"]
    assert abs(fake.calls[0][1] - 60.3184) < 1e-3 and abs(fake.calls[0][2] - 24.9633) < 1e-3


def test_hook_exception_never_changes_response(settings):
    fake = FakeFetcher(boom=True)
    with _client(settings, fake) as c:
        r = c.post("/v1/airfields", json={"icao": "EFHK"})
        assert r.status_code == 201 and r.json()["icao"] == "EFHK"
        assert c.post("/v1/ports", json={"locode": "FITKU"}).status_code == 201
    assert len(fake.calls) == 2


def test_no_hook_when_fetcher_absent(settings):
    with _client(settings, None) as c:
        assert c.post("/v1/airfields", json={"icao": "EFHK"}).status_code == 201
        assert c.post("/v1/ports", json={"locode": "FITKU"}).status_code == 201
    assert all(t.name != "seclayer-facilities-ring" for t in threading.enumerate())
