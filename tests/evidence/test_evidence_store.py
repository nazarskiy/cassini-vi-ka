import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

import seclayer.evidence.store as store_mod
from seclayer.config import Settings
from seclayer.evidence import (
    EvidenceIntegrityError,
    EvidenceNotFound,
    EvidenceStore,
    InvalidEvidenceUri,
    canonical_json_bytes,
    find_evidence,
    make_uri,
    media_type_for_uri,
    number_evidence,
    parse_uri,
)
from seclayer.models import EvidenceKind
from seclayer.testing import make_event

NOW = datetime(2026, 11, 28, 14, 4, 50, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\n" + b"fakebody"
KW = {"source": "adsb.lol", "captured_at": NOW}


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path / "ev")


def files(root):
    return [p for p in root.rglob("*") if p.is_file()]


def _put_bytes(s):
    d = b'{"a":1}'
    return d, "json", "application/json", s.put_bytes(d, kind=EvidenceKind.coverage, ext="json", **KW)


def _put_json(s):
    d = canonical_json_bytes({"type": "Feature"})
    return d, "geojson", "application/geo+json", s.put_json(
        {"type": "Feature"}, kind=EvidenceKind.watchlist_hit, ext="geojson", **KW
    )


def _put_png(s):
    return PNG, "png", "image/png", s.put_png(PNG, **KW)


@pytest.mark.parametrize("put", [_put_bytes, _put_json, _put_png])
def test_roundtrip_put_paths(store, put):
    data, ext, media, ev = put(store)
    sha = hashlib.sha256(data).hexdigest()
    assert ev.sha256 == sha
    assert ev.uri == f"evidence:sha256/{sha}.{ext}"
    assert (store.root / sha[:2] / f"{sha}.{ext}").read_bytes() == data
    assert store.open(ev) == (data, media)
    assert store.verify(ev) is True
    dumped = ev.model_dump(mode="json")
    assert set(dumped) == {"id", "kind", "uri", "sha256", "source", "captured_at"}
    assert dumped["captured_at"].endswith("Z")


def test_canonical_json(store):
    a = store.put_json({"b": 1, "a": 2}, kind=EvidenceKind.coverage, **KW)
    b = store.put_json({"a": 2, "b": 1}, kind=EvidenceKind.coverage, **KW)
    assert a.sha256 == b.sha256
    assert store.open(a)[0] == b'{"a":2,"b":1}'
    c = store.put_json({"t": NOW}, kind=EvidenceKind.coverage, **KW)
    assert store.open(c)[0] == b'{"t":"2026-11-28T14:04:50.000Z"}'
    with pytest.raises(ValueError):
        store.put_json({"t": datetime(2026, 1, 1)}, kind=EvidenceKind.coverage, **KW)
    with pytest.raises(ValueError):
        store.put_json({"x": float("nan")}, kind=EvidenceKind.coverage, **KW)


def test_idempotent_put(store):
    d = b'{"a":1}'
    e1 = store.put_bytes(d, kind=EvidenceKind.coverage, ext="json", **KW)
    path = store.resolve(e1.uri)
    m1 = path.stat().st_mtime_ns
    e2 = store.put_bytes(
        d, kind=EvidenceKind.coverage, ext="json", source="other", captured_at=NOW, evidence_id="ev2"
    )
    assert path.stat().st_mtime_ns == m1
    assert e1 != e2 and e1.uri == e2.uri and e1.sha256 == e2.sha256
    assert len(files(store.root)) == 1
    store.put_bytes(d, kind=EvidenceKind.coverage, ext="geojson", **KW)
    assert len(files(store.root)) == 2


@pytest.mark.parametrize(
    "data,kind,ext,kw,exc",
    [
        (b"notpng", EvidenceKind.image_chip, "png", {}, ValueError),
        (b"{nope", EvidenceKind.coverage, "json", {}, ValueError),
        (b"\xff\xfe", EvidenceKind.coverage, "json", {}, ValueError),
        (b"", EvidenceKind.coverage, "json", {}, ValueError),
        (b'{"a":1}', EvidenceKind.coverage, "json", {"_max": 5}, ValueError),
        (PNG, EvidenceKind.track, "png", {}, ValueError),
        (b"{}", EvidenceKind.image_chip, "json", {}, ValueError),
        (b"{}", EvidenceKind.coverage, "txt", {}, ValueError),
        (b"{}", EvidenceKind.coverage, "json", {"captured_at": datetime(2026, 1, 1)}, ValidationError),
        (b"{}", EvidenceKind.coverage, "json", {"evidence_id": "bad id"}, ValidationError),
    ],
)
def test_rejects_before_writing(store, monkeypatch, data, kind, ext, kw, exc):
    kw = dict(kw)
    if "_max" in kw:
        monkeypatch.setattr(store_mod, "MAX_EVIDENCE_BYTES", kw.pop("_max"))
    args = {**KW, **kw}
    with pytest.raises(exc):
        store.put_bytes(data, kind=kind, ext=ext, **args)
    assert files(store.root) == []


