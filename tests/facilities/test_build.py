import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from seclayer.facilities import build as bld
from seclayer.facilities import overpass as op
from seclayer.facilities import store as store_mod
from seclayer.facilities.store import FacilityStore
from seclayer.facilities.testing import make_facility, write_facilities_parquet

FIX = Path(__file__).parents[1] / "fixtures" / "facilities"
NOW = datetime(2026, 11, 28, 18, 0, tzinfo=UTC)


def _load(name):
    return json.loads((FIX / name).read_text())["elements"]


DATA = {"hospital": _load("cz_hospitals_sample.json"), "police": _load("cz_police_sample.json"),
        "fire_station": _load("cz_fire_sample.json"), "helipad": _load("helipads_sample.json")}


def kind_of(ql: str) -> str:
    for needle, kind in (('"amenity"="hospital"', "hospital"), ('"amenity"="police"', "police"),
                         ('"amenity"="fire_station"', "fire_station"), ('"aeroway"="helipad"', "helipad")):
        if needle in ql:
            return kind
    raise AssertionError(ql)


class Net:
    """Fake transport: area queries return the fixtures, ring queries return `ring_data` (default: same)."""

    def __init__(self, fail=(), ring_data=None, empty=False):
        self.calls: list[str] = []
        self.fail = set(fail)  # (scope, kind) with scope in {"area", "ring"} or kind alone
        self.ring_data = ring_data
        self.empty = empty

    def __call__(self, url, ql, timeout_s):
        kind = kind_of(ql)
        scope = "ring" if "around:" in ql else "area"
        self.calls.append(f"{scope}:{kind}")
        if kind in self.fail or (scope, kind) in self.fail:
            return 502, b""
        data = [] if self.empty else (self.ring_data or DATA)[kind] if scope == "ring" else ([] if self.empty else DATA[kind])
        return 200, json.dumps({"version": 0.6, "elements": data}).encode()


def client(net, tmp_path, **kw):
    return op.OverpassClient(mirrors=("https://m0",), transport=net, sleep=lambda s: None, cache_dir=tmp_path / "facilities_raw",
                             max_attempts=2, **kw)


def registry(*sites):
    af = [SimpleNamespace(icao=c, lat=la, lon=lo) for c, la, lo in sites if len(c) == 4]
    pt = [SimpleNamespace(locode=c, lat=la, lon=lo) for c, la, lo in sites if len(c) == 5]
    return SimpleNamespace(list_airfields=lambda: af, list_ports=lambda: pt)


def run_build(tmp_path, net=None, **kw):
    net = net or Net()
    kw.setdefault("rings", False)
    return net, bld.build(tmp_path, client=client(net, tmp_path), now=lambda: NOW, **kw)


def test_build_area_only_writes_parquet_and_meta(tmp_path):
    net, res = run_build(tmp_path)
    assert (tmp_path / "facilities.parquet").exists() and (tmp_path / "facilities_meta.json").exists()
    assert res.total > 40 and res.skipped_parts == []
    assert sorted(net.calls) == ["area:fire_station", "area:helipad", "area:hospital", "area:police"]
    s = FacilityStore(tmp_path / "facilities.parquet")
    assert len(s) == res.total
    motol = s.get("osm-relation-13062842")
    assert motol.kind == "hospital" and motol.subtype == "university"


def test_parquet_schema_columns_and_types(tmp_path):
    run_build(tmp_path)
    df = pl.read_parquet(tmp_path / "facilities.parquet")
    assert dict(df.schema) == {k: v for k, v in store_mod.SCHEMA.items()}
    assert df.schema["specialities"] == pl.List(pl.Utf8) and df.schema["beds"] == pl.Int32
    assert df.schema["source_retrieved_at"] == pl.Datetime("us", "UTC")
    assert set(df["region_ids"].explode().unique()) == {"area:CZ"}


def test_rows_sorted_by_id(tmp_path):
    run_build(tmp_path)
    ids = pl.read_parquet(tmp_path / "facilities.parquet")["id"].to_list()
    assert ids == sorted(ids)


def test_helipad_join_in_build(tmp_path):
    net = Net()
    run_build(tmp_path, net)
    # helipad at Motol area sample (50.0766, 14.3280) is near no fixture hospital; every hospital has a bool
    df = pl.read_parquet(tmp_path / "facilities.parquet").filter(pl.col("kind") == "hospital")
    assert df["helipad"].null_count() == 0


