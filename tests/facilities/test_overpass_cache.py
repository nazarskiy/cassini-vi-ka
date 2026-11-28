import json

import pytest

from seclayer.facilities import overpass as op
from .test_overpass_client import OK, Fake, Sleeps


def mk(tmp_path, transport, **kw):
    return op.OverpassClient(mirrors=("https://m0/api",), transport=transport, sleep=Sleeps(), cache_dir=tmp_path / "raw", jitter=0.0, **kw)


def test_cache_written_atomically_and_reused_without_transport_call(tmp_path):
    tr = Fake((200, OK))
    c = mk(tmp_path, tr)
    first = c.run("Q", cache_key="area:CZ__hospital")
    f = tmp_path / "raw" / "area_CZ__hospital.json"
    entry = json.loads(f.read_text())
    assert set(entry) == {"fetched_at", "mirror", "query_sha256", "response"}
    assert entry["fetched_at"].endswith("Z") and entry["mirror"] == "https://m0/api"
    assert not list((tmp_path / "raw").glob("*.tmp"))
    tr2 = Fake((500, b""))
    second = mk(tmp_path, tr2).run("Q", cache_key="area:CZ__hospital")
    assert second == first and tr2.calls == []


def test_cache_ignored_when_query_hash_changes(tmp_path):
    c = mk(tmp_path, Fake((200, OK)))
    c.run("Q1", cache_key="k")
    tr = Fake((200, OK))
    mk(tmp_path, tr).run("Q2", cache_key="k")
    assert len(tr.calls) == 1


def test_refresh_bypasses_cache(tmp_path):
    mk(tmp_path, Fake((200, OK))).run("Q", cache_key="k")
    tr = Fake((200, OK))
    mk(tmp_path, tr).run("Q", cache_key="k", refresh=True)
    assert len(tr.calls) == 1


def test_corrupt_cache_treated_missing(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "k.json").write_text("{not json")
    tr = Fake((200, OK))
    assert mk(tmp_path, tr).run("Q", cache_key="k")["elements"]
    assert len(tr.calls) == 1
    json.loads((tmp_path / "raw" / "k.json").read_text())  # rewritten cleanly


def test_partial_response_is_never_cached(tmp_path):
    part = json.dumps({"remark": "runtime error: out of memory", "elements": [{"type": "node", "id": 5}]}).encode()
    c = mk(tmp_path, Fake((200, part)), max_attempts=2)
    with pytest.raises(op.PartialResponse):
        c.run("Q", cache_key="k")
    assert not (tmp_path / "raw" / "k.json").exists()
    tr = Fake((200, OK))
    mk(tmp_path, tr).run("Q", cache_key="k")
    assert len(tr.calls) == 1


def test_failure_leaves_no_cache_and_no_tmp(tmp_path):
    c = mk(tmp_path, Fake((502, b"")), max_attempts=2)
    with pytest.raises(op.OverpassError):
        c.run("Q", cache_key="k")
    assert not list((tmp_path / "raw").glob("*")) if (tmp_path / "raw").exists() else True


def test_resume_after_partial_build(tmp_path, monkeypatch):
    from . import test_build as tb

    first = tb.Net(fail={"police", "fire_station"})
    cl = tb.client(first, tmp_path)
    res = tb.bld.build(tmp_path, rings=False, client=cl, now=lambda: tb.NOW)
    assert sorted(res.skipped_parts) == ["area_CZ__fire_station", "area_CZ__police"]
    monkeypatch.setattr(tb.op, "default_transport", first)
    monkeypatch.setattr(tb.time, "sleep", lambda s: None)
    assert tb.bld.main(["build", "--data-dir", str(tmp_path), "--no-rings"]) == 2
    second = tb.Net()
    res2 = tb.bld.build(tmp_path, rings=False, client=tb.client(second, tmp_path), now=lambda: tb.NOW)
    assert res2.skipped_parts == []
    assert sorted(second.calls) == ["area:fire_station", "area:police"]  # only the two missing parts
