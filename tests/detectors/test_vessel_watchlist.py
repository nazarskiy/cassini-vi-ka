import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import polars as pl
import pytest

from seclayer.watchlist.build import WatchlistError, WatchlistSanityError
from seclayer.watchlist.vessels import (
    MARITIME_INDEX_URL,
    SYNTHETIC_IMO,
    SYNTHETIC_MMSI,
    VESSEL_WATCHLIST_SCHEMA,
    build_vessel_index,
    build_vessel_watchlist,
    fetch_maritime_csv,
    imo_check_digit_ok,
    load_vessel_watchlist,
    load_vessel_watchlist_meta,
    main,
    match_vessel,
    normalize_imo,
    normalize_mmsi,
    parse_maritime_csv,
    synthetic_vessel_watchlist,
    write_vessel_watchlist,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "vessel_watchlist" / "maritime_sample.csv"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
CCG = "un-1718-04603a763ae5514e727bba"  # prefix of the real id; resolved below


@pytest.fixture(scope="module")
def parsed():
    return parse_maritime_csv(FIXTURE)


@pytest.fixture(scope="module")
def built(parsed):
    return build_vessel_watchlist(parsed[0], retrieved_at=NOW, min_vessels=5)


@pytest.fixture(scope="module")
def df(built):
    return built[0]


def by_name(df, name):
    return df.filter(pl.col("name") == name).to_dicts()


def test_imo_check_digit_ok_valid():
    assert all(imo_check_digit_ok(x) for x in ("9427366", "7937317", "9999993"))


def test_imo_check_digit_ok_invalid():
    assert not any(imo_check_digit_ok(x) for x in ("9427367", "1234568", "123456", "abcdefg", ""))


def test_normalize_imo_strips_prefix_and_validates():
    assert normalize_imo("IMO9427366") == "9427366"
    assert normalize_imo("9427366") == "9427366"
    assert normalize_imo(9427366) == "9427366"
    assert normalize_imo("IMO1234568") is None  # invented, fails the check digit
    assert normalize_imo(None) is None and normalize_imo("") is None and normalize_imo("IMO12") is None
    assert normalize_imo(0) is None and normalize_imo(True) is None and normalize_imo(9427366.0) is None


def test_normalize_mmsi():
    assert normalize_mmsi("445114000") == "445114000"
    assert normalize_mmsi(445114000) == "445114000"
    for bad in ("3708590000", "6987100", "", None, "000000000", True, 445114000.0):
        assert normalize_mmsi(bad) is None


def test_parse_keeps_only_vessels_with_sanction_or_shadow(parsed):
    kept, total, skipped = parsed
    with open(FIXTURE, encoding="utf-8", newline="") as f:
        raw = list(csv.DictReader(f))
    vessels = [r for r in raw if r["type"] == "VESSEL"]
    expected = [r for r in vessels if set(r["risk"].split(";")) & {"sanction", "mare.shadow"}]
    assert len(kept) == len(expected) and total == len(vessels) and skipped == 0
    assert len(kept) < total < len(raw)  # organizations and detained/reg.warn/poi-only rows were present
    assert all(r["type"] == "VESSEL" for r in kept)
    assert {"SIRAYA WISDOM", "NILA", "OLYMPIA"}.isdisjoint(r["caption"] for r in kept)


def test_parse_missing_column_raises(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("type,caption,imo,risk,countries,flag,id,url,datasets,aliases\nVESSEL,x,,sanction,,,i,,,\n")
    with pytest.raises(WatchlistError, match="mmsi"):
        parse_maritime_csv(p)


def test_parse_skips_empty_id_and_they_do_not_count(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text(
        "type,caption,imo,risk,countries,flag,mmsi,id,url,datasets,aliases\n"
        "VESSEL,A,,sanction,,,445114000,,,,\nVESSEL,B,,sanction,,,445114001,b1,,,\n"
    )
    kept, total, skipped = parse_maritime_csv(p)
    assert [r["id"] for r in kept] == ["b1"] and total == 2 and skipped == 1
    with pytest.raises(WatchlistSanityError):
        build_vessel_watchlist(kept, retrieved_at=NOW, min_vessels=2)


def test_build_risk_class(df):
    lj = [r for r in by_name(df, "LADY JASMINE") if r["entity_id"] == "imo-vsl-1031537"][0]
    assert lj["risk_class"] == "shadow_fleet" and lj["risk_tags"] == sorted(lj["risk_tags"])
    assert "mare.shadow" in lj["risk_tags"] and lj["flag"] == "TZ"
    assert by_name(df, "Chong Chon Gang")[0]["risk_class"] == "sanction"
    assert all(r["risk_tags"] == sorted(r["risk_tags"]) for r in df.to_dicts())


def test_build_explodes_multi_mmsi(df):
    rows = by_name(df, "Chong Chon Gang")
    assert len(rows) == 2
    assert len({r["entity_id"] for r in rows}) == 1 and {r["imo"] for r in rows} == {"7937317"}
    assert sorted(r["mmsi"] for r in rows) == ["445114000", "445117000"]


def test_build_flag_multi_is_null(df):
    blue = by_name(df, "Blue Nouvelle")
    assert all(r["flag"] is None and r["countries"] == ["KH", "KI", "KP"] for r in blue)
    assert by_name(df, "Chong Chon Gang")[0]["flag"] == "KP"


def test_build_invalid_mmsi_dropped_and_counted(df, built):
    rival = by_name(df, "Rival")
    assert len(rival) == 1 and rival[0]["mmsi"] is None and rival[0]["imo"] == "9117818"
    assert by_name(df, "Hornet")[0]["mmsi"] is None
    assert built[1]["invalid_mmsi"] == 2


def test_build_invalid_imo_dropped_and_counted():
    # hand-written row (the only invented one): IMO1234568 fails the check digit, MMSI is valid
    row = {
        "type": "VESSEL", "caption": "Bad Imo", "imo": "IMO1234568", "risk": "sanction", "countries": "",
        "flag": "", "mmsi": "445114000", "id": "test-1", "url": "", "datasets": "", "aliases": "",
    }  # fmt: skip
    out, stats = build_vessel_watchlist([row], retrieved_at=NOW, min_vessels=1)
    assert out.height == 1 and out["imo"][0] is None and out["mmsi"][0] == "445114000"
    assert stats["invalid_imo"] == 1


def test_build_no_identifier_row_dropped(df, built):
    names = set(df["name"])
    assert "LIGHT MOON" not in names and "Unica" not in names
    assert built[1]["no_identifier"] == 2


def test_build_aliases_exclude_name_and_sorted(df):
    assert all(r["aliases"] == ["Tong Hung San"] for r in by_name(df, "Chong Chon Gang"))
    assert all(r["name"] not in r["aliases"] and r["aliases"] == sorted(r["aliases"]) for r in df.to_dicts())


def test_build_shared_imo_keeps_both_entities(df):
    ents = set(df.filter(pl.col("imo") == "8713471")["entity_id"])
    assert len(ents) >= 2


def test_build_schema_and_dtypes(df, built):
    assert dict(df.schema) == VESSEL_WATCHLIST_SCHEMA
    assert df.select(["entity_id", "imo", "mmsi"]).is_duplicated().sum() == 0
    assert not df["synthetic"].any()
    stats = built[1]
    assert stats["rows"] == df.height and stats["entities"] == df["entity_id"].n_unique()
    assert stats["multi_mmsi_entities"] >= 2
    assert stats["sanction_entities"] + stats["shadow_fleet_entities"] == stats["entities"]


def test_build_below_minimum_raises_sanity(parsed):
    with pytest.raises(WatchlistSanityError):
        build_vessel_watchlist(parsed[0], retrieved_at=NOW, min_vessels=len(parsed[0]) + 1)


def test_match_kinds(df):
    both = match_vessel(df, "445114000", "7937317")  # MMSI 445114000 is also listed on Blue Nouvelle
    assert [(m.name, m.match_kind) for m in both] == [("Chong Chon Gang", "mmsi+imo"), ("Blue Nouvelle", "mmsi")]
    assert {m.name for m in match_vessel(df, "445117000", None)} == {"Chong Chon Gang"}
    assert match_vessel(df, "445117000", None)[0].match_kind == "mmsi"
    only_imo = match_vessel(df, None, "7937317")
    assert len(only_imo) == 1 and only_imo[0].match_kind == "imo" and only_imo[0].mmsi == "445114000"
    wrong_imo = match_vessel(df, "445117000", "9319882")
    assert {(m.name, m.match_kind) for m in wrong_imo} == {("Chong Chon Gang", "mmsi"), ("GEFEST", "imo")}
    wrong_mmsi = match_vessel(df, "123456789", "7937317")
    assert [(m.name, m.match_kind) for m in wrong_mmsi] == [("Chong Chon Gang", "imo")]
    assert match_vessel(df, "123456789", "9427366") == []
    assert match_vessel(df, None, None) == []


def test_match_gefest_by_mmsi(df):
    m = match_vessel(df, "273272850", None)
    assert [(x.name, x.match_kind, x.risk_class, x.flag) for x in m] == [("GEFEST", "mmsi", "shadow_fleet", "RU")]
    assert isinstance(m[0].risk_tags, tuple) and "mare.shadow" in m[0].risk_tags


def test_match_accepts_imo_prefix_and_ints(df):
    for kwargs in ({"mmsi": None, "imo": "IMO7937317"}, {"mmsi": None, "imo": 7937317}):
        assert [m.name for m in match_vessel(df, **kwargs)] == ["Chong Chon Gang"]
    m = match_vessel(df, 445114000, 7937317)
    assert [(x.name, x.match_kind) for x in m][0] == ("Chong Chon Gang", "mmsi+imo")
    for junk in ("0", "", None, 0, 1.5, True):
        assert match_vessel(df, junk, junk) == []


def test_match_shared_imo_returns_all_entities(df):
    m = match_vessel(df, None, "IMO1031537")  # LADY JASMINE: three entities
    ids = [x.entity_id for x in m]
    assert len(ids) == 3 and len(set(ids)) == 3 and ids == sorted(ids)
    assert all(x.match_kind == "imo" for x in m)


def test_match_collapses_entity_rows(df):
    m = match_vessel(df, "445117000", "7937317")
    assert len(m) == 1 and m[0].match_kind == "mmsi+imo" and m[0].mmsi == "445117000"
    m = match_vessel(df, None, "7937317")
    assert len(m) == 1 and m[0].match_kind == "imo" and m[0].mmsi == "445114000"
    assert len({*m}) == 1  # hashable


def test_match_with_prebuilt_index_equals_dataframe(df):
    idx = build_vessel_index(df)
    for args in (("445114000", "7937317"), (None, "IMO1031537"), ("445117000", None), ("1", "2")):
        assert match_vessel(idx, *args) == match_vessel(df, *args)


def test_synthetic_row(df):
    s = synthetic_vessel_watchlist(NOW)
    assert dict(s.schema) == VESSEL_WATCHLIST_SCHEMA and s.height == 1
    row = s.to_dicts()[0]
    assert row["synthetic"] is True and row["name"] == "SYNTHETIC SEC-DEMO"
    assert imo_check_digit_ok(row["imo"]) and row["imo"] == SYNTHETIC_IMO
    m = match_vessel(s, SYNTHETIC_MMSI, SYNTHETIC_IMO)
    assert len(m) == 1 and m[0].match_kind == "mmsi+imo" and m[0].synthetic is True
    assert SYNTHETIC_MMSI not in set(df["mmsi"]) and SYNTHETIC_IMO not in set(df["imo"])


def test_write_and_load_roundtrip(tmp_path, df):
    meta = {"license": "CC-BY-NC-4.0", "dataset_version": "x", "retrieved_at": "t", "csv_sha256": "h"}
    path = write_vessel_watchlist(df, meta, tmp_path)
    assert path.name == "vessel_watchlist.parquet"
    assert load_vessel_watchlist(tmp_path).equals(df)
    assert load_vessel_watchlist_meta(tmp_path) == meta
    assert not list(tmp_path.glob("*.tmp"))


def test_load_missing_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_vessel_watchlist(tmp_path)


def test_load_meta_missing_returns_none(tmp_path):
    assert load_vessel_watchlist_meta(tmp_path) is None
    (tmp_path / "vessel_watchlist.meta.json").write_text("{not json")
    assert load_vessel_watchlist_meta(tmp_path) is None


REDIRECT = "https://example.test/index-redirected.json"
CSV_URL = "https://example.test/artifacts/maritime.csv"


def make_client(calls, *, index_status=200, index_body=None, csv_status=200):
    index = index_body
    if index is None:
        index = json.dumps(
            {
                "version": "20261127150306-kon",
                "resources": [
                    {"name": "other.json", "url": "https://example.test/other.json"},
                    {"name": "maritime.csv", "url": CSV_URL},
                ],
            }
        )

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if str(req.url) == MARITIME_INDEX_URL:
            return httpx.Response(307, headers={"location": REDIRECT})
        if str(req.url) == REDIRECT:
            return httpx.Response(index_status, content=index)
        if str(req.url) == CSV_URL:
            return httpx.Response(csv_status, content=FIXTURE.read_bytes())
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_fetch_follows_redirect_and_reads_resource_by_name(tmp_path):
    calls: list[str] = []
    with make_client(calls) as c:
        path, version, retrieved = fetch_maritime_csv(c, tmp_path / "cache")
    assert path.read_bytes() == FIXTURE.read_bytes() and version == "20261127150306-kon"
    assert (tmp_path / "cache" / "maritime.version").read_text() == version
    assert retrieved.tzinfo is not None and REDIRECT in calls and CSV_URL in calls


def test_fetch_reuses_cache(tmp_path):
    calls: list[str] = []
    with make_client(calls) as c:
        fetch_maritime_csv(c, tmp_path)
        n = len(calls)
        fetch_maritime_csv(c, tmp_path)
    assert n > 0 and len(calls) == n


def test_fetch_http_error_raises(tmp_path):
    with make_client([], index_status=500) as c, pytest.raises(WatchlistError):
        fetch_maritime_csv(c, tmp_path / "a")
    with make_client([], csv_status=404) as c, pytest.raises(WatchlistError):
        fetch_maritime_csv(c, tmp_path / "b")
    assert not (tmp_path / "b" / "maritime.csv").exists() and not list((tmp_path / "b").glob("*.tmp"))


def test_fetch_bad_index_json_raises(tmp_path):
    with make_client([], index_body="not json") as c, pytest.raises(WatchlistError, match="not valid JSON"):
        fetch_maritime_csv(c, tmp_path)


def test_cli_exit_codes(tmp_path, capsys):
    out = tmp_path / "out"
    assert main(["--data-dir", str(out), "--csv-file", str(FIXTURE), "--min-vessels", "5"]) == 0
    assert (out / "vessel_watchlist.parquet").exists()
    meta = json.loads((out / "vessel_watchlist.meta.json").read_text())
    assert {"vessels_total", "skipped_no_id", "vessels_kept", "license", "csv_sha256"} <= set(meta)
    assert meta["license"] == "CC-BY-NC-4.0" and meta["dataset_version"] == "local-file"
    assert "vessel watchlist:" in capsys.readouterr().out
    assert main(["--data-dir", str(tmp_path / "o2"), "--csv-file", str(FIXTURE), "--min-vessels", "100000"]) == 4
    assert not (tmp_path / "o2" / "vessel_watchlist.parquet").exists()
    assert main(["--data-dir", str(tmp_path / "o3"), "--csv-file", str(tmp_path / "missing.csv")]) == 3
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    assert main(["--data-dir", str(tmp_path / "o4"), "--csv-file", str(empty)]) == 3
    header = tmp_path / "header.csv"
    header.write_text(FIXTURE.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    assert main(["--data-dir", str(tmp_path / "o5"), "--csv-file", str(header), "--min-vessels", "1"]) == 4
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"type,caption\n\xff\xfe\xfa\n")
    assert main(["--data-dir", str(tmp_path / "o6"), "--csv-file", str(bad)]) == 3
