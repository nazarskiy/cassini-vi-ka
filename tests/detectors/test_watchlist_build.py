import gzip
import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from seclayer.watchlist import (
    WATCHLIST_SCHEMA,
    build_watchlist,
    load_watchlist,
    normalize_registration,
    watchlist_hexes,
)
from seclayer.watchlist.build import (
    WatchlistError,
    load_aircraft_db,
    main,
    parse_airplane_lines,
    registration_alias,
    write_watchlist,
)

FIX = Path(__file__).parent.parent / "fixtures" / "watchlist"
ENT = FIX / "opensanctions_airplanes_sample.jsonl"
DB = FIX / "aircraft_db_sample.csv"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def df():
    entities, _ = parse_airplane_lines(ENT.read_text().splitlines())
    return build_watchlist(entities, load_aircraft_db(DB), retrieved_at=NOW, min_entities=1)


def rows(df, entity_id):
    return df.filter(pl.col("entity_id") == entity_id).to_dicts()


def test_normalise_and_alias():
    assert normalize_registration("ra-82011") == "RA82011"
    assert normalize_registration(" N 123 ab ") == "N123AB"
    assert normalize_registration("") is None and normalize_registration(None) is None
    assert registration_alias("RA82011") == "RF82011"
    assert registration_alias("RF82011") == "RA82011"
    assert registration_alias("EPICE") is None and registration_alias("RA1") is None


def test_parse_and_db_load(tmp_path):
    entities, malformed = parse_airplane_lines(ENT.read_text().splitlines())
    assert len(entities) == 7 and malformed == 1
    gz = tmp_path / "db.csv.gz"
    with gzip.open(gz, "wt") as f:
        f.write(DB.read_text())
    a, b = load_aircraft_db(DB), load_aircraft_db(gz)
    assert a == b
    assert "garbage line" not in "".join(a.by_hex)
    assert "000001" in a.by_hex and all(r.icao24 != "000001" for rs in a.by_reg.values() for r in rs)
    assert len(a.by_reg["ZZAAA"]) == 2


def test_hex_resolution_hint_alias_inheritance(df):
    e1 = rows(df, "ofac-1")
    assert len(e1) == 1
    assert (e1[0]["registration_norm"], e1[0]["icao24"]) == ("RF82011", "15405b")
    assert e1[0]["icao24_source"] == "tar1090-db-alias" and e1[0]["type_code"] == "A124"
    e3 = {r["registration_norm"]: r for r in rows(df, "NK-3")}
    assert set(e3) == {"RA02791", "MVITO"}
    assert all(r["icao24"] == "140ae7" and r["countries"] == ["RU"] for r in e3.values())
    e6 = rows(df, "ofac-6")[0]
    assert (e6["registration_norm"], e6["icao24"], e6["icao24_source"]) == ("MSAAN", "424b32", "opensanctions")
    e5 = rows(df, "ofac-5")
    assert [r["registration_norm"] for r in e5] == ["2WGLP"]
    assert e1[0]["ru_registration"] is True and rows(df, "ofac-4")[0]["ru_registration"] is False


def test_unresolved_and_multi_hex(df):
    e4 = rows(df, "ofac-4")[0]
    assert e4["icao24"] is None and e4["icao24_source"] is None
    e7 = rows(df, "ofac-7")
    assert [r["icao24"] for r in e7] == ["abc123", "abc124"]
    assert [r["operator"] for r in e7] == ["ACME AIR", None]


def test_write_load_roundtrip_hexes_and_guard(df, tmp_path):
    meta = {"opensanctions_license": "CC-BY-NC-4.0", "aircraft_db_license": "x"}
    write_watchlist(df, meta, tmp_path)
    back = load_watchlist(tmp_path)
    assert back.equals(df) and dict(back.schema) == WATCHLIST_SCHEMA
    assert back.select(["entity_id", "registration_norm", "icao24"]).is_unique().all()
    assert json.loads((tmp_path / "watchlist.meta.json").read_text())["opensanctions_license"] == "CC-BY-NC-4.0"
    assert not list(tmp_path.glob("*.tmp"))
    hexes = watchlist_hexes(df)
    assert hexes == sorted(set(hexes)) and all(h == h.lower() and len(h) == 6 for h in hexes)
    assert hexes == watchlist_hexes(data_dir=tmp_path)
    assert not df["synthetic"].any()
    entities, _ = parse_airplane_lines(ENT.read_text().splitlines())
    with pytest.raises(WatchlistError):
        build_watchlist(entities, load_aircraft_db(DB), retrieved_at=NOW)


def test_cli_build_smoke(tmp_path):
    base = ["build", "--entities-file", str(ENT), "--aircraft-db-file", str(DB), "--data-dir", str(tmp_path)]
    assert main(base + ["--min-entities", "1"]) == 0
    assert (tmp_path / "watchlist.parquet").exists() and (tmp_path / "watchlist.meta.json").exists()
    meta = json.loads((tmp_path / "watchlist.meta.json").read_text())
    assert "opensanctions_retrieved_at" in meta and meta["entities"] == 7
    other = tmp_path / "other"
    assert main(["build", "--entities-file", str(ENT), "--aircraft-db-file", str(DB), "--data-dir", str(other)]) == 4
    assert not (other / "watchlist.parquet").exists()
