import json
from datetime import timedelta

import pytest

from seclayer.hazards import fetch as fetch_mod
from seclayer.hazards.fetch import run_fetch
from seclayer.hazards.store import HazardStore, read_records
from seclayer.hazards.testing import make_hazard, write_hazards_parquet

from .fakes import CEMS_LIST, EFFIS_HOST, GDACS_LIST, NOW, FakeTransport, load_bytes, make_http, standard_transport


def go(tmp_path, t=None, now=NOW, **kw):
    return run_fetch(tmp_path, http=make_http(t or standard_transport()), now=lambda: now, **kw)


def meta(tmp_path):
    return json.loads((tmp_path / "hazards_meta.json").read_text())


def rows(tmp_path):
    return {r.hazard.id: r for r in read_records(tmp_path / "hazards.parquet", NOW)}


def failing(t: FakeTransport, match: str) -> FakeTransport:
    """Same routes, but `match` answers 500 (inserted first so it wins)."""
    t.routes.insert(0, (match, (500, b"boom")))
    return t


def test_run_fetch_writes_parquet_and_meta(tmp_path):
    res = go(tmp_path)
    assert {n: r.status for n, r in res.sources.items()} == {"effis": "ok", "gdacs": "ok", "cems": "ok"}
    got = rows(tmp_path)
    assert res.total == len(got) == 6 + 6 + 4
    m = meta(tmp_path)
    assert m["schema"] == 1 and m["total"] == 16 and m["fetched_at"] == "2026-11-29T10:00:00Z"
    assert m["bbox"] == [-25.0, 34.0, 45.0, 72.0] and m["max_age_days"] == 90
    assert m["sources"]["effis"]["status"] == "ok" and m["sources"]["effis"]["count"] == 6
    assert m["sources"]["gdacs"]["count"] == 6 and m["sources"]["cems"]["count"] == 4
    assert m["sources"]["effis"]["last_ok_at"] == "2026-11-29T10:00:00Z" and m["sources"]["effis"]["error"] is None
    assert m["counts"]["by_kind"] == {"burnt_area": 6, "flood": 4 + 1, "wildfire": 2 + 2, "other": 1}
    assert sum(m["counts"]["by_status"].values()) == 16
    assert len(m["attribution"]) == 3
    store = HazardStore(tmp_path / "hazards.parquet", now=lambda: NOW)
    assert len(store) == 16 and store.coverage()["retrieved_at"] == "2026-11-29T10:00:00Z"


def test_failed_source_keeps_previous_rows_and_meta_error(tmp_path):
    go(tmp_path)
    later = NOW + timedelta(minutes=15)
    res = go(tmp_path, failing(standard_transport(), EFFIS_HOST), now=later)
    assert res.sources["effis"].status == "failed" and res.sources["gdacs"].status == "ok"
    assert sum(1 for i in rows(tmp_path) if i.startswith("effis-")) == 6  # kept
    m = meta(tmp_path)["sources"]["effis"]
    assert m["status"] == "failed" and "effis" in m["error"] and m["count"] == 6
    assert m["fetched_at"] == "2026-11-29T10:15:00Z"


def test_last_ok_at_carried_over(tmp_path):
    go(tmp_path)
    go(tmp_path, failing(standard_transport(), GDACS_LIST), now=NOW + timedelta(minutes=15))
    m = meta(tmp_path)["sources"]
    assert m["gdacs"]["status"] == "failed" and m["gdacs"]["last_ok_at"] == "2026-11-29T10:00:00Z"
    assert m["effis"]["last_ok_at"] == "2026-11-29T10:15:00Z"


def test_ok_empty_source_replaces_rows_and_writes_empty_file(tmp_path):
    go(tmp_path, sources=("effis",))
    assert rows(tmp_path)
    t = FakeTransport().add(EFFIS_HOST, load_bytes("effis_empty.json"))
    res = go(tmp_path, t, sources=("effis",))
    assert res.sources["effis"].status == "ok" and res.total == 0
    assert (tmp_path / "hazards.parquet").exists() and rows(tmp_path) == {}
    store = HazardStore(tmp_path / "hazards.parquet", now=lambda: NOW)
    cov = store.coverage()
    assert len(store) == 0 and cov["total"] == 0 and cov["retrieved_at"] == "2026-11-29T10:00:00Z"
    m = meta(tmp_path)["sources"]
    assert m["effis"]["count"] == 0 and "gdacs" not in m  # disabled sources are not reported


