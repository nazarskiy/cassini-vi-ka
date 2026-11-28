import gzip
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from seclayer.airfields import MONITORED, Airfield
from seclayer.ingest.history import HeatmapFormatError, decode_heatmap, haversine_km
from seclayer.ingest.history.testing import HmInfo, HmPos, build_heatmap
from seclayer.ingest.schema import STATE_SCHEMA

DAY, SLOT = date(2025, 9, 22), 3
EKCH = MONITORED["EKCH"]
T0 = datetime(2025, 9, 22, 1, 30, tzinfo=UTC)


def decode(positions=(), infos=(), airfields=None, radius=100.0, **kw):
    return decode_heatmap(
        build_heatmap(DAY, SLOT, positions, infos, **kw),
        day=DAY, slot=SLOT, airfields=airfields or {"EKCH": EKCH}, radius_km=radius,
    )


def near(i, **kw):
    return HmPos(kw.pop("slice", 0), 0x100000 + i, EKCH.lat + 0.01 * i, EKCH.lon, **kw)


def test_basic_row_and_sentinels():
    frames, stats = decode([HmPos(0, 0x4ACA83, 55.63298, 12.679388, alt=9, gs=1459), HmPos(17, 0x4ACA83, 55.62616, 12.668818)])
    df = frames["EKCH"]
    assert df.schema == STATE_SCHEMA
    r = df.row(0, named=True)
    assert r["icao24"] == "4aca83" and r["alt_baro_ft"] == 225 and r["gs_kt"] == pytest.approx(145.9, abs=1e-3)
    assert r["lat"] == pytest.approx(55.63298, abs=1e-6) and r["lon"] == pytest.approx(12.679388, abs=1e-6)
    assert r["t"] == T0 and r["on_ground"] is False
    assert r["source"] == "adsb.lol-history" and r["pos_type"] == "adsb_icao"
    for col in ("track_deg", "registration", "type_code", "nic", "nacp", "alt_geom_ft", "baro_rate_fpm"):
        assert r[col] is None
    assert df["t"][1] == T0 + timedelta(seconds=170)

    cases = [  # (alt, gs, addrtype) -> expected (alt_baro_ft, on_ground, gs_kt, pos_type)
        ((-123, -1, 1), (None, True, None, "adsb_icao_nt")),
        ((-124, 4563, 5), (None, False, 456.3, "mlat")),
        ((100, 14453, 10), (2500, False, None, "tisb_trackfile")),
        ((-4, 0, 31), (-100, False, 0.0, "unknown")),
        ((3960, 100, 0), (None, False, 10.0, "adsb_icao")),
    ]
    pos = [near(i, alt=a, gs=g, addrtype=t) for i, ((a, g, t), _) in enumerate(cases)]
    df = decode(pos)[0]["EKCH"].sort("icao24")
    assert df.height == len(cases)
    for row, (_, (alt, ground, gs, ptype)) in zip(df.iter_rows(named=True), cases):
        assert row["alt_baro_ft"] == alt and row["on_ground"] is ground and row["pos_type"] == ptype
        assert row["gs_kt"] == (pytest.approx(gs, abs=1e-3) if gs is not None else None)


def test_negative_latitude_is_not_info():
    syd = Airfield("YSSY", "Sydney", -33.9461, 151.1772, 21, "000000000000000")
    frames, stats = decode([HmPos(0, 0xABCDEF, -33.9, 151.2)], airfields={"YSSY": syd})
    assert frames["YSSY"].height == 1 and stats.info_records == 0 and stats.positions_total == 1
    # a crafted record with lat == 2**30 is an info record
    infos = [HmInfo(0, 0xABCDEF, squawk=0)]
    assert decode([HmPos(0, 0xABCDEF, 55.6, 12.6)], infos)[1].info_records == 1


def test_info_join_and_cleaning():
    icao = 0xAAAAAA
    pos = [HmPos(s, icao, 55.6, 12.6) for s in (0, 2, 5, 6)]
    infos = [HmInfo(2, icao, 1234, b"AB1     "), HmInfo(4, icao, 4321, b"CD2     ")]
    df = decode(pos, infos)[0]["EKCH"]
    assert df["callsign"].to_list() == ["AB1", "AB1", "CD2", "CD2"]
    assert df["squawk"].to_list() == ["1234", "1234", "4321", "4321"]

    def clean(squawk, callsign):
        r = decode([HmPos(0, icao, 55.6, 12.6)], [HmInfo(0, icao, squawk, callsign)])[0]["EKCH"].row(0, named=True)
        return r["squawk"], r["callsign"]

    assert clean(562, b"RYR12AB ") == ("0562", "RYR12AB")
    assert clean(7777, b"\0" * 8) == ("7777", None)
    assert clean(1289, b"00000000") == (None, None)
    assert clean(0, b"AB CD   ") == (None, None)
    assert clean(1000, b"AB\xc3\xa9D   ")[1] is None


