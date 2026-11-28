"""Static UI delivery and representative evidence path checks."""

import hashlib
import importlib.util
import json
import subprocess
import sys
import zipfile

import httpx
import respx
from fastapi.testclient import TestClient

from alertsapp.app import create_app
from alertsapp.settings import AlertsSettings
from alerts_fixtures import make_event


def test_ui_root_serves_static_entrypoint(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200 and "SECLAYER" in root.text
        for asset in ("/styles.css", "/app.js"):
            response = client.get(asset)
            assert response.status_code == 200


def test_ui_assets_are_in_built_wheel(tmp_path):
    if importlib.util.find_spec("hatchling") is None:
        import pytest
        pytest.skip("hatchling is not installed in the test environment")
    output = tmp_path / "dist"
    output.mkdir()
    subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(output.glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        for asset in ("index.html", "styles.css", "app.js"):
            assert f"alertsapp/static/{asset}" in names


def test_ui_contract_smoke():
    from pathlib import Path

    root = Path(__file__).parents[2] / "src" / "alertsapp" / "static"
    html = (root / "index.html").read_text()
    js = (root / "app.js").read_text()
    assert '<main id="main">' in html and 'aria-labelledby="feedTitle"' in html
    assert 'name="minScore"' in html and 'name="minConfidence"' in html
    assert "new EventSource('/api/stream')" in js and "addEventListener('alert'" in js
    assert all(path in js for path in ("/api/status", "/api/rules", "/api/alerts", "/api/sync"))
    assert "innerHTML" not in js and "http://" not in js and "https://" not in js
    assert "function renderTrack" in js and "function renderCoverage" in js
    assert "Track positions (schematic; no basemap)" in js


def test_ui_demo_fixture_exercises_evidence_views(tmp_path):
    track = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"registration": "XX-SYN01"},
         "geometry": {"type": "LineString", "coordinates": [[12.1, 55.2], [12.4, 55.5]]}},
    ]}
    coverage = {
        "schema": "airport_disruption_coverage@1", "airfield": "EKCH",
        "window": {"start": "2026-11-28T13:00:00Z", "end": "2026-11-28T15:00:00Z"},
        "weeks": 13, "covered_frac": 0.75, "complete": False,
        "baseline_sources": ["90-day hourly baseline"],
        "limits": ["Sampling gaps may undercount activity"],
        "hours": [{"hour": "2026-11-28T13:00:00Z", "covered_frac": 1, "complete": True, "n_samples": 4},
                  {"hour": "2026-11-28T14:00:00Z", "covered_frac": 0.5, "complete": False, "n_samples": 2}],
    }
    blobs = {"trk": json.dumps(track).encode(), "cov": json.dumps(coverage).encode(),
             "hit": b'{"hit":true}'}
    events = [
        make_event(type="watchlist_flight", summary="Synthetic demo XX-SYN01 track",
                   subject={"kind": "aircraft", "registration": "XX-SYN01", "icao24": "abc123"},
                   evidence=[{"id": "trk", "kind": "track", "source": "synthetic fixture", "sha256": hashlib.sha256(blobs["trk"]).hexdigest()},
                             {"id": "hit", "kind": "hit", "source": "synthetic fixture", "sha256": hashlib.sha256(blobs["hit"]).hexdigest()}],
                   provenance={"detector": "synthetic UI fixture", "synthetic": True}),
        make_event(type="airport_disruption", summary="Synthetic EKCH disruption fixture",
                   evidence=[{"id": "cov", "kind": "coverage", "source": "synthetic fixture", "sha256": hashlib.sha256(blobs["cov"]).hexdigest()}],
                   provenance={"detector": "synthetic UI fixture", "synthetic": True}),
    ]
    settings = AlertsSettings(data_dir=tmp_path, seed_demo_rules=True, layer_api_key="fixture-key")
    app = create_app(settings, start_sync=False)
    results = [app.state.engine.handle_event(event, source="webhook") for event in events]
    assert all(result.alerts for result in results)
    alert_ids = [result.alerts[0].id for result in results]
    assert "Synthetic" in app.state.alerts.get(alert_ids[0]).event["summary"]

    with respx.mock(base_url=settings.layer_url) as router:
        for event in events:
            for item in event["evidence"]:
                router.get(f"/v1/events/{event['id']}/evidence/{item['id']}").mock(
                    return_value=httpx.Response(200, content=blobs[item["id"]],
                                                headers={"content-type": "application/json"})
                )
        with TestClient(app) as client:
            page = client.get("/api/alerts?limit=50").json()
            assert {x["id"] for x in page["items"]} >= set(alert_ids)
            assert client.get(f"/api/alerts/{alert_ids[0]}").json()["event"]["provenance"]["synthetic"]
            for aid, ev_id, raw in ((alert_ids[0], "trk", blobs["trk"]), (alert_ids[0], "hit", blobs["hit"]), (alert_ids[1], "cov", blobs["cov"])):
                response = client.get(f"/api/alerts/{aid}/evidence/{ev_id}")
                assert response.status_code == 200 and response.content == raw
                assert response.headers["X-Sha256"] == hashlib.sha256(raw).hexdigest()


def test_board_static_assets_and_markup(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        for needle in ('id="boardPane"', 'id="viewBoard"', '/board-helpers.js', '/board.js'):
            assert needle in page.text
        assert page.text.index("/board-helpers.js") < page.text.index("/board.js") < page.text.index("/app.js")
        for path in ("/board.js", "/board-helpers.js"):
            assert client.get(path).status_code == 200


def _get(tmp_path, path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    with TestClient(app) as client:
        response = client.get(path)
        assert response.status_code == 200
        return response.text


def test_branding_neutral(tmp_path):
    text = _get(tmp_path, "/")
    assert "SECLAYER" in text and "Air &amp; Maritime alerts" in text
    assert "AIR OPS" not in text


def test_styles_sticky_board(tmp_path):
    css = _get(tmp_path, "/styles.css")
    assert "position:sticky" in css[css.index(".board-map-col{"):].split("}")[0]
    assert "overflow-y:auto" in css[css.index(".board-list-col{"):].split("}")[0]
    assert "min-width:0" in css[css.index(".board-list-col{"):].split("}")[0]


def test_app_js_groups_and_clears_loading(tmp_path):
    js = _get(tmp_path, "/app.js")
    assert "groupAlertsByEvent" in js and "new_ids" in js
    start = js.index("async function viewEvidence")
    end = js.index("function renderEvidenceObject")
    body = js[start:end]
    assert body.count("content.replaceChildren()") == 1
    assert body.index("content.replaceChildren()") < body.index("renderEvidenceObject(")
    assert "groupAlertsByEvent" in _get(tmp_path, "/board-helpers.js")


def test_flag_chip_markup(tmp_path):
    assert "flag-pill" in _get(tmp_path, "/app.js")
    assert ".flag-pill" in _get(tmp_path, "/styles.css")