def test_other_sources_rows_survive_an_ok_empty_source(tmp_path):
    go(tmp_path)
    t = standard_transport()
    t.routes.insert(0, (EFFIS_HOST, load_bytes("effis_empty.json")))
    go(tmp_path, t, now=NOW + timedelta(minutes=15))
    ids = rows(tmp_path)
    assert not any(i.startswith("effis-") for i in ids) and any(i.startswith("gdacs-") for i in ids)
    assert meta(tmp_path)["sources"]["cems"]["count"] == 4


def test_all_failed_no_file_writes_only_meta(tmp_path):
    t = FakeTransport()
    for m in (EFFIS_HOST, GDACS_LIST, CEMS_LIST):
        t.add(m, (500, b"boom"))
    res = go(tmp_path, t)
    assert all(r.status == "failed" for r in res.sources.values())
    assert not (tmp_path / "hazards.parquet").exists()
    m = meta(tmp_path)
    assert all(s["status"] == "failed" and s["last_ok_at"] is None and s["error"] for s in m["sources"].values())
    assert HazardStore(tmp_path / "hazards.parquet").coverage()["retrieved_at"] is None


def test_gdacs_page_failure_fails_the_whole_source(tmp_path):
    page = json.loads(load_bytes("gdacs_list_p1.json"))
    page["features"] = page["features"] * 20  # >= 100 features -> page 2 is requested
    t = FakeTransport()
    t.add(GDACS_LIST, lambda url, params: json.dumps(page).encode() if params["pagenumber"] == "1" else (503, b""))
    res = go(tmp_path, t, sources=("gdacs",))
    assert res.sources["gdacs"].status == "failed" and not (tmp_path / "hazards.parquet").exists()


def test_retention_drops_old_records(tmp_path):
    res = go(tmp_path, sources=("effis",), max_age_days=25)
    # cutoff is 4 Nov 10:00; EFFIS fire dates 1-3 Nov are dropped, 5, 7 and 11 Nov stay
    assert set(rows(tmp_path)) == {"effis-ba-871316", "effis-ba-871372", "effis-ba-871370"} and res.total == 3
    assert meta(tmp_path)["sources"]["effis"]["count"] == 3


def test_dedupe_by_id_newest_updated_wins(tmp_path):
    other = make_hazard(id="effis-ba-871176", name="newer duplicate", updated_at=NOW, source={"name": "GDACS"})
    write_hazards_parquet(tmp_path / "hazards.parquet", [other])
    go(tmp_path, sources=("effis",))
    got = rows(tmp_path)
    assert got["effis-ba-871176"].hazard.name == "newer duplicate"  # GDACS row (updated now) beats EFFIS (3 Nov)
    assert len(got) == 6


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fetch_mod, "_now", lambda: NOW)
    d = str(tmp_path / "ok")
    assert fetch_mod.main(["fetch", "--data-dir", d], http=make_http(standard_transport())) == 0
    out = capsys.readouterr().out
    assert "effis ok 6" in out and "gdacs ok 6" in out and "cems ok 4" in out
    d2 = str(tmp_path / "effis_fails")
    assert fetch_mod.main(["fetch", "--data-dir", d2], http=make_http(failing(standard_transport(), EFFIS_HOST))) == 2
    assert "effis failed" in capsys.readouterr().out
    d3 = str(tmp_path / "cems_fails")
    assert fetch_mod.main(["fetch", "--data-dir", d3], http=make_http(failing(standard_transport(), CEMS_LIST))) == 0
    d4 = str(tmp_path / "no_cems")
    t = standard_transport()
    assert fetch_mod.main(["fetch", "--data-dir", d4, "--no-cems"], http=make_http(t)) == 0
    assert not t.calls_to("rapidmapping")
    assert fetch_mod.main(["fetch", "--data-dir", d4, "--source", "effis", "--bbox", "0,0,1,1"],
                          http=make_http(standard_transport())) == 0
    assert fetch_mod.main(["fetch", "--data-dir", d4, "--bbox", "bad"]) == 1


def test_stats_command(tmp_path, monkeypatch, capsys):
    assert fetch_mod.main(["stats", "--data-dir", str(tmp_path)]) == 1
    monkeypatch.setattr(fetch_mod, "_now", lambda: NOW)
    fetch_mod.main(["fetch", "--data-dir", str(tmp_path)], http=make_http(standard_transport()))
    capsys.readouterr()
    assert fetch_mod.main(["stats", "--data-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["coverage"]["total"] == 16


def test_atomic_write_leaves_no_tmp_files(tmp_path):
    go(tmp_path)
    go(tmp_path, now=NOW + timedelta(minutes=15))
    assert not list(tmp_path.rglob("*.tmp"))
    assert {p.name for p in tmp_path.iterdir()} == {"hazards.parquet", "hazards_meta.json", "hazards_raw"}
