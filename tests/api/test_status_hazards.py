"""The `hazards` feed row of /v1/status (T35b)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from seclayer.api.status import build_status

NOW = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_meta(data_dir, *, fetched=NOW - timedelta(minutes=5), sources=None):
    sources = sources or {
        "effis": {"status": "ok", "fetched_at": iso(fetched), "last_ok_at": iso(fetched), "count": 3, "error": None},
        "gdacs": {"status": "ok", "fetched_at": iso(fetched), "last_ok_at": iso(fetched - timedelta(minutes=1)),
                  "count": 1, "error": None},
    }
    (data_dir / "hazards_meta.json").write_text(json.dumps({"schema": 1, "fetched_at": iso(fetched), "sources": sources}))


def feeds(app, now=NOW):
    return build_status(app.state, now).feeds


def hz(app, now=NOW):
    return next((f for f in feeds(app, now) if f.name == "hazards"), None)


def test_feed_row_ok_with_meta(app, settings):
    write_meta(settings.data_dir)
    f = hz(app)
    assert (f.domain, f.last_error) == ("hazard", None)
    assert f.last_ok_at == NOW - timedelta(minutes=5)  # max over sources
    assert f.model_dump(mode="json")["domain"] == "hazard"


def test_feed_row_reports_failed_sources(app, settings):
    ok = iso(NOW - timedelta(hours=1))
    write_meta(settings.data_dir, sources={
        "effis": {"status": "ok", "last_ok_at": iso(NOW - timedelta(minutes=5))},
        "gdacs": {"status": "failed", "last_ok_at": ok, "error": "https://x: 503"},
        "cems": {"status": "failed", "last_ok_at": None, "error": "https://y: 500"},
    })
    app.state.hazards_runner = SimpleNamespace(alive=True)
    f = hz(app)
    assert f.last_error == "gdacs: https://x: 503; cems: https://y: 500"
    assert f.last_ok_at == NOW - timedelta(minutes=5)


def test_feed_row_absent_without_meta_and_runner(app):
    assert hz(app) is None
    (settings_dir := app.state.settings.data_dir / "hazards_meta.json").write_text("{not json")
    assert hz(app) is None and settings_dir.exists()  # corrupt meta never raises


def test_feed_no_status_yet_with_runner(app):
    app.state.hazards_runner = SimpleNamespace(alive=True)
    f = hz(app)
    assert f.last_ok_at is None and f.last_error == "no status yet" and f.domain == "hazard"


def test_feed_stale_without_runner(app, settings):
    write_meta(settings.data_dir, fetched=NOW - timedelta(minutes=50))
    f = hz(app)
    assert f.last_error == "hazards fetch not running" and f.last_ok_at == NOW - timedelta(minutes=50)
    app.state.hazards_runner = SimpleNamespace(alive=False)  # runner installed but thread dead
    assert hz(app).last_error == "hazards fetch not running"
    app.state.hazards_runner = SimpleNamespace(alive=True)  # runner alive: a slow source is not "not running"
    assert hz(app).last_error is None


def test_existing_feeds_unchanged_and_order(app, settings):
    before = [f.model_dump(mode="json") for f in feeds(app)]
    assert [f["name"] for f in before] == ["adsb", "digitraffic"]
    write_meta(settings.data_dir)
    after = [f.model_dump(mode="json") for f in feeds(app)]
    assert after[:2] == before and after[-1]["name"] == "hazards"