def test_drops_and_format_errors():
    icao = 0xAAAAAA
    pos = [
        HmPos(0, icao, 55.6, 12.6),
        HmPos(0, 0xBBBBBB, 55.6, 12.6, non_icao=True),
        HmPos(1, 0xCCCCCC, 91.0, 12.6),
        HmPos(1, 0xDDDDDD, 55.6, 181.0),
        HmPos(1, 0xEEEEEE, 0.0, 0.0),
    ]
    infos = [HmInfo(0, icao, 1234, b"GOOD1   "), HmInfo(0, icao, 7700, b"EVIL1   ", non_icao=True)]
    frames, stats = decode(pos, infos, airfields={"EKCH": EKCH})
    assert stats.dropped_non_icao == 1 and stats.dropped_bad_position == 3 and stats.positions_total == 5
    assert frames["EKCH"]["icao24"].to_list() == ["aaaaaa"]
    assert frames["EKCH"]["callsign"][0] == "GOOD1" and frames["EKCH"]["squawk"][0] == "1234"

    def dec(b):
        return decode_heatmap(b, day=DAY, slot=SLOT, airfields={"EKCH": EKCH}, radius_km=100)

    good_raw = build_heatmap(DAY, SLOT, gzipped=False)
    broken_index = bytearray(good_raw)
    broken_index[0:4] = (999).to_bytes(4, "little")
    gz = build_heatmap(DAY, SLOT)
    for bad in (
        b"not gzip at all",
        gzip.compress(b"x" * 15),
        gzip.compress(b"\0" * 16 * 100),
        build_heatmap(DAY, SLOT, n_slices=179),
        gzip.compress(bytes(broken_index)),
        gz[:-10],
    ):
        with pytest.raises(HeatmapFormatError):
            dec(bad)
    with pytest.raises(HeatmapFormatError, match="slot"):
        dec(build_heatmap(DAY, SLOT, first_marker_offset_ms=10_000))


def test_radius_and_two_airfields():
    d = pl.DataFrame({"a": [EKCH.lat + 0.9]}).select(haversine_km(EKCH.lat, EKCH.lon, pl.col("a"), pl.lit(EKCH.lon)).alias("d"))
    assert d["d"][0] == pytest.approx(100.08, abs=0.05)
    north_ok = HmPos(0, 0x111111, EKCH.lat + 99.9 / 111.195, EKCH.lon)
    north_far = HmPos(0, 0x222222, EKCH.lat + 100.2 / 111.195, EKCH.lon)
    frames, _ = decode([north_ok, north_far], radius=100.0)
    assert frames["EKCH"]["icao24"].to_list() == ["111111"]
    frames, _ = decode([north_ok, north_far], radius=101.0)
    assert sorted(frames["EKCH"]["icao24"].to_list()) == ["111111", "222222"]

    infos = [HmInfo(0, 0x333333, 1234, b"BRU1    ")]
    airfields = {k: MONITORED[k] for k in ("EBBR", "EBLG", "EKCH")}
    frames, stats = decode([HmPos(0, 0x333333, 50.77, 4.96)], infos, airfields=airfields)
    assert frames["EBBR"].height == 1 and frames["EBLG"].height == 1 and frames["EKCH"].height == 0
    assert frames["EKCH"].schema == STATE_SCHEMA
    assert stats.rows_per_airfield == {"EBBR": 1, "EBLG": 1, "EKCH": 0}
    assert (stats.records_total, stats.markers, stats.info_records, stats.positions_total) == (180 + 180 + 1 + 1, 180, 1, 1)


@pytest.mark.skipif(
    not os.environ.get("SECLAYER_T00_HEATMAP_SAMPLE") or not Path(os.environ.get("SECLAYER_T00_HEATMAP_SAMPLE", "")).is_file(),
    reason="real heatmap sample not available",
)
def test_real_sample_optional():
    data = Path(os.environ["SECLAYER_T00_HEATMAP_SAMPLE"]).read_bytes()
    frames, stats = decode_heatmap(data, day=DAY, slot=3, airfields=MONITORED, radius_km=100)
    assert (stats.records_total, stats.markers, stats.info_records, stats.positions_total) == (918343, 180, 144414, 773569)
    assert (stats.dropped_non_icao, stats.dropped_bad_position) == (1478, 0)
    assert frames["EKCH"].height == 392 and frames["EKCH"]["icao24"].n_unique() == 6
