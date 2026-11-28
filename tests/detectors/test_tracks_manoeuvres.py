import dataclasses
import math
from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest
from synth import (
    CIRCUIT,
    T0,
    TEST_FIELD,
    field_at,
    kinematic_track,
    make_states,
    waypoint_track,
)

from seclayer.detectors.config import DEFAULT_CONFIG
from seclayer.detectors.features import compute_airfield_features

WINDOW = {"start": T0 - timedelta(hours=1), "end": T0 + timedelta(hours=2)}
H = timedelta(hours=1)


def run(states, **kw):
    return compute_airfield_features(states, TEST_FIELD, **{**WINDOW, **kw})


def seg_row(res):
    assert res.segments.height == 1
    return res.segments.row(0, named=True)


def racetrack(icao24="a00003", circuits=2, step_s=10.0, agl=4000, x=-30, t0_s=0.0, tail=None):
    cmds = CIRCUIT * circuits + (tail if tail is not None else [("straight", 260, -830)])
    return kinematic_track(
        icao24, x_km=x, y_km=0, heading_deg=90, speed_kt=200, agl_ft=agl, cmds=cmds, step_s=step_s, t0_s=t0_s
    )


@pytest.mark.parametrize("circuits", [2, 3])
@pytest.mark.parametrize("step_s", [10.0, 15.0, 20.0])
def test_racetrack_hold_then_land(circuits, step_s):
    res = run(racetrack(circuits=circuits, step_s=step_s))
    seg = seg_row(res)
    assert seg["held"] is True
    assert res.manoeuvres.height == 1
    hold = res.manoeuvres.row(0, named=True)
    assert hold["kind"] == "hold"
    assert T0 + timedelta(seconds=240) <= hold["t_start"] <= T0 + timedelta(seconds=300)
    assert hold["turn_deg"] >= 700
    assert hold["censored_start"] is True
    assert seg["landed"] is True
    assert seg["classification"] == "arrival"
    assert seg["diverted"] is False


@pytest.mark.parametrize(
    "cmds_agl_x",
    [
        ([("straight", 60, 0), ("turn", 270, 3), ("straight", 200, 0)], 4000, -30),
        (CIRCUIT * 3, 1200, -5),
        (CIRCUIT * 3, 18000, -30),
    ],
    ids=["partial_turn", "low_circuits", "high_loiter"],
)
def test_hold_negative_cases(cmds_agl_x):
    cmds, agl, x = cmds_agl_x
    states = kinematic_track(
        "a00004", x_km=x, y_km=0, heading_deg=90, speed_kt=200, agl_ft=agl, cmds=cmds
    )
    res = run(states)
    assert res.manoeuvres.filter(pl.col("kind") == "hold").is_empty()
    assert res.segments["held"][0] is False


def test_open_hold_is_holding_not_diversion():
    res = run(racetrack(circuits=3, tail=[]))
    seg = seg_row(res)
    assert seg["held"] is True
    assert seg["diverted"] is False
    assert seg["classification"] == "holding"


def test_hold_overlap_counting():
    states = kinematic_track(
        "a00005",
        x_km=-30,
        y_km=0,
        heading_deg=90,
        speed_kt=200,
        agl_ft=4000,
        cmds=CIRCUIT * 10,
        t0_s=-1200,
    )
    res = run(states, start=T0 - H, end=T0 + H)
    holds = res.manoeuvres.filter(pl.col("kind") == "hold")
    assert holds.height == 1
    row = holds.row(0, named=True)
    assert abs((row["t_start"] - (T0 - timedelta(minutes=16))).total_seconds()) < 90
    assert abs((row["t_end"] - (T0 + timedelta(minutes=20))).total_seconds()) < 90
    h18, h19 = (res.hourly.row(i, named=True) for i in range(2))
    assert (h18["holds"], h19["holds"]) == (1, 1)
    assert (h18["aircraft_holding"], h19["aircraft_holding"]) == (1, 1)
    assert (h18["holds_started"], h19["holds_started"]) == (1, 0)

    res = run(states, start=T0 - H, end=T0 + 2 * H)
    assert res.hourly["holds"].to_list() == [1, 1, 0]
    assert res.hourly["aircraft_holding"].to_list() == [1, 1, 0]


GO_AROUND_THEN_LAND = [
    (0, -50, 0, 5000),
    (650, -3, 0, 420),
    (750, 5, 0, 2000),
    (800, 9, 0, 3000),
    (860, 9, -8, 3000),
    (960, -8, -8, 3000),
    (1040, -9, -3, 2500),
    (1090, -9, 0, 2000),
    (1160, -2.5, 0, 450),
]
GO_AROUND_AND_LEAVE = [
    (0, -50, 0, 5000),
    (650, -3, 0, 420),
    (750, 5, 0, 2000),
    (800, 9, 0, 3000),
    (860, 9, -8, 4000),
    (1100, -12, -8, 4900),
]


