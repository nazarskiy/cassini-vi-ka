import copy
from datetime import UTC, datetime, timedelta

import polars as pl

from conftest import BASE, LOCATIONS, VESSELS
from seclayer.ingest.ais.normalize import (
    POSITION_SCHEMA,
    STATIC_SCHEMA,
    clean_text,
    normalize_locations,
    normalize_mmsi,
    normalize_vessels,
)


def ms(v: int) -> datetime:
    return datetime.fromtimestamp(v / 1000, UTC)


def feat(mmsi=230012280, coords=(24.0, 60.0), geom="Point", **props):
    p = {"mmsi": mmsi, "sog": 5.0, "cog": 90.0, "navStat": 0, "heading": 90, "timestampExternal": 1795874312018}
    p.update(props)
    p = {k: v for k, v in p.items() if v is not None or k in props}
    return {"type": "Feature", "geometry": {"type": geom, "coordinates": list(coords)}, "properties": p}


def norm(*features, now=BASE):
    return normalize_locations({"features": list(features)}, now)


def test_locations_fixture_normalizes():
    df, st = normalize_locations(LOCATIONS, BASE)
    assert df.schema == POSITION_SCHEMA and list(df.schema) == list(POSITION_SCHEMA)
    assert (st.rows_in, st.rows_out, st.dropped) == (4, 3, 1)
    assert df["mmsi"].to_list() == ["265033420", "273336330", "305064300"]
    exp = {"265033420": 1795874718966, "273336330": 1795874441266, "305064300": 1795874312018}
    got = dict(zip(df["mmsi"], df["t"], strict=True))
    assert got == {k: ms(v) for k, v in exp.items()}
    rows = {r["mmsi"]: r for r in df.iter_rows(named=True)}
    assert rows["265033420"]["sog"] == 0.0 and rows["265033420"]["cog"] is None
    assert rows["273336330"]["sog"] is None and rows["273336330"]["heading"] is None
    assert rows["305064300"]["cog"] == 205.4 and rows["305064300"]["heading"] == 205.0
    assert set(df["source"]) == {"digitraffic"} and set(df["retrieved_at"]) == {BASE}


def test_sentinels_become_null():
    df, _ = norm(
        feat(230000001, heading=511, sog=102.3, cog=360.0, navStat=15),
        feat(230000002, heading=0, sog=0.0, cog=359.9, navStat=14),
        feat(230000003, heading=359),
    )
    r = {x["mmsi"]: x for x in df.iter_rows(named=True)}
    a = r["230000001"]
    assert (a["heading"], a["sog"], a["cog"], a["nav_status"]) == (None, None, None, None)
    b = r["230000002"]
    assert (b["heading"], b["sog"], b["cog"], b["nav_status"]) == (0.0, 0.0, 359.9, 14)
    assert r["230000003"]["heading"] == 359.0


def test_heading_out_of_range_null():
    df, _ = norm(feat(230000001, heading=360), feat(230000002, heading=-1))
    assert df["heading"].to_list() == [None, None]


def test_bad_features_dropped_not_fatal():
    good = feat(230012280)
    df, st = norm(
        good,
        feat(230000002, geom="LineString"),
        feat(230000003, coords=(24.0, 91.0)),
        feat(230000004, coords=(181.0, 60.0)),
        feat(230000005, timestampExternal=None),
        feat(12345),
        feat(1234567890),
        feat(True),
        feat("230000009"),
        "garbage",
    )
    assert df["mmsi"].to_list() == ["230000009", "230012280"]
    assert (st.rows_in, st.rows_out, st.dropped) == (10, 2, 8)


def test_mmsi_zero_padding_string():
    assert normalize_mmsi("012345678") == "012345678"
    assert normalize_mmsi(12345678) is None
    assert normalize_mmsi(0) is None and normalize_mmsi(-230012280) is None
    assert normalize_mmsi(230012280.0) is None and normalize_mmsi(None) is None
    assert normalize_mmsi("23001228x") is None


