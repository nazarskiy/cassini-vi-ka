import hashlib
import json
import random
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from seclayer.evidence import EmptyTrackError, build_track_geojson, canonical_json_bytes, iso_ms

T0 = datetime(2026, 11, 28, 13, 10, tzinfo=UTC)
GOLDEN = (
    b'{"features":[{"geometry":{"coordinates":[[14.1033,50.0521],[14.0912,50.063],[14.0987,50.0702]],'
    b'"type":"LineString"},"properties":{"alt_baro_ft":[3200,3100,3000],"callsign":"WMT7U",'
    b'"gs_kt":[180.0,176.5,172.0],"icao24":"471db0","points_in":3,"points_out":3,'
    b'"registration":"HA-LGI","times":["2026-11-28T13:10:00.000Z","2026-11-28T13:10:15.000Z",'
    b'"2026-11-28T13:10:30.000Z"]},"type":"Feature"}],"seclayer":{"downsampled":false,'
    b'"tracks_in":1,"tracks_out":1,"version":1},"type":"FeatureCollection"}'
)
GOLDEN_SHA = "3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2"


def frame(rows, **dtypes):
    """rows: dicts with T03 column names; t as Datetime(ms, UTC)."""
    schema = {
        "icao24": pl.String,
        "t": pl.Datetime("ms", "UTC"),
        "lat": pl.Float64,
        "lon": pl.Float64,
        "alt_baro_ft": pl.Int32,
        "gs_kt": pl.Float32,
        "callsign": pl.String,
        "registration": pl.String,
    }
    schema.update(dtypes)
    return pl.DataFrame(rows, schema=schema)


def golden_rows():
    base = {"icao24": "471db0", "callsign": "WMT7U", "registration": "HA-LGI"}
    pts = [
        (0, 50.0521, 14.1033, 3200, 180.0),
        (15, 50.0630, 14.0912, 3100, 176.5),
        (30, 50.0702, 14.0987, 3000, 172.0),
    ]
    return [
        {**base, "t": T0 + timedelta(seconds=s), "lat": la, "lon": lo, "alt_baro_ft": a, "gs_kt": g}
        for s, la, lo, a, g in pts
    ]


def line_rows(icao, n, start=T0):
    return [
        {"icao24": icao, "t": start + timedelta(seconds=i), "lat": 50 + i * 1e-4, "lon": 14 + i * 1e-4,
         "alt_baro_ft": 1000, "gs_kt": 100.0, "callsign": None, "registration": None}
        for i in range(n)
    ]


def build(rows, **kw):
    return build_track_geojson(frame(rows), **kw)


def test_golden_vector():
    data = canonical_json_bytes(build(golden_rows()))
    assert data == GOLDEN
    assert len(data) == 491
    assert hashlib.sha256(data).hexdigest() == GOLDEN_SHA


def test_determinism():
    rows = golden_rows()
    a = canonical_json_bytes(build(rows))
    assert canonical_json_bytes(build(rows)) == a
    shuffled = rows[:]
    random.Random(1).shuffle(shuffled)
    assert canonical_json_bytes(build(shuffled)) == a
    # equal (icao24, t), different lat: the choice must not depend on row order
    r1 = {**rows[0], "lat": 51.0}
    r2 = {**rows[0], "lat": 52.0}
    ab = canonical_json_bytes(build([r1, r2, rows[1]]))
    ba = canonical_json_bytes(build([rows[1], r2, r1]))
    assert ab == ba
    assert build([r1, r2])["features"][0]["geometry"]["coordinates"] == [14.1033, 51.0]


