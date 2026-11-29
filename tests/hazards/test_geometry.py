import math

import pytest

from seclayer.facilities.store import haversine_km
from seclayer.hazards.geometry import (
    bbox_intersects,
    distance_km_to_geometry,
    geom_bbox,
    geom_centroid,
    parse_wkt,
    point_in_geometry,
    simplify_geometry,
)


def square(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


SQUARE = {"type": "Polygon", "coordinates": [square(0, 40, 1, 41)]}
WITH_HOLE = {"type": "Polygon", "coordinates": [square(0, 40, 1, 41), square(0.4, 40.4, 0.6, 40.6)]}


def test_point_in_polygon_inside_outside_hole():
    assert point_in_geometry(0.2, 40.2, WITH_HOLE)
    assert not point_in_geometry(1.5, 40.5, WITH_HOLE)
    assert not point_in_geometry(0.5, 40.5, WITH_HOLE)  # inside the hole
    assert not point_in_geometry(0.5, 40.5, {"type": "Point", "coordinates": [0.5, 40.5]})
    multi = {"type": "MultiPolygon", "coordinates": [[square(0, 0, 1, 1)], [square(5, 5, 6, 6)]]}
    assert point_in_geometry(5.5, 5.5, multi)
    assert not point_in_geometry(3, 3, multi)


def test_distance_zero_inside():
    assert distance_km_to_geometry(0.5, 40.5, SQUARE) == 0.0


def test_distance_hole_measures_to_hole_edge():
    d = distance_km_to_geometry(0.5, 40.5, WITH_HOLE)
    assert d == pytest.approx(0.1 * math.cos(math.radians(40.5)) * 111.195, rel=0.02)


def test_distance_to_segment_known_value():
    d = distance_km_to_geometry(-0.1, 40.5, SQUARE)
    assert d == pytest.approx(0.1 * math.cos(math.radians(40.5)) * 111.195, rel=0.02)
    assert d == pytest.approx(8.5, rel=0.02)


def test_distance_point_haversine():
    g = {"type": "Point", "coordinates": [14.42, 50.08]}
    assert distance_km_to_geometry(14.0, 50.0, g) == pytest.approx(haversine_km(14.0, 50.0, 14.42, 50.08))


def test_centroid_polygon_and_point():
    assert geom_centroid({"type": "Point", "coordinates": [1.5, 2.5]}) == (1.5, 2.5)
    cx, cy = geom_centroid(SQUARE)
    assert (cx, cy) == pytest.approx((0.5, 40.5))
    big = {"type": "MultiPolygon", "coordinates": [[square(0, 0, 1, 1)], [square(10, 10, 14, 14)]]}
    assert geom_centroid(big) == pytest.approx((12.0, 12.0))  # largest outer ring only
    flat = {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [4, 0], [0, 0]]]}
    assert geom_centroid(flat) == (2.0, 0.0)  # degenerate: bbox centre
    assert geom_bbox(SQUARE) == (0, 40, 1, 41)


def test_bbox_intersects():
    assert bbox_intersects((0, 0, 2, 2), (1, 1, 3, 3))
    assert bbox_intersects((0, 0, 1, 1), (1, 1, 2, 2))  # touching counts
    assert not bbox_intersects((0, 0, 1, 1), (2, 2, 3, 3))


def test_parse_wkt_point_polygon_multipolygon_and_garbage():
    assert parse_wkt("POINT (14.42 50.08)") == {"type": "Point", "coordinates": [14.42, 50.08]}
    poly = parse_wkt("POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0), (0.2 0.2, 0.4 0.2, 0.4 0.4, 0.2 0.2))")
    assert poly["type"] == "Polygon" and len(poly["coordinates"]) == 2
    assert poly["coordinates"][0][2] == [1.0, 1.0]
    multi = parse_wkt("multipolygon (((0 0, 1 0, 1 1, 0 0)), ((5 5, 6 5, 6 6, 5 5)))")
    assert multi["type"] == "MultiPolygon" and len(multi["coordinates"]) == 2
    assert parse_wkt("POINT Z (1 2 3)") == {"type": "Point", "coordinates": [1.0, 2.0]}
    for bad in ("", "LINESTRING (0 0, 1 1)", "POINT EMPTY", "POINT (a b)", "POLYGON ((0 0, 1 1))",
                "POLYGON ((0 0, 1 0, 1 1, 0 0)", "POINT (1 2) trailing", None, "garbage"):
        assert parse_wkt(bad) is None


def _circle(n, r=1.0, cx=10.0, cy=50.0):
    pts = [[cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)] for i in range(n)]
    return [*pts, pts[0]]


def test_simplify_caps_vertices_keeps_closed_ring():
    g = {"type": "Polygon", "coordinates": [_circle(5000, r=0.5)]}
    out = simplify_geometry(g, max_vertices=100)
    ring = out["coordinates"][0]
    assert out["type"] == "Polygon"
    assert 4 <= len(ring) <= 100
    assert ring[0] == ring[-1]
    assert simplify_geometry(g, max_vertices=100) == out  # deterministic
    # shape preserved: bbox within one tolerance of the input
    bb = geom_bbox(out)
    assert bb == pytest.approx(geom_bbox(g), abs=0.05)
    # rounding to 5 dp
    assert all(round(c, 5) == c for p in ring for c in p)


def test_simplify_holes_dropped_when_degenerate():
    g = {"type": "Polygon", "coordinates": [square(0, 0, 1, 1), [[0.2, 0.2], [0.2, 0.2], [0.2, 0.2], [0.2, 0.2]]]}
    assert len(simplify_geometry(g)["coordinates"]) == 1


def test_simplify_multipolygon_keeps_largest_parts():
    parts = [[square(i * 10, 0, i * 10 + 1 + i, 1 + i)] for i in range(5)]  # growing size
    g = {"type": "MultiPolygon", "coordinates": parts}
    out = simplify_geometry(g, max_parts=2)
    assert out["type"] == "MultiPolygon" and len(out["coordinates"]) == 2
    mins = sorted(p[0][0][0] for p in out["coordinates"])
    assert mins == [30, 40]  # the two largest


def test_simplify_degenerate_returns_point():
    line = {"type": "Polygon", "coordinates": [[[1, 1], [2, 2], [3, 3], [1, 1]]]}
    assert simplify_geometry(line) == {"type": "Point", "coordinates": [2.0, 2.0]}
    same = {"type": "Polygon", "coordinates": [[[5, 6], [5, 6], [5, 6], [5, 6]]]}
    assert simplify_geometry(same) == {"type": "Point", "coordinates": [5.0, 6.0]}
    assert simplify_geometry({"type": "Point", "coordinates": [1.123456789, 2]})["coordinates"] == [1.12346, 2]
