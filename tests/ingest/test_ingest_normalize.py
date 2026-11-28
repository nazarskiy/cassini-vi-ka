import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from seclayer.ingest.normalize import normalize_aircraft, parse_now_ms
from seclayer.ingest.schema import STATE_SCHEMA

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "live" / "adsbfi_v3_point_lkpr.json").read_text())
NOW = FIXTURE["now"]
BY_HEX = {r["hex"]: r for r in FIXTURE["ac"]}


def norm(recs, **kw):
    return normalize_aircraft(recs, now_ms=kw.pop("now_ms", NOW), source="adsb.fi", **kw)


def row(rec, **kw):
    df = norm([rec], **kw)
    assert df.height == 1
    return df.row(0, named=True)


def base(**over):
    return {"hex": "abcdef", "lat": 50.0, "lon": 14.0, "seen_pos": 1.0, **over}


def test_airborne_record_maps_all_columns():
    r = row(BY_HEX["472fd0"])
    assert r["t"] == datetime(2026, 11, 27, 23, 13, 35, 949000, tzinfo=UTC)
    assert (r["icao24"], r["lat"], r["lon"]) == ("472fd0", 49.895508, 13.894742)
    assert (r["alt_baro_ft"], r["alt_geom_ft"], r["baro_rate_fpm"]) == (12825, 12800, 1536)
    assert r["gs_kt"] == pytest.approx(314.0) and r["track_deg"] == pytest.approx(213.44)
    assert (r["callsign"], r["registration"], r["type_code"], r["squawk"]) == ("JSD815", "HA-SCU", "C650", "1466")
    assert (r["on_ground"], r["nic"], r["nacp"], r["source"], r["pos_type"]) == (False, 5, 5, "adsb.fi", "adsb_icao")


def test_ground_record_nulls_altitudes():
    r = row(BY_HEX["49d328"])
    assert r["on_ground"] is True
    assert r["alt_baro_ft"] is None and r["alt_geom_ft"] is None
    assert r["registration"] == "OK-TSU" and r["gs_kt"] == pytest.approx(49.5) and r["baro_rate_fpm"] == -192
    assert r["t"] == datetime(2026, 11, 27, 23, 13, 17, 766000, tzinfo=UTC)


@pytest.mark.parametrize(
    "fields,expected_ms",
    [
        ({"seen_pos": 1.5, "seen": 0.1}, NOW - 1500),
        ({"seen": 2.0}, NOW - 2000),
        ({}, None),
        ({"seen": 61.0}, None),
        ({"seen_pos": 61.0, "seen": 1.0}, None),
    ],
)
def test_time_fallbacks(fields, expected_ms):
    rec = {"hex": "abcdef", "lat": 1.0, "lon": 1.0, **fields}
    df = norm([rec])
    if expected_ms is None:
        assert df.is_empty()
    else:
        assert df["t"].dt.epoch("ms")[0] == expected_ms


def test_parse_now_ms():
    assert parse_now_ms(1795820758.001) == 1795820758001
    assert parse_now_ms(1795821216001) == 1795821216001


@pytest.mark.parametrize(
    "over,col,expected",
    [
        ({"flight": "        "}, "callsign", None),
        ({"flight": "00000000"}, "callsign", None),
        ({"flight": "WMT7U   "}, "callsign", "WMT7U"),
        ({"r": "TWR"}, "registration", None),
        ({"r": "GND"}, "registration", None),
        ({"r": "ok-abc"}, "registration", "OK-ABC"),
        ({"t": "TWR"}, "type_code", None),
        ({"t": "GND"}, "type_code", None),
        ({"t": "C650"}, "type_code", "C650"),
        ({"t": "TOOLONG"}, "type_code", None),
        ({"squawk": "1171"}, "squawk", "1171"),
        ({"squawk": "9999"}, "squawk", None),
        ({"squawk": "117"}, "squawk", None),
    ],
)
def test_identity_junk_nulled(over, col, expected):
    assert row(base(**over))[col] == expected


def test_mlat_ground_vehicle_from_capture():
    mlat = {"hex": "4984c4", "type": "mlat", "flight": "00000000", "r": "TWR", "t": "TWR", "alt_baro": "ground",
            "gs": 146.0, "baro_rate": 43735, "squawk": "6765", "lat": 49.780757, "lon": 13.464179, "nic": 0,
            "seen_pos": 9.221}
    r = row(mlat)
    assert r["callsign"] is None and r["registration"] is None and r["type_code"] is None
    assert r["baro_rate_fpm"] is None and r["nacp"] is None and r["pos_type"] == "mlat" and r["nic"] == 0


def test_out_of_range_and_wrong_types():
    r = row(base(baro_rate=43735, gs=2000))
    assert r["baro_rate_fpm"] is None and r["gs_kt"] is None
    assert row(base(gs="fast"))["gs_kt"] is None
    assert row(base(track=359.9999999))["track_deg"] == 0.0
    assert row(base(track=360.0))["track_deg"] == 0.0
    assert row(base(track=359.99))["track_deg"] < 360.0


def test_drops():
    recs = [
        base(hex="aaaaa1", lat=None),
        base(hex="zzzzzz"),
        base(hex=""),
        base(hex="~1a2b3c"),
        base(hex="aaaaa2", seen_pos=99.0),
        base(hex="aaaaa3", lat=95.0),
        base(hex="4CA87C"),
        "garbage",
    ]
    recs[0].pop("lat")
    df = norm(recs)
    assert df["icao24"].to_list() == ["4ca87c"]
    with pytest.raises(TypeError):
        norm({"hex": "abcdef"})


def test_schema_conformance():
    assert norm(FIXTURE["ac"]).schema == STATE_SCHEMA
    assert norm(FIXTURE["ac"]).height == 3
    empty = norm([])
    assert empty.is_empty() and empty.schema == STATE_SCHEMA
    assert isinstance(empty, pl.DataFrame)