@pytest.mark.parametrize("n", [500, 501, 1200])
def test_downsampling(n):
    rows = line_rows("aaaaaa", n)
    out = build(rows, max_points=500)
    p = out["features"][0]["properties"]
    m = min(n, 500)
    assert p["points_in"] == n and p["points_out"] == m
    coords = out["features"][0]["geometry"]["coordinates"]
    assert len(coords) == len(p["times"]) == len(p["alt_baro_ft"]) == len(p["gs_kt"]) == m
    assert p["times"][0] == iso_ms(rows[0]["t"]) and p["times"][-1] == iso_ms(rows[-1]["t"])
    assert p["times"] == sorted(set(p["times"]))
    assert out["seclayer"]["downsampled"] is (n > 500)
    if n == 1200:
        want = [iso_ms(rows[(i * 1199 + 249) // 499]["t"]) for i in range(500)]
        assert p["times"] == want


def test_multi_aircraft_truncation():
    rows = []
    sizes = {}
    for k in range(60):
        icao = f"{k:06x}"
        sizes[icao] = 3 + k // 2  # pairs of equal size: ties broken by icao24
        rows += line_rows(icao, sizes[icao])
    out = build(rows, max_tracks=50)
    ids = [f["properties"]["icao24"] for f in out["features"]]
    assert ids == sorted(ids) and len(ids) == 50
    dropped = sorted(sizes, key=lambda i: (sizes[i], i))[:10]
    assert set(ids).isdisjoint(dropped)
    assert dropped == [f"{k:06x}" for k in range(10)]
    assert out["seclayer"] == {"version": 1, "downsampled": True, "tracks_in": 60, "tracks_out": 50}


def test_cleaning_and_errors():
    good = golden_rows()
    bad = [
        {**good[0], "lat": float("nan"), "t": T0 + timedelta(seconds=100)},
        {**good[0], "lon": None, "t": T0 + timedelta(seconds=101)},
        {**good[0], "icao24": None, "t": T0 + timedelta(seconds=102)},
        {**good[0], "lat": 95.0, "t": T0 + timedelta(seconds=103)},
        {**good[1]},  # duplicate (icao24, t)
    ]
    out = build(good + bad)
    p = out["features"][0]["properties"]
    assert p["points_in"] == 3
    with pytest.raises(ValueError):
        build_track_geojson(frame(good).with_columns(pl.col("t").dt.replace_time_zone(None)))
    with pytest.raises(ValueError):
        build(good, max_points=1)
    with pytest.raises(ValueError):
        build(good, max_tracks=0)
    with pytest.raises(EmptyTrackError):
        build([])
    with pytest.raises(EmptyTrackError):
        build(bad[:4])


def test_optional_columns_and_nulls():
    rows = golden_rows()
    df = frame(rows).select("icao24", "t", "lat", "lon")
    f = build_track_geojson(df)["features"][0]["properties"]
    assert f["callsign"] is None and f["registration"] is None
    assert f["alt_baro_ft"] == [None] * 3 and f["gs_kt"] == [None] * 3
    rows[1]["alt_baro_ft"] = None
    f = build(rows)["features"][0]["properties"]
    assert f["alt_baro_ft"] == [3200, None, 3000]


def test_geometry_and_number_format():
    row = {"icao24": "abcdef", "t": T0, "lat": -1e-6, "lon": 14.123456789,
           "alt_baro_ft": 3200, "gs_kt": 172.3, "callsign": None, "registration": None}
    feat = build([row])["features"][0]
    assert feat["geometry"] == {"type": "Point", "coordinates": [14.12346, 0.0]}
    assert feat["properties"]["gs_kt"] == [172.3]
    data = canonical_json_bytes(build([row]))
    assert b'"gs_kt":[172.3]' in data and b'"alt_baro_ft":[3200]' in data
    assert b"-0.0" not in data and b"172.3000" not in data
    assert isinstance(feat["properties"]["alt_baro_ft"][0], int)
    assert json.loads(data)["features"][0]["properties"]["points_out"] == 1


def test_time_format():
    rows = golden_rows()
    df = frame(rows, t=pl.Datetime("us", "UTC")).with_columns(
        pl.col("t") + pl.duration(microseconds=999)
    )
    times = build_track_geojson(df)["features"][0]["properties"]["times"]
    assert times[0] == "2026-11-28T13:10:00.000Z"
    assert all(len(t) == 24 and t.endswith("Z") and t[19] == "." for t in times)
    assert iso_ms(datetime(2026, 1, 1, 0, 0, 0, 1999, tzinfo=UTC)) == "2026-01-01T00:00:00.001Z"
