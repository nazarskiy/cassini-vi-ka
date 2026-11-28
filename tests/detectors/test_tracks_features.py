from datetime import datetime, timedelta

import polars as pl
import pytest
from synth import (
    T0,
    TEST_FIELD,
    field_at,
    kinematic_track,
    make_states,
    waypoint_track,
    with_ground_rows,
)

from seclayer.detectors.features import compute_airfield_features, compute_features
from seclayer.detectors.schemas import HOURLY_SCHEMA, MANOEUVRE_SCHEMA, SEGMENT_SCHEMA
from seclayer.ingest.schema import STATE_SCHEMA

WINDOW = {"start": T0 - timedelta(hours=1), "end": T0 + timedelta(hours=2)}
H = timedelta(hours=1)


def run(states, **kw):
    return compute_airfield_features(states, TEST_FIELD, **{**WINDOW, **kw})


def approach(icao24="a00001", t0_s=0.0):
    return kinematic_track(
        icao24,
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=140,
        agl_ft=5000,
        cmds=[("straight", 660, -400)],
        t0_s=t0_s,
    )


def hour_row(res, hour: datetime) -> dict:
    return res.hourly.filter(pl.col("hour") == hour).row(0, named=True)


def test_hour_grid_and_attribution():
    # (a) arrival attributed to the hour of its last row
    res = run(make_states(approach("a00001", t0_s=-670), approach("a00002", t0_s=-660)))
    assert hour_row(res, T0 - H)["arrivals"] == 1
    assert hour_row(res, T0)["arrivals"] == 1

    # (b) partial coverage of the window edges, empty hours, densify
    data = make_states(approach("a00001", t0_s=-1200), approach("a00002", t0_s=1200))
    kw = {"start": T0 - H + timedelta(minutes=30), "end": T0 + 2 * H - timedelta(minutes=30)}
    res = run(data, **kw)
    assert res.hourly["hour"].to_list() == [T0 - H, T0, T0 + H]
    first, mid, last = (res.hourly.row(i, named=True) for i in range(3))
    assert first["covered_frac"] == pytest.approx(0.5)
    assert first["complete"] is False
    assert mid["complete"] is True
    assert last["covered_frac"] == pytest.approx(0.5)
    sparse = run(approach("a00001", t0_s=-1200), start=T0 - 2 * H, end=T0 + 2 * H)
    assert sparse.hourly.height == 4
    empty = sparse.hourly.filter(pl.col("hour") != T0 - H)
    for col in ("n_samples", "active_bins_10m", "arrivals", "departures", "unique_aircraft"):
        assert empty[col].to_list() == [0, 0, 0], col
    dense_off = run(approach("a00001", t0_s=-1200), start=T0 - 2 * H, end=T0 + 2 * H, densify=False)
    assert dense_off.hourly["hour"].to_list() == [T0 - H]

    # (c) no start/end: a row exactly on the hour yields that hour
    res = compute_airfield_features(approach("a00001", t0_s=3600 - 660), TEST_FIELD)
    assert T0 + H in res.hourly["hour"].to_list()
    assert hour_row(res, T0 + H)["arrivals"] == 1


def test_coverage_counts():
    high = waypoint_track("c00001", [(3000, -20, 20, 25000), (4200, 20, 20, 25000)])
    low = waypoint_track("c00002", [(0, -10, 0, 2000), (1190, -10, 0, 2000)])
    parked = with_ground_rows(
        kinematic_track("c00003", x_km=1, y_km=1, heading_deg=0, speed_kt=0, agl_ft=0, cmds=[], t0_s=3690), 5
    ).filter(pl.col("on_ground"))
    res = run(make_states(high, low, parked))
    h19, h20 = hour_row(res, T0), hour_row(res, T0 + H)
    assert (h19["unique_aircraft"], h20["unique_aircraft"]) == (2, 1)
    assert (h19["n_samples"], h20["n_samples"]) == (180, 61)
    assert (h19["n_samples_low"], h20["n_samples_low"]) == (120, 0)
    assert (h19["n_samples_enroute"], h20["n_samples_enroute"]) == (60, 61)
    assert (h19["n_samples_ground"], h20["n_samples_ground"]) == (0, 5)
    assert (h19["active_bins_10m"], h20["active_bins_10m"]) == (3, 2)
    assert res.diagnostics["TEST"]["n_ground_only_dropped"] == 1


def test_data_intervals_gap_marks_incomplete():
    start, end = T0 - H, T0 + 2 * H
    data = make_states(approach("a00001", t0_s=-3600 + 600), approach("a00002", t0_s=3600 + 600))
    gaps = [(start, T0 + timedelta(minutes=10)), (T0 + timedelta(minutes=50), end)]
    res = run(data, data_intervals=gaps)
    h18, h19, h20 = (res.hourly.row(i, named=True) for i in range(3))
    assert h19["covered_frac"] == pytest.approx(1 / 3)
    assert h19["complete"] is False
    assert h19["n_samples"] == 0
    assert h19["movements"] == 0
    assert h18["complete"] and h20["complete"]

    assert hour_row(run(data, data_intervals=None), T0)["complete"] is True
    touching = run(data, data_intervals=[(start, T0), (T0, end)])
    assert touching.hourly["complete"].to_list() == [True, True, True]

    edge = run(approach("a00003", t0_s=-180), data_intervals=gaps)
    assert edge.segments["censored_end"][0] is True


def test_schemas_empty_and_keep_points():
    empty = pl.DataFrame(schema=STATE_SCHEMA)
    for kw in ({}, WINDOW):
        res = compute_airfield_features(empty, TEST_FIELD, **kw)
        assert res.segments.schema == dict(SEGMENT_SCHEMA)
        assert res.manoeuvres.schema == dict(MANOEUVRE_SCHEMA)
        assert res.hourly.schema == dict(HOURLY_SCHEMA)
        assert res.points is None
    assert res.hourly.height == 3
    assert not any(res.hourly.select(pl.col(pl.Int32).sum()).row(0))
    assert compute_airfield_features(empty, TEST_FIELD).hourly.is_empty()

    res = run(approach(), keep_points=True)
    assert res.segments.schema == dict(SEGMENT_SCHEMA)
    assert res.manoeuvres.schema == dict(MANOEUVRE_SCHEMA)
    assert res.hourly.schema == dict(HOURLY_SCHEMA)
    assert {"segment_id", "agl_ft", "dist_km", "heading_deg"} <= set(res.points.columns)
    assert run(approach()).points is None

    with pytest.raises(ValueError, match="timezone"):
        run(approach(), start=datetime(2025, 9, 22, 18, 0))
    with pytest.raises(ValueError, match="icao24"):
        run(approach().drop("icao24"))


def test_two_close_fields():
    other = field_at("TST2", x_km=70, y_km=0)
    res = compute_features(approach(), [TEST_FIELD, other], **WINDOW)
    hourly = res.hourly
    assert set(hourly["airfield"].to_list()) == {"TEST", "TST2"}
    test_h = hourly.filter(pl.col("airfield") == "TEST")
    tst2_h = hourly.filter(pl.col("airfield") == "TST2")
    assert test_h["arrivals"].sum() == 1
    for col in ("arrivals", "departures", "diversions"):
        assert tst2_h[col].sum() == 0
    assert set(res.diagnostics) == {"TEST", "TST2"}
    assert res.segments["airfield"].to_list() == ["TEST"]
