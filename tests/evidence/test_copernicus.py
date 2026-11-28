import json
import logging
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

import seclayer.evidence.copernicus as cop
from seclayer.config import Settings, get_settings
from seclayer.evidence import EvidenceStore
from seclayer.evidence.copernicus import (
    CATALOG_URL,
    PROCESS_URL,
    TOKEN_URL,
    ChipConfig,
    CopernicusClient,
    Product,
    Scene,
    SelectionPolicy,
    bbox_around,
    chips_to_evidence,
    copernicus_source,
    fetch_chips,
    main,
    select_scene,
)
from seclayer.models import EvidenceKind

LOGGER = "seclayer.evidence.copernicus"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
CID, SECRET, TOKEN = "test-id", "test-secret-xyz", "fake-token-abc"
WHEN = datetime(2025, 9, 22, 19, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
EKCH_BBOX = (12.61528, 55.5949, 12.69672, 55.6409)
BEST_ID = "S2A_MSIL2A_20250924T102041_N0511_R065_T33UUB_20250924T160513.SAFE"
FEATURES = [
    ("S2C_MSIL2A_20250925T102811_N0511_R108_T33UUB_20250925T154059.SAFE", "2025-09-25T10:35:39.667Z", 29.75, "sentinel-2c"),
    (BEST_ID, "2025-09-24T10:25:43.342Z", 5.47, "sentinel-2a"),
    ("S2C_MSIL2A_20250922T101741_N0511_R065_T33UUB_20250922T155314.SAFE", "2025-09-22T10:25:41.977Z", 87.96, "sentinel-2c"),
    ("S2B_MSIL2A_20250920T102619_N0511_R108_T33UUB_20250920T142941.SAFE", "2025-09-20T10:35:22.875Z", 51.23, "sentinel-2b"),
]
CATALOG = {
    "type": "FeatureCollection",
    "features": [
        {"id": i, "properties": {"datetime": t, "eo:cloud_cover": c, "platform": p}} for i, t, c, p in FEATURES
    ],
}
SCENES = [
    Scene(i, Product.s2_l2a, datetime.fromisoformat(t), c, p) for i, t, c, p in FEATURES
]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("SECLAYER_") or k in ("CDSE_CLIENT_ID", "CDSE_CLIENT_SECRET"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)  # no repo .env is found from here
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def router():
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as r:
        yield r


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path / "evidence")


@pytest.fixture
def make_client(tmp_path, clock, sleeps):
    def make(creds=True, **kw):
        kw.setdefault("cache_dir", tmp_path / "cache")
        return CopernicusClient(
            CID if creds else None,
            SECRET if creds else None,
            clock=clock,
            sleep=sleeps.append,
            **kw,
        )

    return make


@pytest.fixture
def routes(router):
    class R:
        token = router.post(TOKEN_URL).respond(200, json={"access_token": TOKEN, "expires_in": 1800})
        catalog = router.post(CATALOG_URL).respond(200, json=CATALOG)
        process = router.post(PROCESS_URL).respond(200, content=PNG, headers={"content-type": "image/png"})

        @classmethod
        def calls(cls):
            return cls.token.call_count, cls.catalog.call_count, cls.process.call_count

    return R


def sidecar_of(store, chip):
    data, _ = store.open(chip.sidecar)
    return json.loads(data)


def test_bbox_around():
    assert bbox_around(55.6179, 12.656) == EKCH_BBOX
    w, s, e, n = EKCH_BBOX
    lat = 55.6179
    import math

    ew = (e - w) * 111_320 * math.cos(math.radians(lat))
    ns = (n - s) * 111_320
    assert ew == pytest.approx(5120, rel=0.01) and ns == pytest.approx(5120, rel=0.01)
    with pytest.raises(ValueError):
        bbox_around(80.5, 0)
    with pytest.raises(ValueError):
        bbox_around(-81, 0)


