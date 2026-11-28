import json
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest

from seclayer.filters import EventFilter
from seclayer.testing import make_event
from seclayer.webhooks.subscriptions import (
    MAX_SUBSCRIPTIONS,
    SubscriptionStore,
    SubscriptionStoreError,
)

SECRET = "s3cr3t-demo-secret-0123456789"
URL = "http://127.0.0.1:9000/hooks/layer"
ID_RE = re.compile(r"^sub_[0-9A-HJKMNP-TV-Z]{26}$")


def _sub_file(settings):
    return settings.data_dir / "subscriptions" / "subscriptions.json"


def test_subscription_crud_roundtrip(client):
    r = client.post("/v1/subscriptions", json={
        "url": URL, "secret": SECRET,
        "filter": {"type": "airport_disruption", "airfield": "ekch,eddm", "min_score": 0.7}})
    assert r.status_code == 201
    created = r.json()
    assert set(created) == {"id", "created_at"} and ID_RE.match(created["id"])
    listed = client.get("/v1/subscriptions")
    assert listed.status_code == 200
    (item,) = listed.json()
    assert item["id"] == created["id"] and item["url"] == URL
    assert item["filter"]["airfield"] == ["EKCH", "EDDM"] and item["filter"]["type"] == ["airport_disruption"]
    assert item["filter"]["min_score"] == 0.7 and item["filter"]["bbox"] is None
    assert "secret" not in listed.text and SECRET not in listed.text and SECRET not in r.text

    # no filter -> match-all
    r2 = client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET})
    assert r2.status_code == 201
    all_item = next(i for i in client.get("/v1/subscriptions").json() if i["id"] == r2.json()["id"])
    assert EventFilter(**{k: v for k, v in all_item["filter"].items() if v is not None}).matches(make_event())

    d = client.delete(f"/v1/subscriptions/{created['id']}")
    assert d.status_code == 204 and d.content == b""
    client.delete(f"/v1/subscriptions/{r2.json()['id']}")
    assert client.get("/v1/subscriptions").json() == []
    again = client.delete(f"/v1/subscriptions/{created['id']}")
    assert again.status_code == 404 and again.json()["detail"]["code"] == "subscription_not_found"
    assert client.delete("/v1/subscriptions/garbage").status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"url": "ftp://x.test/h"},
        {"url": "javascript:alert(1)"},
        {"url": "x.test/hook"},
        {"url": "http://user:pw@x.test/h"},
        {"url": "http://x.test:99999/h"},
        {"url": "http://x.test/" + "a" * 2048},
        {"url": URL, "secret": "s" * 15},
        {"url": URL, "secret": "s" * 257},
        {"url": URL, "filter": {"bbox": "13,55,12,56"}},
        {"url": URL, "unknown": 1},
    ],
    ids=["ftp", "js", "no_scheme", "userinfo", "port", "long_url", "short_secret", "long_secret",
         "bad_filter", "extra_field"],
)
def test_subscription_validation_422(client, body):
    body = {"secret": SECRET, **body}
    r = client.post("/v1/subscriptions", json=body)
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], list)
    assert client.get("/v1/subscriptions").json() == []


def test_subscriptions_persist_across_restart(client, build_app, settings):
    path = _sub_file(settings)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("stale garbage")  # a stale tmp from a crash must not break the create
    r = client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET, "filter": {"airfield": "EKCH"}})
    assert r.status_code == 201
    assert json.loads(path.read_text())["version"] == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not tmp.exists()
    restarted = build_app()
    (sub,) = restarted.state.subscriptions.list()
    assert sub.id == r.json()["id"] and sub.filter.airfield == ["EKCH"] and sub.secret == SECRET


def test_subscription_write_failure_leaves_state(client, settings, monkeypatch):
    first = client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET}).json()
    path = _sub_file(settings)
    before = path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    r = client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET})
    assert r.status_code == 500 and r.json()["detail"]["code"] == "storage_error"
    d = client.delete(f"/v1/subscriptions/{first['id']}")
    assert d.status_code == 500 and d.json()["detail"]["code"] == "storage_error"
    monkeypatch.undo()
    assert [i["id"] for i in client.get("/v1/subscriptions").json()] == [first["id"]]
    assert path.read_bytes() == before
    assert not path.with_name(path.name + ".tmp").exists()


def test_subscription_limit_and_corrupt_file(client, app, build_app, settings):
    store = app.state.subscriptions
    for _ in range(MAX_SUBSCRIPTIONS - 1):
        store.create(URL, EventFilter(), SECRET)
    assert client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET}).status_code == 201
    r = client.post("/v1/subscriptions", json={"url": URL, "secret": SECRET})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_limit_reached"

    path = _sub_file(settings)
    for garbage in ("not json{", json.dumps({"version": 2, "subscriptions": []})):
        path.write_text(garbage)
        with pytest.raises(SubscriptionStoreError):
            build_app()


def test_concurrent_creates(tmp_path):
    store = SubscriptionStore(tmp_path / "subs" / "subscriptions.json")
    with ThreadPoolExecutor(10) as pool:
        subs = list(pool.map(lambda i: store.create(f"http://x.test/{i}", EventFilter(), SECRET), range(10)))
    assert len({s.id for s in subs}) == 10
    data = json.loads((tmp_path / "subs" / "subscriptions.json").read_text())
    assert len(data["subscriptions"]) == 10
    assert len(SubscriptionStore(tmp_path / "subs" / "subscriptions.json").list()) == 10
