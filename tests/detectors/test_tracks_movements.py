from datetime import timedelta

import polars as pl
import pytest
from synth import T0, TEST_FIELD, kinematic_track, waypoint_track, with_ground_rows

from seclayer.detectors.features import compute_airfield_features

WINDOW = {"start": T0 - timedelta(hours=1), "end": T0 + timedelta(hours=2)}


def run(states, **kw):
    return compute_airfield_features(states, TEST_FIELD, **{**WINDOW, **kw})


def approach(icao24="a00001", step_s=10.0):
    return kinematic_track(
        icao24,
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=140,
        agl_ft=5000,
        cmds=[("straight", 660, -400)],
        step_s=step_s,
    )


@pytest.mark.parametrize("step_s", [10.0, 15.0, 20.0])
def test_approach_and_departure_sampling(step_s):
    states = approach(step_s=step_s)
    res = run(states)
    assert res.segments.height == 1
    seg = res.segments.row(0, named=True)
    if step_s == 10.0:
        assert seg["n_airborne"] == 67
    assert seg["landed"] is True
    assert seg["movement_evidence"] == "track_near"
    assert seg["d_last_km"] == pytest.approx(2.5, abs=0.3)
    assert seg["agl_last_ft"] == pytest.approx(600, abs=30 if step_s < 20 else 60)
    assert seg["classification"] == "arrival"
    assert not (seg["departed"] or seg["held"] or seg["go_around"] or seg["diverted"])
    assert seg["cum_turn_deg"] < 1
    assert seg["t_touchdown"] == states["t"].max()
    assert seg["censored_end"] is False

    cut = run(states, end=states["t"].max() + timedelta(seconds=100))
    assert cut.segments["censored_end"][0] is True
    assert cut.segments["landed"][0] is True

    dep_states = kinematic_track(
        "a00002",
        x_km=2,
        y_km=0,
        heading_deg=90,
        speed_kt=160,
        agl_ft=450,
        cmds=[("straight", 400, 2500)],
        step_s=step_s,
    )
    dep = run(dep_states).segments.row(0, named=True)
    assert dep["departed"] is True
    assert dep["classification"] == "departure"
    assert dep["t_liftoff"] == dep_states["t"].min()
    assert dep["d_first_km"] == pytest.approx(2.0, abs=0.1)
    assert dep["landed"] is False


def test_ground_rows():
    states = approach()
    plain = run(states).segments.row(0, named=True)
    seg = run(with_ground_rows(states, 3)).segments.row(0, named=True)
    assert seg["landed"] is True
    assert seg["movement_evidence"] == "ground"
    assert seg["cum_turn_deg"] == plain["cum_turn_deg"]

    only_ground = with_ground_rows(
        kinematic_track(
            "g00001", x_km=0.5, y_km=0, heading_deg=90, speed_kt=5, agl_ft=0, cmds=[], t0_s=0
        ),
        5,
    ).filter(pl.col("on_ground"))
    res = run(only_ground)
    assert res.segments.is_empty()
    assert res.diagnostics["TEST"]["n_ground_only_dropped"] == 1


def test_touch_and_go_counts_arrival_and_departure():
    go_around_and_leave = [
        (0, -50, 0, 5000),
        (650, -3, 0, 420),
        (750, 5, 0, 2000),
        (800, 9, 0, 3000),
        (860, 9, -8, 4000),
        (1100, -12, -8, 4900),
    ]
    df = waypoint_track("t00001", go_around_and_leave)
    touch = T0 + timedelta(seconds=650)
    df = df.with_columns(
        (pl.col("t") == touch).alias("on_ground"),
        pl.when(pl.col("t") == touch).then(None).otherwise(pl.col("alt_baro_ft")).alias("alt_baro_ft"),
    )
    res = run(df)
    assert res.segments.height == 2
    assert res.hourly["arrivals"].sum() == 1
    assert res.hourly["departures"].sum() == 1
    assert res.hourly["go_arounds"].sum() == 0


def _short():
    return kinematic_track(
        "o00003", x_km=-3, y_km=0, heading_deg=90, speed_kt=140, agl_ft=1500, cmds=[("straight", 10)]
    )


def _far_descent():
    return waypoint_track("o00004", [(0, -50, 0, 6000), (600, -31, 0, 180)])


def _level(y_km):
    return kinematic_track(
        "o00001", x_km=-50, y_km=y_km, heading_deg=90, speed_kt=450, agl_ft=35000, cmds=[("straight", 250)]
    )


@pytest.mark.parametrize(
    ("states", "classification", "min_dist", "too_short"),
    [
        (_level(10), "overflight", 10.0, 0),
        (_level(40), "other", 40.0, 0),
        (_short(), "other", None, 1),
        (_far_descent(), "other", None, 0),
    ],
    ids=["overflight", "far_transit", "too_short", "descent_ends_far"],
)
def test_classification_other_cases(states, classification, min_dist, too_short):
    res = run(states)
    seg = res.segments.row(0, named=True)
    assert seg["classification"] == classification
    if min_dist is not None:
        assert seg["min_dist_km"] == pytest.approx(min_dist, abs=0.2)
    assert res.diagnostics["TEST"]["n_too_short"] == too_short
    assert not (seg["landed"] or seg["departed"] or seg["held"] or seg["go_around"] or seg["diverted"])