def test_select_scene_s2():
    assert select_scene(SCENES, WHEN).id == BEST_ID
    assert select_scene([s for s in SCENES if s.cloud_cover > 60], WHEN) is None

    def sc(dt, cc):
        return Scene("x", Product.s2_l2a, dt, cc, None)

    edge = WHEN + timedelta(days=5)
    assert select_scene([sc(edge, 10)], WHEN) is not None
    assert select_scene([sc(edge + timedelta(seconds=1), 10)], WHEN) is None
    assert select_scene([sc(WHEN - timedelta(days=5, seconds=1), 10)], WHEN) is None
    assert select_scene([sc(WHEN, None)], WHEN) is None
    assert select_scene([sc(WHEN, 61)], WHEN) is None
    # before at 10 beats after at 2 (both clear)
    b, a = sc(WHEN - timedelta(hours=5), 10), sc(WHEN + timedelta(hours=5), 2)
    assert select_scene([a, b], WHEN) is b
    # before at 40 loses to after at 2 (bucket)
    b, a = sc(WHEN - timedelta(hours=5), 40), sc(WHEN + timedelta(hours=5), 2)
    assert select_scene([a, b], WHEN) is a
    # before 4 d away at 24 beats after 1 h away at 2
    b, a = sc(WHEN - timedelta(days=4), 24), sc(WHEN + timedelta(hours=1), 2)
    assert select_scene([a, b], WHEN) is b
    assert select_scene([], WHEN, SelectionPolicy()) is None


def test_token_cache(routes, router, make_client, clock, sleeps):
    c = make_client()
    assert c.get_token() == TOKEN and c.get_token() == TOKEN
    assert routes.token.call_count == 1
    clock.advance(1739)
    c.get_token()
    assert routes.token.call_count == 1
    clock.advance(2)  # +1741 s
    c.get_token()
    assert routes.token.call_count == 2
    form = routes.token.calls.last.request.content.decode()
    assert "grant_type=client_credentials" in form

    # a Process 401 followed by 200 refreshes the token
    routes.process.side_effect = [httpx.Response(401), httpx.Response(200, content=PNG, headers={"content-type": "image/png"})]
    png, _, hit = c.render_chip(SCENES[1], EKCH_BBOX)
    assert png == PNG and not hit
    assert routes.token.call_count == 3
    assert not sleeps

    # a stale 401 does not drop a token that was already replaced
    c2 = make_client(cache_dir=None)
    routes.token.side_effect = [
        httpx.Response(200, json={"access_token": "tok1", "expires_in": 1800}),
        httpx.Response(200, json={"access_token": "tok2", "expires_in": 1800}),
    ]
    seen = []

    def process(request):
        seen.append(request.headers["authorization"])
        if len(seen) == 1:
            c2._token = "tok2"  # another thread refreshed meanwhile
            return httpx.Response(401)
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    routes.process.side_effect = process
    before = routes.token.call_count
    c2.render_chip(SCENES[1], EKCH_BBOX)
    assert routes.token.call_count - before == 1  # only the first fetch; tok2 was kept
    assert seen == ["Bearer tok1", "Bearer tok2"]


def test_search_scenes(routes, make_client):
    c = make_client()
    start, end = datetime(2025, 9, 17, 19, tzinfo=UTC), datetime(2025, 9, 27, 19, tzinfo=UTC)
    scenes = c.search_scenes(Product.s2_l2a, EKCH_BBOX, start, end)
    req = routes.catalog.calls.last.request
    body = json.loads(req.content)
    assert body == {
        "collections": ["sentinel-2-l2a"],
        "bbox": list(EKCH_BBOX),
        "datetime": "2025-09-17T19:00:00Z/2025-09-27T19:00:00Z",
        "limit": 50,
    }
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert [s.id for s in scenes] == [f[0] for f in FEATURES]
    assert [s.cloud_cover for s in scenes] == [29.75, 5.47, 87.96, 51.23]
    assert scenes[1].time == datetime(2025, 9, 24, 10, 25, 43, 342000, tzinfo=UTC)
    assert scenes[1].platform == "sentinel-2a"


def test_search_next_page_warns(routes, make_client, caplog):
    routes.catalog.respond(200, json={**CATALOG, "context": {"next": 50}})
    caplog.set_level(logging.WARNING, logger=LOGGER)
    make_client().search_scenes(Product.s2_l2a, EKCH_BBOX, NOW - timedelta(days=1), NOW)
    assert "next page" in caplog.text