def test_build_with_rings_dedupes_overlapping_regions(tmp_path):
    reg = registry(("EKCH", 55.618, 12.656))
    _, base = run_build(tmp_path / "a")
    net, res = run_build(tmp_path / "b", rings=True, registry=reg)
    assert res.total == base.total  # ring returned the same elements: all deduped by id
    ids = {r["id"] for r in res.regions}
    assert ids == {"area:CZ", "ring:EKCH:50"}
    df = pl.read_parquet(tmp_path / "b" / "facilities.parquet")
    assert all(sorted(r) == ["area:CZ", "ring:EKCH:50"] for r in df["region_ids"].to_list())
    assert sum(c.startswith("ring:") for c in net.calls) == 4


def test_sites_within_1km_share_ring_but_20km_apart_get_two_rings():
    reg = registry(("EKCH", 55.6181, 12.6561), ("DKXX", 55.6200, 12.6600), ("DKYY", 55.80, 12.90), ("FIHEL", 60.17, 24.94))
    regions = bld.plan_regions("CZ", True, 50, reg)
    rings = [r for r in regions if r.kind == "ring"]
    assert [r.id for r in rings] == ["ring:EKCH:50", "ring:DKYY:50", "ring:FIHEL:50"]
    assert rings[0].sites == ["EKCH", "DKXX"] and rings[1].sites == ["DKYY"]
    assert regions[0].id == "area:CZ"
    assert len(bld.plan_regions("CZ", False, 50, reg)) == 1


def test_failed_part_exit_code_2_and_carry_over_of_previous_rows(tmp_path, monkeypatch):
    _, first = run_build(tmp_path)
    n_police = sum(1 for c in first.regions[0]["counts"].items() if c[0] == "police" for _ in range(c[1]))
    assert n_police > 0
    net = Net(fail={"police"})
    _, res = run_build(tmp_path, net, refresh=True)
    assert res.skipped_parts == ["area_CZ__police"]
    assert res.total == first.total  # old police rows carried over
    meta = json.loads((tmp_path / "facilities_meta.json").read_text())
    assert meta["regions"][0]["status"] == "partial" and meta["errors"][0]["part"] == "area_CZ__police"
    assert meta["last_error"]["part"] == "area_CZ__police"
    # via the CLI: exit code 2
    monkeypatch.setattr(op, "default_transport", Net(fail={"police"}))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert bld.main(["build", "--data-dir", str(tmp_path), "--no-rings", "--refresh"]) == 2


def test_empty_result_does_not_overwrite_existing_file(tmp_path, monkeypatch):
    run_build(tmp_path)
    before = (tmp_path / "facilities.parquet").read_bytes()
    with pytest.raises(bld.BuildEmptyError):
        run_build(tmp_path, Net(empty=True), refresh=True)
    assert (tmp_path / "facilities.parquet").read_bytes() == before
    monkeypatch.setattr(op, "default_transport", Net(empty=True))
    assert bld.main(["build", "--data-dir", str(tmp_path), "--no-rings", "--refresh"]) == 1


def test_atomic_write_leaves_no_tmp_on_success(tmp_path):
    run_build(tmp_path)
    assert not list(tmp_path.glob("*.tmp")) and not list((tmp_path / "facilities_raw").glob("*.tmp"))


def test_writer_exception_leaves_old_file_intact_and_no_tmp(tmp_path, monkeypatch):
    run_build(tmp_path)
    before = (tmp_path / "facilities.parquet").read_bytes()

    def boom(self, file, *a, **k):
        Path(file).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(pl.DataFrame, "write_parquet", boom)
    with pytest.raises(OSError):
        run_build(tmp_path, refresh=True)
    assert (tmp_path / "facilities.parquet").read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_meta_contents(tmp_path):
    _, res = run_build(tmp_path)
    meta = json.loads((tmp_path / "facilities_meta.json").read_text())
    assert meta["schema"] == 1 and meta["built_at"] == "2026-11-28T18:00:00Z" and meta["ring_km"] == 50
    assert meta["retrieved_at"].endswith("Z") and meta["errors"] == [] and meta["last_error"] is None
    assert meta["total"] == res.total
    region = meta["regions"][0]
    assert region["id"] == "area:CZ" and region["kind"] == "area" and region["status"] == "ok" and region["country"] == "CZ"
    assert set(region["counts"]) == {"hospital", "police", "fire_station"}
    assert meta["counts"]["hospital"]["CZ"] > 0
    assert "??" in meta["counts"]["police"]  # the Dresden station has no country
    assert sum(sum(v.values()) for v in meta["counts"].values()) == meta["total"]
    assert meta["sources"][0]["license"] == "ODbL"


