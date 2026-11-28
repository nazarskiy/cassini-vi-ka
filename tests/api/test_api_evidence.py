import logging
from datetime import UTC, datetime

import pytest

from seclayer.models import EvidenceKind, new_event_id
from seclayer.testing import make_event

NOW = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
GEOJSON = b'{"type":"FeatureCollection","features":[]}'
JSON = b'{"hit":true}'
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _put(app, data, kind, ext):
    return app.state.evidence_store.put_bytes(data, kind=kind, ext=ext, source="test", captured_at=NOW)


def _seed_with(app, seed, ev):
    event = make_event(evidence=[ev])
    seed(app, [event])
    return event


@pytest.mark.parametrize(
    "data,kind,ext,media",
    [
        (JSON, EvidenceKind.watchlist_hit, "json", "application/json"),
        (GEOJSON, EvidenceKind.track, "geojson", "application/geo+json"),
        (PNG, EvidenceKind.image_chip, "png", "image/png"),
    ],
    ids=["json", "geojson", "png"],
)
def test_evidence_download_headers(client, app, seed, data, kind, ext, media):
    ev = _put(app, data, kind, ext)
    event = _seed_with(app, seed, ev)
    r = client.get(f"/v1/events/{event.id}/evidence/{ev.id}")
    assert r.status_code == 200
    assert r.content == data
    assert r.headers["content-type"] == media
    assert r.headers["x-sha256"] == ev.sha256
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "cache-control" in r.headers


@pytest.mark.parametrize(
    "case,status,code",
    [
        ("unknown_event", 404, "event_not_found"),
        ("unknown_evidence", 404, "evidence_not_found"),
        ("file_missing", 404, "evidence_file_missing"),
        ("tampered", 500, "evidence_integrity_error"),
    ],
)
def test_evidence_error_matrix(client, app, seed, caplog, case, status, code):
    ev = _put(app, GEOJSON, EvidenceKind.track, "geojson")
    event = _seed_with(app, seed, ev)
    event_id, ev_id = event.id, ev.id
    path = app.state.evidence_store.resolve(ev.uri)
    if case == "unknown_event":
        event_id = new_event_id(datetime(2026, 12, 1, tzinfo=UTC))
    elif case == "unknown_evidence":
        ev_id = "ev9"
    elif case == "file_missing":
        path.unlink()
    else:
        path.write_bytes(GEOJSON + b"x")
    with caplog.at_level(logging.ERROR):
        r = client.get(f"/v1/events/{event_id}/evidence/{ev_id}")
    assert r.status_code == status
    assert r.json()["detail"]["code"] == code
    if case == "tampered":
        assert GEOJSON not in r.content
        assert any(rec.levelno == logging.ERROR for rec in caplog.records)