def test_process_request_body(routes, make_client):
    c = make_client()
    scene = SCENES[1]  # 10:25:43.342
    c.render_chip(scene, EKCH_BBOX)
    req = routes.process.calls.last.request
    body = json.loads(req.content)
    assert body["input"]["bounds"] == {
        "bbox": list(EKCH_BBOX),
        "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"},
    }
    data = body["input"]["data"][0]
    assert data["type"] == "sentinel-2-l2a"
    assert data["dataFilter"]["timeRange"] == {"from": "2025-09-24T10:24:43Z", "to": "2025-09-24T10:26:44Z"}
    assert body["output"]["width"] == body["output"]["height"] == 512
    assert "B04" in body["evalscript"]
    assert req.headers["accept"] == "image/png"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"


def test_fetch_chips_happy_path(routes, make_client, store):
    c = make_client()
    chips = fetch_chips(store, when=WHEN, airfield="EKCH", client=c)
    assert len(chips) == 1
    chip = chips[0]
    assert chip.scene.id == BEST_ID and chip.role == "best" and chip.gap_hours == 39.43
    assert chip.image.kind == EvidenceKind.image_chip and chip.image.source == "copernicus-cdse"
    assert chip.image.captured_at == chip.scene.time == chip.sidecar.captured_at
    assert chip.image.id == "ev1" and chip.sidecar.id == "ev2"
    assert store.verify(chip.image) and store.verify(chip.sidecar)
    assert chip.image.uri.endswith(".png") and chip.sidecar.uri.endswith(".json")
    assert not chip.cache_hit
    sc = sidecar_of(store, chip)
    assert sc["scene_id"] == BEST_ID and sc["cloud_cover_pct"] == 5.47
    assert sc["cloud_cover_scope"] == "tile" and sc["role"] == "best" and sc["gap_hours"] == 39.43
    assert sc["image_sha256"] == chip.image.sha256 and sc["caveat"]
    assert sc["airfield"] == "EKCH" and sc["bbox"] == list(EKCH_BBOX) and sc["point"] == [12.656, 55.6179]
    assert sc["scene_time"] == "2025-09-24T10:25:43.342Z" and sc["event_time"] == "2025-09-22T19:00:00.000Z"
    assert sc["rendering"] == "s2_truecolor@1" and "2025" in sc["attribution"]
    assert chips_to_evidence(chips) == [chip.image, chip.sidecar]
    src = copernicus_source(chips)
    assert src.name == "copernicus-cdse" and src.retrieved_at == chip.retrieved_at
    assert copernicus_source([]) is None
    # a point gives airfield null
    c2 = make_client(cache_dir=None)
    p = fetch_chips(store, when=WHEN, point=(12.656, 55.6179), client=c2)
    assert sidecar_of(store, p[0])["airfield"] is None


def test_disk_cache(routes, make_client, store, clock, tmp_path, monkeypatch, caplog):
    c = make_client()
    first = fetch_chips(store, when=WHEN, airfield="EKCH", client=c)[0]
    assert routes.calls() == (1, 1, 1)
    clock.advance(3600)
    second = fetch_chips(store, when=WHEN, airfield="EKCH", client=c)[0]
    assert routes.calls() == (1, 1, 1)
    assert second.cache_hit
    assert (second.image.sha256, second.sidecar.sha256) == (first.image.sha256, first.sidecar.sha256)
    assert second.retrieved_at == first.retrieved_at

    # truncated cached PNG is refetched and rewritten
    pngs = list((tmp_path / "cache" / "chips").glob("*.png"))
    assert len(pngs) == 1
    pngs[0].write_bytes(b"\x89PN")
    third = fetch_chips(store, when=WHEN, airfield="EKCH", client=c)[0]
    assert routes.process.call_count == 2 and not third.cache_hit
    assert pngs[0].read_bytes() == PNG

    # refresh=True re-queries both
    r = make_client(refresh=True)
    fetch_chips(store, when=WHEN, airfield="EKCH", client=r)
    assert routes.catalog.call_count == 2 and routes.process.call_count == 3

    # a changed evalscript changes the chip key
    monkeypatch.setattr(cop, "S2_TRUECOLOR", cop.S2_TRUECOLOR + "//v2\n")
    fetch_chips(store, when=WHEN, airfield="EKCH", client=c)
    assert routes.process.call_count == 4
    assert len(list((tmp_path / "cache" / "chips").glob("*.png"))) == 2