@pytest.mark.parametrize("waypoints", [GO_AROUND_THEN_LAND, GO_AROUND_AND_LEAVE], ids=["then_land", "and_leave"])
def test_go_around_cases(waypoints):
    res = run(waypoint_track("g00001", waypoints))
    gas = res.manoeuvres.filter(pl.col("kind") == "go_around")
    assert gas.height == 1
    ga = gas.row(0, named=True)
    assert abs((ga["t_key"] - (T0 + timedelta(seconds=650))).total_seconds()) <= 10
    assert ga["agl_ft"] == pytest.approx(420, abs=30)
    assert ga["dist_km"] == pytest.approx(3.0, abs=0.3)
    assert ga["climb_ft"] >= 1000
    assert ga["t_start"] == ga["t_end"] == ga["t_key"]
    seg = seg_row(res)
    assert seg["go_around"] is True
    assert seg["diverted"] is False
    if waypoints is GO_AROUND_THEN_LAND:
        assert seg["landed"] is True
        assert seg["classification"] == "arrival"
    else:
        assert seg["landed"] is False
        assert seg["classification"] == "go_around"


def test_no_go_around_without_climb_or_descent():
    level = kinematic_track(
        "l00001", x_km=-20, y_km=0, heading_deg=90, speed_kt=140, agl_ft=800, cmds=[("straight", 400)]
    )
    departure = kinematic_track(
        "l00002", x_km=2, y_km=0, heading_deg=90, speed_kt=160, agl_ft=450, cmds=[("straight", 400, 2500)]
    )
    res = run(make_states(level, departure))
    assert res.manoeuvres.is_empty()


def test_diversion_approach_abort():
    states = kinematic_track(
        "d00001",
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=250,
        agl_ft=9000,
        cmds=[("straight", 180, -1000), ("turn", 180, 3), ("straight", 700, 1500)],
    )
    res = run(states)
    seg = seg_row(res)
    divs = res.manoeuvres.filter(pl.col("kind") == "diversion")
    assert divs.height == 1
    div = divs.row(0, named=True)
    assert div["subkind"] == "approach_abort"
    assert seg["min_dist_km"] == pytest.approx(24.6, abs=1)
    assert div["t_key"] == seg["t_min_dist"]
    assert div["t_start"] <= div["t_key"] <= div["t_end"]
    assert seg["diverted"] is True
    assert seg["landed"] is False
    assert seg["classification"] == "diversion_out"


def test_diversion_after_hold():
    states = racetrack(
        "d00002", circuits=2, agl=5000, tail=[("turn", 180, 3), ("straight", 700, 1500)]
    )
    res = run(states)
    seg = seg_row(res)
    assert seg["held"] is True
    assert seg["diverted"] is True
    assert seg["classification"] == "diversion_out"
    div = res.manoeuvres.filter(pl.col("kind") == "diversion").row(0, named=True)
    assert div["subkind"] == "after_hold"
    assert div["t_start"] <= div["t_key"] <= div["t_end"]
    hold = res.manoeuvres.filter(pl.col("kind") == "hold").row(0, named=True)
    assert div["t_start"] < hold["t_start"]  # closest approach precedes the first full circuit


def test_tangential_pass_and_other_field_guard():
    tangent = kinematic_track(
        "d00003", x_km=-50, y_km=25, heading_deg=90, speed_kt=250, agl_ft=9000, cmds=[("straight", 700, -400)]
    )
    res = run(tangent)
    assert seg_row(res)["diverted"] is False
    assert seg_row(res)["d_last_km"] > 40

    abort = kinematic_track(
        "d00004",
        x_km=-50,
        y_km=0,
        heading_deg=90,
        speed_kt=250,
        agl_ft=6000,
        cmds=[("straight", 180, -1000), ("turn", 180, 3), ("straight", 500, 100)],
    )
    other = (field_at("TST2", x_km=-75, y_km=-5),)
    assert seg_row(run(abort, other_airfields=other))["diverted"] is False
    cfg = dataclasses.replace(DEFAULT_CONFIG, div_other_field_km=0)
    res = run(abort, other_airfields=other, config=cfg)
    assert seg_row(res)["diverted"] is True
    assert res.manoeuvres["subkind"].to_list() == ["approach_abort"]


def _closure_tracks():
    tracks = []
    for i, minute in enumerate((5, 20, 35, 50)):
        t0_s = (minute - 60) * 60 - 660
        tracks.append(
            kinematic_track(
                f"c0000{i}", x_km=-50, y_km=0, heading_deg=90, speed_kt=140, agl_ft=5000,
                cmds=[("straight", 660, -400)], t0_s=t0_s,
            )
        )
    for i, minute in enumerate((10, 25, 40)):
        tracks.append(
            kinematic_track(
                f"c1000{i}", x_km=2, y_km=0, heading_deg=90, speed_kt=160, agl_ft=450,
                cmds=[("straight", 400, 2500)], t0_s=(minute - 60) * 60,
            )
        )
    leave = [("turn", 180, 3), ("straight", 700, 1500)]
    for i, tail in enumerate((leave, leave, [])):
        tracks.append(racetrack(f"c2000{i}", circuits=3, t0_s=60 * (i + 1), tail=tail))
    tracks.append(
        kinematic_track(
            "c30000", x_km=-50, y_km=10, heading_deg=90, speed_kt=450, agl_ft=35000,
            cmds=[("straight", 250)], t0_s=1800,
        )
    )
    return tracks


