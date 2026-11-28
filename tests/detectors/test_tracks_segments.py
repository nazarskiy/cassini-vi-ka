import dataclasses
import random
from datetime import timedelta

import polars as pl
import pytest
from synth import (
    T0,
    TEST_FIELD,
    kinematic_track,
    make_states,
    waypoint_track,
    with_ground_rows,
)

from seclayer.detectors.config import DEFAULT_CONFIG, TrackConfig
from seclayer.detectors.features import compute_airfield_features

WINDOW = {"start": T0 - timedelta(hours=1), "end": T0 + timedelta(hours=2)}


def run(states, **kw):
    return compute_airfield_features(states, TEST_FIELD, **{**WINDOW, **kw})


def approach(icao24="a00001", step_s=10.0, t0_s=0.0, **kw):
    return kinematic_track(
        icao24,
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=140,
        agl_ft=5000,
        cmds=[("straight", 660, -400)],
        step_s=step_s,
        t0_s=t0_s,
        **kw,
    )


def test_input_forms_and_normalisation():
    base = approach()
    rng = random.Random(7)
    with_track = base.with_columns(
        pl.Series("track_deg", [rng.uniform(0, 360) for _ in range(base.height)], dtype=pl.Float32)
    )
    with_nulls = base.with_columns(
        pl.when(pl.int_range(pl.len()) % 5 == 4).then(None).otherwise(pl.col("alt_baro_ft")).alias("alt_baro_ft")
    )
    shuffled = pl.concat([base, base]).sample(fraction=1.0, shuffle=True, seed=3)
    variants = {
        "plain": base,
        "lazy": base.lazy(),
        "dup_shuffled": shuffled,
        "track_deg": with_track,
        "null_alt": with_nulls,
    }
    ids = set()
    for name, states in variants.items():
        res = run(states)
        assert res.segments.height == 1, name
        assert res.segments["landed"][0] is True, name
        ids.add(res.segments["segment_id"][0])
    assert len(ids) == 1


def test_jump_outlier_dropped():
    base = approach()
    jumped = base.with_columns(
        pl.when(pl.int_range(pl.len()) == 20).then(pl.col("lat") + 0.1).otherwise(pl.col("lat")).alias("lat")
    )
    res = run(jumped)
    assert res.segments.height == 1
    assert res.segments["n_airborne"][0] == 66
    assert res.segments["landed"][0] is True
    assert res.diagnostics["TEST"]["n_jump_dropped"] == 1


def _high_hole():
    return kinematic_track(
        "b00001",
        x_km=-50,
        y_km=10,
        heading_deg=90,
        speed_kt=450,
        agl_ft=35000,
        cmds=[("straight", 100), ("gap", 120), ("straight", 100)],
    )


def _bridged_on_final():
    return kinematic_track(
        "b00002",
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=140,
        agl_ft=5000,
        cmds=[("straight", 600, -430), ("gap", 120), ("straight", 10)],
    )


def _boundary_60_70():
    full = waypoint_track("b00003", [(0, -20, 10, 35000), (240, 35, 10, 35000)])
    keep = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 160, 230, 240]
    secs = (pl.col("t").dt.epoch("ms") - int(T0.timestamp() * 1000)) // 1000
    return full.filter(secs.is_in(keep))


def _ground_to_air():
    ground = with_ground_rows(approach("b00004"), 3)
    climb = kinematic_track(
        "b00004",
        x_km=-2.4,
        y_km=0,
        heading_deg=90,
        speed_kt=160,
        agl_ft=450,
        cmds=[("straight", 200, 2500)],
        t0_s=700,
    )
    return make_states(ground, climb)


@pytest.mark.parametrize(
    ("build", "n_segments", "landed"),
    [
        (_high_hole, 2, None),
        (_bridged_on_final, 1, True),
        (_boundary_60_70, 2, None),
        (_ground_to_air, 2, None),
    ],
    ids=["high_hole", "bridged_on_final", "60_70_boundary", "ground_to_air"],
)
def test_gap_rules(build, n_segments, landed):
    res = run(build())
    segs = res.segments.sort("t_first")
    assert segs.height == n_segments
    assert segs["segment_id"].n_unique() == n_segments
    if landed is not None:
        assert segs["landed"][0] is landed
    if build is _ground_to_air:
        assert segs["after_ground"].to_list() == [False, True]


def test_gap_bridged_at_tier2_edge():
    states = waypoint_track(
        "b00005",
        [(0, -50, 0, 8000), (500, -14, 0, 3300), (660, -2.5, 0, 450)],
        drop_between_s=(500, 600),
    )
    res = run(states)
    assert res.segments.height == 1
    assert res.segments["landed"][0] is True
    assert res.hourly["arrivals"].sum() == 1


def test_heading_wrap_across_north():
    states = kinematic_track(
        "b00006", x_km=0, y_km=0, heading_deg=350, speed_kt=200, agl_ft=4000, cmds=[("turn", 360, 3)]
    )
    cum = run(states).segments["cum_turn_deg"][0]
    assert 329 <= cum <= 360


def test_config_validation():
    bad = [
        {"r_near_km": 20},
        {"gap_split_s": 0},
        {"hold_max_r_km": 60},
        {"low_near_km": 10},
        {"low_near_agl_ft": 3000},
        {"min_covered_frac": 1.5},
    ]
    for kw in bad:
        with pytest.raises(ValueError):
            TrackConfig(**kw)
    assert dataclasses.replace(DEFAULT_CONFIG, div_other_field_km=0).div_other_field_km == 0
