import os
from datetime import UTC, datetime

import polars as pl
import pytest

from seclayer.ingest.ais.normalize import STATIC_SCHEMA, empty_static
from seclayer.ingest.ais.writer import merge_static, read_static, static_path, write_static_atomic


def row(mmsi, ts, **kw):
    d = {"mmsi": mmsi, "imo": None, "name": None, "callsign": None, "ship_type": None, "destination": None,
         "draught_m": None, "updated_at": datetime(2026, 11, 28, 12, ts, tzinfo=UTC)}
    d.update(kw)
    return d


def df(*rows):
    return pl.DataFrame(list(rows), schema=STATIC_SCHEMA)


def test_merge_keeps_latest_per_mmsi():
    old = df(row("230000001", 5, name="OLD"), row("230000002", 5, name="B"))
    new = df(row("230000001", 9, name="NEW"), row("230000003", 1, name="C"))
    out = merge_static(old, new)
    assert out["mmsi"].to_list() == ["230000001", "230000002", "230000003"]
    assert out["name"].to_list() == ["NEW", "B", "C"]
    # tie: new wins
    assert merge_static(df(row("230000001", 5, name="OLD")), df(row("230000001", 5, name="NEW")))["name"][0] == "NEW"
    # older incoming row does not replace the newer stored one
    assert merge_static(df(row("230000001", 9, name="KEEP")), df(row("230000001", 2, name="STALE")))["name"][0] == "KEEP"


def test_merge_fills_imo_and_name_from_older():
    old = df(row("230000001", 5, imo="9285835", name="SHIP", callsign="AB1", ship_type=70, destination="HELSINKI",
                 draught_m=5.0))
    new = df(row("230000001", 9))
    r = merge_static(old, new).row(0, named=True)
    assert (r["imo"], r["name"], r["callsign"], r["ship_type"]) == ("9285835", "SHIP", "AB1", 70)
    assert r["destination"] is None and r["draught_m"] is None
    assert merge_static(empty_static(), empty_static()).schema == STATIC_SCHEMA


def test_static_roundtrip_atomic(tmp_path, monkeypatch):
    a = df(row("230000001", 5, name="A"))
    write_static_atomic(a, tmp_path)
    assert read_static(tmp_path).equals(a) and read_static(tmp_path).schema == STATIC_SCHEMA

    def boom(*x):
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_static_atomic(df(row("230000001", 9, name="B")), tmp_path)
    monkeypatch.undo()
    assert read_static(tmp_path)["name"].to_list() == ["A"]
    assert [p.name for p in static_path(tmp_path).parent.iterdir()] == ["static.parquet"]


def test_read_static_missing_or_corrupt(tmp_path):
    assert read_static(tmp_path).is_empty()
    static_path(tmp_path).parent.mkdir(parents=True)
    static_path(tmp_path).write_bytes(b"not parquet")
    r = read_static(tmp_path)
    assert r.is_empty() and r.schema == STATIC_SCHEMA


def test_read_static_ignores_stale_tmp(tmp_path):
    write_static_atomic(df(row("230000001", 5, name="A")), tmp_path)
    (static_path(tmp_path).parent / ".static.parquet.tmp").write_bytes(b"junk")
    assert read_static(tmp_path)["name"].to_list() == ["A"]