def test_closure_pattern_hourly():
    res = run(make_states(*_closure_tracks()), start=T0 - H, end=T0 + 2 * H)
    h18, h19, h20 = (res.hourly.row(i, named=True) for i in range(3))
    assert (h18["arrivals"], h18["departures"], h18["holds"], h18["diversions"]) == (4, 3, 0, 0)
    assert h18["complete"] is True
    assert (h19["arrivals"], h19["departures"], h19["movements"]) == (0, 0, 0)
    assert (h19["holds"], h19["aircraft_holding"], h19["diversions"]) == (3, 3, 2)
    assert h19["unique_aircraft"] >= 4
    assert h20["n_samples"] == 0
    assert h20["complete"] is True
    assert not any(h20[c] for c in ("arrivals", "departures", "holds", "diversions", "go_arounds"))


def test_hourly_manoeuvre_columns():
    """Stock/flow semantics of the hourly manoeuvre columns, with hand-made manoeuvre rows."""
    from datetime import datetime, UTC

    from seclayer.detectors.features import hourly_features
    from seclayer.detectors.schemas import MANOEUVRE_SCHEMA, conform_to

    def t(minute):
        return datetime(2025, 9, 22, 18, 0, tzinfo=UTC) + timedelta(minutes=minute)

    def row(kind, icao24, start, end, key):
        return {"manoeuvre_id": f"{icao24}{kind}", "segment_id": icao24, "airfield": "TEST", "icao24": icao24,
                "kind": kind, "t_start": t(start), "t_end": t(end), "t_key": t(key)}

    m = conform_to(
        pl.DataFrame(
            [
                row("hold", "aaa", 44, 80, 44),
                row("hold", "bbb", 70, 75, 70),
                row("go_around", "aaa", 130, 130, 130),
                row("diversion", "aaa", 50, 60, 75),
            ]
        ),
        MANOEUVRE_SCHEMA,
    )
    from seclayer.detectors.schemas import empty_segments

    points = pl.DataFrame(
        schema={"t_ms": pl.Int64, "icao24": pl.String, "on_ground": pl.Boolean, "agl_ft": pl.Float64, "dist_km": pl.Float64}
    )
    out = hourly_features(
        points, empty_segments(), m, TEST_FIELD, DEFAULT_CONFIG, t(0), t(180), [(t(0), t(180))], True
    )
    assert out["holds"].to_list() == [1, 2, 0]
    assert out["holds_started"].to_list() == [1, 1, 0]
    assert out["aircraft_holding"].to_list() == [1, 2, 0]
    assert out["diversions"].to_list() == [0, 1, 0]
    assert out["go_arounds"].to_list() == [0, 0, 1]


def _all_tracks():
    return [
        racetrack("i00001", circuits=2),
        racetrack("i00002", circuits=2, agl=5000, tail=[("turn", 180, 3), ("straight", 700, 1500)]),
        waypoint_track("i00003", GO_AROUND_THEN_LAND),
        waypoint_track("i00004", GO_AROUND_AND_LEAVE),
        kinematic_track(
            "i00005", x_km=-50, y_km=0, heading_deg=90, speed_kt=250, agl_ft=9000,
            cmds=[("straight", 180, -1000), ("turn", 180, 3), ("straight", 700, 1500)],
        ),
        kinematic_track(
            "i00006", x_km=-50, y_km=25, heading_deg=90, speed_kt=250, agl_ft=9000, cmds=[("straight", 700, -400)]
        ),
    ]


def test_manoeuvre_invariants():
    res = run(make_states(*_all_tracks()))
    m = res.manoeuvres
    assert {"hold", "go_around", "diversion"} <= set(m["kind"].to_list())
    assert m["manoeuvre_id"].n_unique() == m.height
    assert m.filter((pl.col("t_start") > pl.col("t_key")) | (pl.col("t_key") > pl.col("t_end"))).is_empty()
    k = math.cos(math.radians(TEST_FIELD.lat)) * 111.195
    dist = ((m["lon"] - TEST_FIELD.lon) * k) ** 2 + ((m["lat"] - TEST_FIELD.lat) * 111.195) ** 2
    assert (dist.sqrt() <= DEFAULT_CONFIG.r_context_km + 1e-3).all()
    assert m.filter(pl.col("kind") != "hold")["censored_start"].not_().all()


FIXTURES = sorted((Path(__file__).parent.parent / "fixtures" / "heatmap").glob("*.parquet"))


@pytest.mark.skipif(not FIXTURES, reason="tests/fixtures/heatmap/*.parquet not present")
def test_ekch_heatmap_regression():
    from seclayer.airfields import MONITORED

    for path in FIXTURES:
        res = compute_airfield_features(pl.read_parquet(path), MONITORED["EKCH"])
        if "2025-09-15" in path.name:
            assert res.manoeuvres.is_empty()
