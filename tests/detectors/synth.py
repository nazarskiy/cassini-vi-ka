"""Synthetic ADS-B track generators for the T04 tests.

Positions use the same local projection as seclayer.detectors.geometry.project_expr, anchored on TEST_FIELD,
so kilometre offsets are exact.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import h3
import polars as pl

from seclayer.airfields import Airfield
from seclayer.detectors.geometry import KM_PER_DEG
from seclayer.ingest.schema import conform

T0 = datetime(2025, 9, 22, 19, 0, 0, tzinfo=UTC)
_T0_MS = int(T0.timestamp() * 1000)
_LAT0, _LON0 = 55.6181, 12.6508
_KM_PER_LON = math.cos(math.radians(_LAT0)) * KM_PER_DEG
_KT_TO_KM_S = 1 / 1943.84
_ELEV_FT = 17

TEST_FIELD = Airfield(
    icao="TEST",
    name="Test field",
    lat=_LAT0,
    lon=_LON0,
    elev_ft=_ELEV_FT,
    h3=h3.latlng_to_cell(_LAT0, _LON0, 7),
)

# Four-minute racetrack with standard-rate turns.
CIRCUIT: list[tuple] = [("straight", 60, 0), ("turn", 180, 3, 0), ("straight", 60, 0), ("turn", 180, 3, 0)]


def _latlon(x_km: float, y_km: float) -> tuple[float, float]:
    return _LAT0 + y_km / KM_PER_DEG, _LON0 + x_km / _KM_PER_LON


def field_at(icao: str, x_km: float, y_km: float, elev_ft: int = _ELEV_FT) -> Airfield:
    """Another field, offset from TEST_FIELD by (x_km east, y_km north)."""
    lat, lon = _latlon(x_km, y_km)
    return Airfield(icao, f"{icao} field", lat, lon, elev_ft, h3.latlng_to_cell(lat, lon, 7))


def _frame(
    icao24: str,
    t_s: Sequence[float],
    x: Sequence[float],
    y: Sequence[float],
    agl: Sequence[float],
    speed_kt: float | None,
    callsign: str | None,
) -> pl.DataFrame:
    latlon = [_latlon(a, b) for a, b in zip(x, y, strict=True)]
    n = len(t_s)
    df = pl.DataFrame(
        {
            "icao24": [icao24] * n,
            "t": pl.Series([_T0_MS + round(t * 1000) for t in t_s], dtype=pl.Int64).cast(pl.Datetime("ms", "UTC")),
            "lat": [p[0] for p in latlon],
            "lon": [p[1] for p in latlon],
            "alt_baro_ft": pl.Series([round(a + _ELEV_FT) for a in agl], dtype=pl.Int64),
            "gs_kt": [speed_kt] * n,
            "on_ground": [False] * n,
            "callsign": [callsign] * n,
            "source": ["test"] * n,
        }
    )
    return conform(df)


def kinematic_track(
    icao24: str,
    *,
    x_km: float,
    y_km: float,
    heading_deg: float,
    speed_kt: float,
    agl_ft: float,
    cmds: Sequence[tuple],
    step_s: float = 10.0,
    t0_s: float = 0.0,
    callsign: str | None = None,
) -> pl.DataFrame:
    """Integrates at 1 s. cmds: ("straight", seconds[, climb_fpm]) | ("turn", degrees, rate_dps[, climb_fpm])
    (+ right, - left) | ("gap", seconds) (keeps flying level, no rows until it ends). Emits a row at t0_s and
    then every step_s; after a gap the next row is emitted when the gap ends."""
    v = speed_kt * _KT_TO_KM_S
    x, y, hdg, agl = x_km, y_km, heading_deg, agl_ft
    elapsed = 0.0
    next_emit = 0.0
    rows: list[tuple[float, float, float, float]] = []

    def emit() -> None:
        nonlocal next_emit
        rows.append((t0_s + elapsed, x, y, agl))
        next_emit = elapsed + step_s

    emit()
    for cmd in cmds:
        kind = cmd[0]
        if kind == "straight":
            dur, climb, rate, sign = cmd[1], (cmd[2] if len(cmd) > 2 else 0.0), 0.0, 1.0
        elif kind == "turn":
            deg, rate = cmd[1], cmd[2]
            dur, climb, sign = abs(deg) / rate, (cmd[3] if len(cmd) > 3 else 0.0), math.copysign(1.0, deg)
        elif kind == "gap":
            dur, climb, rate, sign = cmd[1], 0.0, 0.0, 1.0
        else:
            raise ValueError(f"unknown command {kind!r}")
        remaining = float(dur)
        while remaining > 1e-9:
            dt = min(1.0, remaining)
            hdg += sign * rate * dt
            x += v * dt * math.sin(math.radians(hdg))
            y += v * dt * math.cos(math.radians(hdg))
            agl += climb / 60.0 * dt
            elapsed += dt
            remaining -= dt
            if kind != "gap" and elapsed >= next_emit - 1e-9:
                emit()
        if kind == "gap":
            next_emit = elapsed  # emit as soon as the next command moves the aircraft
            emit()
    t_s, xs, ys, agls = zip(*rows, strict=True)
    return _frame(icao24, t_s, xs, ys, agls, speed_kt, callsign)


def waypoint_track(
    icao24: str,
    waypoints: Sequence[tuple[float, float, float, float]],
    step_s: float = 10.0,
    drop_between_s: tuple[float, float] | None = None,
) -> pl.DataFrame:
    """waypoints = (t_s, x_km, y_km, agl_ft), linear interpolation, rows every step_s from the first to the
    last t. drop_between_s = (a, b) removes rows with a < t < b (a coverage hole)."""
    t_end = waypoints[-1][0]
    ts: list[float] = []
    t = waypoints[0][0]
    while t <= t_end + 1e-9:
        ts.append(t)
        t += step_s
    if drop_between_s is not None:
        a, b = drop_between_s
        ts = [t for t in ts if not (a < t < b)]
    xs, ys, agls = [], [], []
    for t in ts:
        i = max(j for j in range(len(waypoints)) if waypoints[j][0] <= t) if t < t_end else len(waypoints) - 2
        (t1, x1, y1, a1), (t2, x2, y2, a2) = waypoints[i], waypoints[i + 1]
        f = (t - t1) / (t2 - t1)
        xs.append(x1 + f * (x2 - x1))
        ys.append(y1 + f * (y2 - y1))
        agls.append(a1 + f * (a2 - a1))
    return _frame(icao24, ts, xs, ys, agls, None, None)


def with_ground_rows(df: pl.DataFrame, n: int, step_s: float = 10.0, dx_km: float = 0.01) -> pl.DataFrame:
    """Append n on_ground rows (altitude null) after the last row of df, creeping east by dx_km per row."""
    last = df.sort("t").tail(1).row(0, named=True)
    rows = []
    for k in range(1, n + 1):
        rows.append(
            {
                **last,
                "t": last["t"] + timedelta(seconds=step_s * k),
                "lon": last["lon"] + dx_km * k / _KM_PER_LON,
                "alt_baro_ft": None,
                "alt_geom_ft": None,
                "on_ground": True,
            }
        )
    return pl.concat([df, pl.DataFrame(rows, schema=df.schema)])


def make_states(*tracks: pl.DataFrame) -> pl.DataFrame:
    return pl.concat(list(tracks))