def test_future_t_dropped():
    now_ms = int(BASE.timestamp() * 1000)
    df, st = norm(
        feat(230000001, timestampExternal=now_ms + 9 * 60_000),
        feat(230000002, timestampExternal=now_ms + 11 * 60_000),
    )
    assert df["mmsi"].to_list() == ["230000001"] and st.dropped == 1


def test_vessels_fixture_normalizes():
    df, st = normalize_vessels(VESSELS)
    assert df.schema == STATIC_SCHEMA and st.dropped == 0
    rows = [(r["mmsi"], r["imo"], r["name"], r["callsign"], r["ship_type"], r["destination"], r["draught_m"])
            for r in df.sort("mmsi", descending=True).iter_rows(named=True)]
    assert rows == [
        ("667002070", "9285835", "KOUSAI", "9LU2873", 80, "RUULU", 8.6),
        ("265522510", "8224999", "WAXHOLM 2", "SKNW", 60, None, 2.7),
        ("230012280", None, "PILOT L231", "OJ7310", 50, "VAASA PILOT CH09", None),
    ]
    assert df.filter(pl.col("mmsi") == "667002070")["updated_at"][0] == ms(1795789035760)


def test_clean_text():
    assert clean_text("ABC@@@@") == "ABC"
    assert clean_text("  A   B  ") == "A B"
    assert clean_text("@@@") is None and clean_text("") is None and clean_text(None) is None


def vessel(**kw):
    v = copy.deepcopy(VESSELS[0])
    v.update(kw)
    return v


def test_imo_validation():
    def imo(x):
        return normalize_vessels([vessel(imo=x)])[0]["imo"][0]

    assert imo(1234567) == "1234567" and imo("9285835") == "9285835"
    assert imo(123) is None and imo(12345678) is None and imo(0) is None and imo(True) is None


def test_ship_type_zero_null():
    def st(x):
        return normalize_vessels([vessel(shipType=x)])[0]["ship_type"][0]

    assert st(0) is None and st(100) is None and st(True) is None and st(99) == 99 and st(1) == 1


def test_vessels_duplicate_mmsi_keeps_newest():
    df, _ = normalize_vessels([vessel(name="OLD", timestamp=1000), vessel(name="NEW", timestamp=2000),
                               vessel(name="MID", timestamp=1500)])
    assert df["name"].to_list() == ["NEW"]


def test_nav_status_out_of_range():
    df, _ = norm(feat(230000001, navStat=16), feat(230000002, navStat=-1), feat(230000003, navStat=14),
                 feat(230000004, navStat=15))
    assert df["nav_status"].to_list() == [None, None, 14, None]


def test_boundaries():
    df, st = norm(
        feat(230000001, sog=102.2),
        feat(230000002, sog=102.3),
        feat(230000003, coords=(-180.0, -90.0)),
        feat(230000004, coords=(180.0, 90.0)),
        feat(230000005, coords=(24.0, 90.0001)),
        feat(230000006, coords=(180.0001, 10.0)),
        feat(230000007, heading=359),
    )
    assert df["mmsi"].to_list() == ["230000001", "230000002", "230000003", "230000004", "230000007"]
    assert df["sog"].to_list()[:2] == [102.2, None] and st.dropped == 2


def test_feature_level_mmsi_fallback():
    f = feat(230012280)
    del f["properties"]["mmsi"]
    f["mmsi"] = 230012280
    df, _ = norm(f)
    assert df["mmsi"].to_list() == ["230012280"]


def test_timestamp_external_bool_rejected():
    df, st = norm(feat(230000001, timestampExternal=True), feat(230000002, timestampExternal=1.5e12))
    assert df.is_empty() and st.dropped == 2


def test_empty_payload():
    df, st = normalize_locations({"features": []}, BASE)
    assert df.is_empty() and df.schema == POSITION_SCHEMA and st.rows_out == 0
    assert normalize_vessels([])[0].schema == STATIC_SCHEMA
