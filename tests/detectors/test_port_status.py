import json
from datetime import timedelta

import pytest
from vessel_helpers import D0, HAMINA, HELSINKI, IMO_B, make_states, make_static, make_watchlist, pos

from seclayer.detectors.port_status import NOW_WINDOW, port_status

NOW = D0 + timedelta(hours=12)
S = timedelta(seconds=1)
M = timedelta(minutes=1)
NOWIN = NOW - 5 * M


def ps(rows, ports=(HAMINA,), static=None, wl=None, **kw):
    return port_status(make_states(rows), static if static is not None else make_static(),
                       wl if wl is not None else make_watchlist(), list(ports), NOW, **kw)


def test_counts_by_nav_status():
    nav = [0, 8, 1, 5, 5, 6, None]
    rows = [pos(HAMINA, 2, NOWIN, mmsi=f"2000000{i:02d}", nav=n) for i, n in enumerate(nav)]
    (p,) = ps(rows)
    assert (p.vessels_now, p.underway, p.at_anchor, p.moored) == (7, 2, 1, 2)


def test_window_edges():
    rows = [
        pos(HAMINA, 2, NOW - NOW_WINDOW, mmsi="200000001"),
        pos(HAMINA, 2, NOW - NOW_WINDOW + S, mmsi="200000002"),
        pos(HAMINA, 2, NOW + S, mmsi="200000003"),
        pos(HAMINA, 30, NOWIN, mmsi="200000004"),
    ]
    (p,) = ps(rows)
    assert p.vessels_now == 1


def test_latest_position_decides_status():
    rows = [pos(HAMINA, 2, NOW - 10 * M, nav=0), pos(HAMINA, 2, NOW - 2 * M, nav=5)]
    (p,) = ps(rows)
    assert (p.vessels_now, p.underway, p.moored) == (1, 0, 1)


def test_watchlisted_now():
    wl = make_watchlist(
        {"entity_id": "A", "mmsi": "273000002", "risk_class": "sanction"},
        {"entity_id": "B", "imo": IMO_B, "risk_class": "shadow_fleet"},
    )
    st = make_static(("273000001", IMO_B, "VIA IMO", None, 80, D0), ("273000002", None, "BY MMSI", None, 80, D0))
    rows = [pos(HAMINA, 2, NOWIN, mmsi="273000002"), pos(HAMINA, 2, NOWIN, mmsi="273000001"),
            pos(HAMINA, 2, NOWIN, mmsi="200000009")]
    (p,) = ps(rows, static=st, wl=wl)
    assert p.watchlisted_now == [
        {"mmsi": "273000001", "name": "VIA IMO", "risk": "shadow_fleet"},
        {"mmsi": "273000002", "name": "BY MMSI", "risk": "sanction"},
    ]


def test_last_position_at():
    old = NOW - 3 * timedelta(hours=1)
    (p,) = ps([pos(HAMINA, 2, old)])
    assert p.vessels_now == 0 and p.last_position_at == old
    (p,) = ps([])
    assert p.last_position_at is None


def test_multiple_ports_order_and_empty():
    rows = [pos(HELSINKI, 1, NOWIN)]
    out = ps(rows, ports=(HAMINA, HELSINKI))
    assert [p.locode for p in out] == ["FIHMN", "FIHEL"] and [p.vessels_now for p in out] == [0, 1]
    for p in ps([], ports=(HAMINA, HELSINKI)):
        assert p.vessels_now == 0 and p.watchlisted_now == []
    assert ps(rows, ports=()) == []
    with pytest.raises(ValueError):
        port_status(make_states(rows), make_static(), make_watchlist(), [HAMINA], NOW.replace(tzinfo=None))


def test_as_dict_shape():
    (p,) = ps([pos(HAMINA, 2, NOWIN)])
    d = p.as_dict()
    assert list(d) == ["locode", "name", "vessels_now", "underway", "at_anchor", "moored", "watchlisted_now",
                       "last_position_at"]
    json.dumps(d)
    assert d["last_position_at"].endswith("Z")
    assert ps([])[0].as_dict()["last_position_at"] is None