def test_catalog_cache_ttl_and_permanence(routes, make_client, clock):
    bbox = EKCH_BBOX

    def search(c, start, end):
        return c.search_scenes(Product.s2_l2a, bbox, start, end)

    # window still recent when fetched: 6 h TTL, never permanent
    end = NOW  # fetched at NOW, end + 7 d is in the future
    c = make_client()
    search(c, end - timedelta(days=10), end)
    clock.advance(6 * 3600 - 1)
    search(c, end - timedelta(days=10), end)
    assert routes.catalog.call_count == 1
    clock.advance(2)
    search(c, end - timedelta(days=10), end)
    assert routes.catalog.call_count == 2
    # fetched early, read 8 days later: re-queried
    clock.advance(8 * 86400)
    search(c, end - timedelta(days=10), end)
    assert routes.catalog.call_count == 3

    # fetched after end + 7 d: permanent
    old_end = NOW - timedelta(days=30)
    search(c, old_end - timedelta(days=10), old_end)
    assert routes.catalog.call_count == 4
    clock.advance(365 * 86400)
    search(c, old_end - timedelta(days=10), old_end)
    assert routes.catalog.call_count == 4


ERROR_CASES = [
    ("token_401", "token", httpx.Response(401), "AuthError"),
    ("token_500", "token", httpx.Response(500), "AuthError"),
    ("catalog_500", "catalog", httpx.Response(500), "ApiError"),
    ("catalog_401x2", "catalog", httpx.Response(401), "AuthError"),
    ("process_500", "process", httpx.Response(500), "ApiError"),
    ("process_400", "process", httpx.Response(400, text="bad request"), "ApiError"),
    ("process_html", "process", httpx.Response(200, text="<html>", headers={"content-type": "text/html"}), "ApiError"),
    ("process_not_png", "process", httpx.Response(200, content=b"nope", headers={"content-type": "image/png"}), "ApiError"),
    ("process_timeout", "process", httpx.ConnectTimeout("t"), "ApiError"),
]


@pytest.mark.parametrize("name,route,effect,exc", ERROR_CASES, ids=[c[0] for c in ERROR_CASES])
def test_api_errors_degrade(routes, make_client, store, tmp_path, caplog, name, route, effect, exc):
    getattr(routes, route).side_effect = [effect] * 3 if not isinstance(effect, Exception) else effect
    caplog.set_level(logging.INFO, logger=LOGGER)
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client()) == []
    assert f"chip skipped: {exc}" in caplog.text
    assert not [p for p in (tmp_path / "evidence").rglob("*") if p.is_file()]


def test_budget_and_empty_catalog_degrade(routes, make_client, store, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    c = make_client(config=ChipConfig(total_budget_s=0))
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=c) == []
    assert "chip budget of 0 s exhausted" in caplog.text
    assert routes.calls() == (0, 0, 0)

    caplog.clear()
    routes.catalog.respond(200, json={"features": []})
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client()) == []
    assert "no usable sentinel-2-l2a scene for EKCH" in caplog.text and "scenes seen=0" in caplog.text
    assert not [p for p in (tmp_path / "evidence").rglob("*") if p.is_file()]


def test_retry_after(routes, make_client, store, sleeps):
    ok = httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
    routes.process.side_effect = [httpx.Response(429, headers={"Retry-After": "2"}), ok]
    assert len(fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client())) == 1
    assert sleeps == [2.0]

    sleeps.clear()
    routes.process.side_effect = [
        httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        ok,
    ]
    assert len(fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client(cache_dir=None))) == 1
    assert sleeps == [1.0]