def test_partial_response_not_cached_and_refetched_next_run(tmp_path):
    part = json.dumps({"remark": "runtime error: out of memory", "elements": DATA["police"][:3]}).encode()

    def partial_net(url, ql, t):
        if kind_of(ql) == "police":
            return 200, part
        return Net()(url, ql, t)

    res = bld.build(tmp_path, rings=False, client=client(partial_net, tmp_path), now=lambda: NOW)
    meta = json.loads((tmp_path / "facilities_meta.json").read_text())
    assert meta["regions"][0]["status"] == "partial" and res.skipped_parts == []
    assert not (tmp_path / "facilities_raw" / "area_CZ__police.json").exists()
    net = Net()
    bld.build(tmp_path, rings=False, client=client(net, tmp_path), now=lambda: NOW)
    assert net.calls == ["area:police"]  # only the uncached part is refetched


def test_cli_stats_output(tmp_path, capsys):
    run_build(tmp_path)
    capsys.readouterr()
    assert bld.main(["stats", "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "retrieved_at:" in out and "area:CZ" in out and "kind x country" in out and "CZ" in out
    assert "subtype distribution" in out and "  hospital: " in out and "university=" in out


def test_cli_stats_no_file_exit_1(tmp_path):
    assert bld.main(["stats", "--data-dir", str(tmp_path)]) == 1


def test_no_rings_flag(tmp_path, monkeypatch):
    net = Net()
    monkeypatch.setattr(op, "default_transport", net)
    assert bld.main(["build", "--data-dir", str(tmp_path), "--no-rings"]) == 0
    assert all(c.startswith("area:") for c in net.calls) and len(net.calls) == 4


def test_refresh_flag_refetches(tmp_path):
    run_build(tmp_path)
    net = Net()
    bld.build(tmp_path, rings=False, client=client(net, tmp_path), now=lambda: NOW)
    assert net.calls == []
    bld.build(tmp_path, rings=False, refresh=True, client=client(net, tmp_path), now=lambda: NOW)
    assert len(net.calls) == 4


def test_kinds_option_carries_over_other_kinds(tmp_path):
    _, first = run_build(tmp_path)
    net = Net()
    res = bld.build(tmp_path, rings=False, kinds=["hospital"], refresh=True, client=client(net, tmp_path), now=lambda: NOW)
    assert sorted(net.calls) == ["area:helipad", "area:hospital"]
    assert res.total == first.total


def test_merge_into_replaces_region_rows(tmp_path):
    path = tmp_path / "facilities.parquet"
    a = make_facility(id="osm-way-1", name="A", point=(14.0, 50.0))
    write_facilities_parquet(path, [a])  # region_ids == ["test"]
    b = make_facility(id="osm-way-2", name="B", point=(15.0, 50.5))
    assert bld.merge_into(path, [b], "ring:X:50", NOW) == 1
    c = make_facility(id="osm-way-3", name="C", point=(16.0, 50.5))
    assert bld.merge_into(path, [c, a], "ring:X:50", NOW) == 2
    rows = {f.id: r for f, r in bld.read_rows(path)}
    assert set(rows) == {"osm-way-1", "osm-way-3"}  # B (only in the replaced ring) is gone
    assert sorted(rows["osm-way-1"]) == ["ring:X:50", "test"] and rows["osm-way-3"] == ["ring:X:50"]


def test_fetch_ring_returns_tagged_elements_and_raises_on_failure(tmp_path):
    net = Net()
    els = bld.fetch_ring(client(net, tmp_path), 50.0, 14.0, 50, key="ring:T:50")
    assert {e["_kind"] for e in els} == {"hospital", "police", "fire_station", "helipad"}
    assert (tmp_path / "facilities_raw" / "ring_T_50__hospital.json").exists()
    with pytest.raises(op.OverpassError):
        bld.fetch_ring(client(Net(fail={"police"}), tmp_path), 50.0, 14.0, 50, key="ring:U:50")