@pytest.mark.parametrize("case", ["tamper", "replace", "missing", "mismatch"])
def test_integrity_failures(store, case):
    ev = store.put_bytes(b'{"a":1}', kind=EvidenceKind.coverage, ext="json", **KW)
    path = store.resolve(ev.uri)
    err = EvidenceIntegrityError
    if case == "tamper":
        path.write_bytes(path.read_bytes() + b" ")
    elif case == "replace":
        path.write_bytes(b'{"a":2}')
    elif case == "missing":
        path.unlink()
        err = EvidenceNotFound
    else:
        ev = ev.model_copy(update={"sha256": "0" * 64})
    assert store.verify(ev) is False
    with pytest.raises(err):
        store.open(ev)


def test_put_heals_corrupt_file(store):
    d = b'{"a":1}'
    ev = store.put_bytes(d, kind=EvidenceKind.coverage, ext="json", **KW)
    store.resolve(ev.uri).write_bytes(b"garbage")
    assert store.verify(ev) is False
    store.put_bytes(d, kind=EvidenceKind.coverage, ext="json", **KW)
    assert store.resolve(ev.uri).read_bytes() == d
    assert store.verify(ev) is True


A64 = "a" * 64


@pytest.mark.parametrize(
    "uri",
    [
        "",
        "http://x/a.png",
        "evidence:sha256/../../etc/passwd",
        f"evidence:sha256/{'A' * 64}.json",
        f"evidence:sha256/{'a' * 63}.json",
        f"evidence:sha256/{A64}.exe",
        f"evidence:sha256/{A64}.json/x",
        f"evidence:sha256/{A64}.json\n",
    ],
)
def test_malformed_uris(store, uri):
    for fn in (store.resolve, parse_uri, media_type_for_uri):
        with pytest.raises(InvalidEvidenceUri):
            fn(uri)
    ev = store.put_bytes(b"{}", kind=EvidenceKind.coverage, ext="json", **KW)
    assert store.verify(ev.model_copy(update={"uri": uri})) is False


def test_make_uri_and_resolve_pure(store):
    with pytest.raises(InvalidEvidenceUri):
        make_uri("xyz", "json")
    with pytest.raises(InvalidEvidenceUri):
        make_uri(A64, "exe")
    uri = make_uri(A64, "json")
    assert parse_uri(uri) == (A64, "json")
    assert media_type_for_uri(uri) == "application/json"
    assert store.resolve(uri) == store.root / "aa" / f"{A64}.json"
    assert files(store.root) == [] and list(store.root.iterdir()) == []


def test_atomic_write_failure(store, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.put_bytes(b"{}", kind=EvidenceKind.coverage, ext="json", **KW)
    assert files(store.root) == []


def test_concurrent_writers(store):
    barrier = threading.Barrier(16)

    def put(i):
        barrier.wait()
        data = b'{"same":1}' if i < 8 else b'{"n":%d}' % i
        return store.put_bytes(data, kind=EvidenceKind.coverage, ext="json", **KW)

    with ThreadPoolExecutor(16) as ex:
        evs = list(ex.map(put, range(16)))
    assert len(files(store.root)) == 9
    assert all(store.verify(e) for e in evs)


def test_number_and_find_evidence(store):
    items = [
        store.put_bytes(f'{{"n":{i}}}'.encode(), kind=EvidenceKind.coverage, ext="json", **KW)
        for i in range(3)
    ]
    out = number_evidence(items)
    assert [e.id for e in out] == ["ev1", "ev2", "ev3"]
    assert [e.id for e in number_evidence(items, start=3)] == ["ev3", "ev4", "ev5"]
    assert [(e.uri, e.sha256) for e in out] == [(e.uri, e.sha256) for e in items]
    assert [e.id for e in items] == ["ev1"] * 3
    event = make_event(evidence=out)
    assert find_evidence(event, "ev2") == out[1]
    assert find_evidence(event, "ev9") is None


def test_from_settings(tmp_path):
    s = EvidenceStore.from_settings(Settings(data_dir=tmp_path))
    assert s.root == tmp_path.resolve() / "evidence"
    assert s.root.is_dir()