def test_secrets_not_leaked(routes, make_client, store, caplog):
    caplog.set_level(logging.DEBUG)
    c = make_client()
    routes.process.side_effect = [httpx.Response(500)] * 2
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=c) == []
    routes.process.side_effect = None
    routes.process.respond(200, content=PNG, headers={"content-type": "image/png"})
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=c)
    routes.token.respond(500)
    bad = make_client(cache_dir=None)
    with pytest.raises(cop.AuthError) as ei:
        bad.get_token()
    form = routes.token.calls[0].request.content.decode()
    for secret in (SECRET, TOKEN, form):
        assert secret not in caplog.text
        assert secret not in repr(c)
        assert secret not in str(ei.value)
    assert SECRET not in repr(bad)


def test_credentials_and_arguments(routes, make_client, store, caplog):
    assert CopernicusClient.from_settings(Settings(_env_file=None)) is not None
    s = Settings(_env_file=None, CDSE_CLIENT_ID=CID, CDSE_CLIENT_SECRET=SECRET)
    ok = CopernicusClient.from_settings(s)
    assert ok._id == CID and ok._secret == SECRET

    caplog.set_level(logging.INFO, logger=LOGGER)
    nocreds = make_client(creds=False)
    assert fetch_chips(store, when=WHEN, airfield="EKCH", client=nocreds) == []
    assert "CDSE credentials not set" in caplog.text
    assert routes.calls() == (0, 0, 0)

    # warm cache (first run with credentials), then offline without credentials
    fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client())
    calls = routes.calls()
    caplog.clear()
    chips = fetch_chips(store, when=WHEN, airfield="EKCH", client=make_client(creds=False))
    assert len(chips) == 1 and chips[0].cache_hit
    assert routes.calls() == calls
    assert "credentials" not in caplog.text

    for kw in (
        {},
        {"airfield": "EKCH", "point": (12.6, 55.6)},
        {"airfield": "XXXX"},
        {"point": (12.6, 85.0)},
    ):
        with pytest.raises(ValueError):
            fetch_chips(store, when=WHEN, client=nocreds, **kw)
    with pytest.raises(ValueError):
        fetch_chips(store, when=datetime(2025, 9, 22, 19, 0), airfield="EKCH", client=nocreds)


def test_cli(routes, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SECLAYER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CDSE_CLIENT_ID", CID)
    monkeypatch.setenv("CDSE_CLIENT_SECRET", SECRET)
    get_settings.cache_clear()

    assert main(["--airfield", "EKCH", "--time", "2025-09-22T19:00Z"]) == 0
    out = capsys.readouterr().out
    doc = json.loads(out)  # stdout is only the JSON
    chip = doc["chips"][0]
    assert chip["scene_id"] == BEST_ID and chip["cloud_cover_pct"] == 5.47
    assert os.path.exists(chip["image_path"])
    assert main(["--point", "12.656,55.6179", "--time", "2025-09-22T19:00:00+00:00"]) == 0
    capsys.readouterr()

    routes.catalog.respond(200, json={"features": []})
    assert main(["--airfield", "ENGM", "--time", "2025-09-22T19:00Z"]) == 1
    assert json.loads(capsys.readouterr().out) == {"chips": []}

    for argv in (
        ["--airfield", "XXXX", "--time", "2025-09-22T19:00Z"],
        ["--airfield", "EKCH", "--time", "2025-09-22T19:00"],
        ["--airfield", "EKCH", "--point", "1,2", "--time", "2025-09-22T19:00Z"],
        ["--time", "2025-09-22T19:00Z"],
        ["--airfield", "EKCH", "--time", "garbage"],
    ):
        assert main(argv) == 2
    capsys.readouterr()


def test_image_chip_allows_json_sidecar(store):
    kw = {"source": "copernicus-cdse", "captured_at": NOW}
    ev = store.put_json({"a": 1}, kind=EvidenceKind.image_chip, **kw)
    assert store.verify(ev) and ev.uri.endswith(".json")
    with pytest.raises(ValueError):
        store.put_bytes(b"{}", kind=EvidenceKind.track, ext="json", **kw)
