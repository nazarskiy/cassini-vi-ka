"""Approximate European monitoring region (EU27 + EEA + UK + CH). Not sovereign airspace."""

from __future__ import annotations

from collections.abc import Sequence

Polygon = list[tuple[float, float]]  # (lon, lat) vertices, implicit closing edge
BBox4 = tuple[float, float, float, float]  # (min_lon, min_lat, max_lon, max_lat)

EUROPE_POLYGON: Polygon = [
    (-10.7, 36.0), (-5.0, 36.0), (-1.0, 36.3), (3.0, 38.2), (7.0, 38.3), (10.0, 38.3), (12.0, 36.4),
    (12.0, 35.3), (15.5, 35.4), (19.0, 36.0), (23.0, 34.6), (26.5, 34.6), (28.5, 35.8), (26.0, 40.3),
    (26.4, 41.0), (26.6, 41.8), (28.1, 41.95), (28.4, 43.4), (29.0, 44.2), (29.8, 44.8), (29.8, 45.4),
    (28.2, 45.5), (27.6, 47.0), (26.6, 48.2), (24.2, 47.9), (22.9, 48.4), (22.5, 49.05), (22.7, 49.1),
    (24.1, 50.5), (23.6, 51.5), (23.6, 52.0), (23.9, 52.8), (23.5, 53.9), (24.5, 53.95), (25.5, 54.2),
    (25.75, 54.55), (26.2, 55.0), (26.6, 55.7), (27.2, 56.0), (28.2, 56.1), (27.9, 57.5), (27.5, 58.2),
    (28.0, 59.4), (28.5, 60.6), (30.0, 61.6), (31.6, 62.9), (29.9, 64.5), (30.0, 65.2), (29.3, 66.0),
    (29.1, 67.2), (30.0, 67.7), (29.3, 68.8), (28.9, 69.1), (30.8, 69.8), (31.3, 70.2), (31.3, 71.5),
    (-10.7, 71.5),
]
EUROPE_BOXES: list[BBox4] = [
    (32.2, 34.5, 34.7, 35.8),  # Cyprus
    (-25.0, 63.0, -13.0, 67.0),  # Iceland
    (10.0, 76.0, 34.0, 81.0),  # Svalbard
]
EUROPE_EXCLUDE: list[BBox4] = [(19.6, 54.3, 22.9, 55.3)]  # Kaliningrad oblast (also clips a little Polish/Lithuanian land)


def point_in_polygon(lon: float, lat: float, poly: Polygon) -> bool:
    """Even-odd ray casting; the closing edge from the last vertex to the first is implicit."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_box(lon: float, lat: float, box: BBox4) -> bool:
    return box[0] <= lon <= box[2] and box[1] <= lat <= box[3]


def in_region(lon: float, lat: float) -> bool:
    if any(_in_box(lon, lat, b) for b in EUROPE_EXCLUDE):
        return False
    return point_in_polygon(lon, lat, EUROPE_POLYGON) or any(_in_box(lon, lat, b) for b in EUROPE_BOXES)


def region_mask(lons: Sequence[float], lats: Sequence[float]) -> list[bool]:
    return [in_region(lo, la) for lo, la in zip(lons, lats, strict=True)]
