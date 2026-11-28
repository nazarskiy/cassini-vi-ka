import json
import os
import time
from pathlib import Path

import httpx
import polars as pl
import pytest

from devconsole import datainspect
from devconsole.app import create_app
from devconsole.datainspect import safe_child
from devconsole.settings import Settings


def _client(data_dir=None):
    app = create_app(Settings(layer_data_dir=data_dir) if data_dir else Settings())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8300")


def _tree(root: Path):
    return sorted(
        (str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*") if not p.is_symlink()
    )


async def test_data_inspector_unconfigured():
    async with _client() as c:
        for path in ("summary", "deliveries", "backtest"):
            r = await c.get(f"/console/api/data/{path}")
            assert r.status_code == 200 and r.json() == {"configured": False}


def _make_data(root: Path):
    (root / "events").mkdir(parents=True)
    pl.DataFrame({"a": [1, 2, 3]}).write_parquet(root / "events" / "part-0.parquet")
    pl.DataFrame({"a": [1, 2]}).write_parquet(root / "watchlist.parquet")
    (root / "watchlist.meta.json").write_text(json.dumps({"entities": 2}))
    (root / "evidence" / "x").mkdir(parents=True)
    (root / "evidence" / "x" / "a.json").write_text("{}")


async def test_data_summary(tmp_path):
    _make_data(tmp_path)
    async with _client(tmp_path) as c:
        j = (await c.get("/console/api/data/summary")).json()
    stores = {s["name"]: s for s in j["stores"]}
    assert [s["name"] for s in j["stores"]][:7] == [
        "events", "evidence", "states", "cache", "baselines", "deliveries", "backtest"]
    assert stores["events"]["files"] == 1 and stores["events"]["rows"] == 3
    assert stores["evidence"]["files"] == 1 and stores["evidence"]["bytes"] == 2
    assert stores["states"]["exists"] is False
    assert stores["watchlist.parquet"]["rows"] == 2 and stores["watchlist.meta.json"]["exists"]
    assert j["watchlist_meta"] == {"entities": 2} and j["configured"] is True


async def test_data_summary_row_budget(tmp_path, monkeypatch):
    _make_data(tmp_path)
    monkeypatch.setattr(datainspect, "ROW_BUDGET_S", 0.1)

    def slow(files):
        time.sleep(0.6)
        return 99

    monkeypatch.setattr(datainspect, "count_parquet_rows", slow)
    async with _client(tmp_path) as c:
        j = (await c.get("/console/api/data/summary")).json()
    ev = next(s for s in j["stores"] if s["name"] == "events")
    assert ev["rows"] is None and ev["rows_timeout"] is True


async def test_data_deliveries_tail_and_filters(tmp_path):
    d = tmp_path / "deliveries"
    d.mkdir()

    def rec(n, ev, sub, day):
        return json.dumps({"ts": f"2026-11-{day}T00:00:0{n}Z", "delivery_id": f"d{n}",
                           "subscription_id": sub, "event_id": ev, "attempt": 1,
                           "outcome": "delivered", "http_status": 200})

    (d / "deliveries-2026-11-27.jsonl").write_text(rec(1, "e1", "s1", 27) + "\n" + rec(2, "e2", "s2", 27) + "\n")
    (d / "deliveries-2026-11-28.jsonl").write_text(
        rec(3, "e1", "s2", 28) + "\nthis is corrupt\n" + rec(4, "e3", "s1", 28) + "\n" + rec(5, "e1", "s1", 28) + "\n")
    async with _client(tmp_path) as c:
        items = (await c.get("/console/api/data/deliveries")).json()["items"]
        assert [i["delivery_id"] for i in items] == ["d5", "d4", "d3", "d2", "d1"]
        assert set(items[0]) >= {"ts", "outcome", "retry_in_s", "elapsed_ms"}
        r = (await c.get("/console/api/data/deliveries?event_id=e1")).json()["items"]
        assert [i["delivery_id"] for i in r] == ["d5", "d3", "d1"]
        r = (await c.get("/console/api/data/deliveries?subscription_id=s2")).json()["items"]
        assert [i["delivery_id"] for i in r] == ["d3", "d2"]
        r = (await c.get("/console/api/data/deliveries?limit=2")).json()["items"]
        assert len(r) == 2
        assert (await c.get("/console/api/data/deliveries?limit=0")).status_code == 422


async def test_data_backtest_summary(tmp_path):
    f = tmp_path / "backtest" / "final"
    f.mkdir(parents=True)
    (f / "summary.json").write_text(json.dumps({
        "run_id": "r1", "schema_version": 1, "config": {"x": 1}, "metrics": {"m": 2},
        "limitations": ["l"], "controls": ["big"] * 100, "data_manifest": {"big": True},
        "events": [{"event_id": "e", "airfield": "EKCH", "status": "evaluated", "hit": "true",
                    "candidate_ids": "long", "signed_onset_offset_minutes": 30.0}],
    }))
    (f / "README.md").write_text("# readme")
    p = tmp_path / "backtest" / "perday-x"
    p.mkdir()
    (p / "summary.json").write_text("{not json")
    (tmp_path / "backtest" / "aaa").mkdir()
    async with _client(tmp_path) as c:
        runs = (await c.get("/console/api/data/backtest")).json()["runs"]
    assert [r["name"] for r in runs] == ["final", "aaa", "perday-x"]
    s = runs[0]["summary"]
    assert set(s) == {"run_id", "schema_version", "config", "metrics", "limitations", "events"}
    assert set(s["events"][0]) == set(datainspect.EVENT_KEYS) and s["events"][0]["hit"] == "true"
    assert runs[0]["docs"] == [{"name": "README.md", "text": "# readme"}]
    assert {x["name"] for x in runs[0]["files"]} == {"summary.json", "README.md"}
    assert runs[2]["summary"] is None and runs[1]["summary"] is None


def test_safe_child(tmp_path):
    (tmp_path / "ok").mkdir()
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    (tmp_path / "evil").symlink_to(outside)
    assert safe_child(tmp_path, "ok") == (tmp_path / "ok").resolve()
    for bad in ("../x", "/etc/passwd", "ok/../../x", "evil"):
        with pytest.raises(ValueError):
            safe_child(tmp_path, bad)


async def test_data_dir_traversal_rejected(tmp_path):
    root = tmp_path / "data"
    (root / "backtest").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "summary.json").write_text('{"run_id":"leak"}')
    (root / "backtest" / "evil").symlink_to(outside)
    (root / "backtest" / "real").mkdir()
    async with _client(root) as c:
        runs = (await c.get("/console/api/data/backtest")).json()["runs"]
        assert [r["name"] for r in runs] == ["real"]
        r = await c.get("/console/api/data/deliveries?event_id=../../x&subscription_id=/etc/passwd")
        assert r.status_code == 200 and r.json()["items"] == []


async def test_data_endpoints_never_write(tmp_path):
    _make_data(tmp_path)
    (tmp_path / "deliveries").mkdir()
    (tmp_path / "deliveries" / "deliveries-2026-11-28.jsonl").write_text("{}\n")
    (tmp_path / "backtest" / "final").mkdir(parents=True)
    (tmp_path / "backtest" / "final" / "summary.json").write_text("{}")
    before = _tree(tmp_path)
    async with _client(tmp_path) as c:
        for p in ("summary", "deliveries", "backtest"):
            assert (await c.get(f"/console/api/data/{p}")).status_code == 200
    assert _tree(tmp_path) == before
