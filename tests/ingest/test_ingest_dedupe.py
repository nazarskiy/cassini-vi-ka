import polars as pl

from seclayer.ingest.normalize import normalize_aircraft
from seclayer.ingest.poller import Deduper

NOW = 1_795_821_216_001


def frame(*recs, now=NOW):
    return normalize_aircraft(list(recs), now_ms=now, source="adsb.fi", max_seen_pos_s=None)


def rec(hex_="abcdef", seen_pos=1.0):
    return {"hex": hex_, "lat": 50.0, "lon": 14.0, "seen_pos": seen_pos}


def test_same_t_across_batches_dropped():
    d = Deduper()
    assert d.filter(frame(rec(seen_pos=1.0))).height == 1
    # later poll, larger seen_pos, same computed t
    assert d.filter(frame(rec(seen_pos=16.0), now=NOW + 15000)).is_empty()


def test_min_dt_boundary():
    d = Deduper(min_dt_ms=1000)
    assert d.filter(frame(rec(seen_pos=10.0))).height == 1  # t = NOW - 10000
    assert d.filter(frame(rec(seen_pos=9.5))).is_empty()  # +500 ms
    assert d.filter(frame(rec(seen_pos=9.0))).height == 1  # +1000 ms from the last kept
    assert d.filter(frame(rec(seen_pos=20.0))).is_empty()  # older


def test_independent_per_icao24_and_eviction():
    d = Deduper(evict_after_s=3600)
    out = d.filter(frame(rec("aaaaa1"), rec("aaaaa2")))
    assert out.height == 2 and len(d) == 2
    d.filter(frame(rec("aaaaa3"), now=NOW + 3601 * 1000 + 5000))
    assert len(d) == 1  # the two old aircraft were purged


def test_overlapping_points_collapse():
    # the same aircraft seen from two overlapping points, t differing by 40 ms
    df = pl.concat([frame(rec(seen_pos=1.0)), frame(rec(seen_pos=1.04))])
    assert df.height == 2
    assert Deduper().filter(df).height == 1
