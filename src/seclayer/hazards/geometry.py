"""Pure-Python GeoJSON geometry helpers for hazards (T35a). No I/O, no shapely.

Distances use a local equirectangular projection around the query point (x = dlon * cos(lat0) * 111.195,
y = dlat * 111.195 km) and planar point-to-segment distance. Error is under about 2 % within 100 km, which is
good enough for ranking up to 500 km. Antimeridian and polar geometry are not handled (Europe only).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence
from typing import Any

from seclayer.facilities.store import KM_PER_DEG, haversine_km

BBox = tuple[float, float, float, float]
_Ring = list[tuple[float, float]]
_Polygon = list[_Ring]  # first ring outer, others holes


# --------------------------------------------------------------------------- GeoJSON access


def _polygons(g: dict) -> list[_Polygon]:
    """Polygons of a Polygon/MultiPolygon as lists of (lon, lat) rings; [] for anything else."""
    t = g.get("type")
    coords = g.get("coordinates") or []
    if t == "Polygon":
        raw: Sequence[Any] = [coords]
    elif t == "MultiPolygon":
        raw = coords
    else:
        return []
    return [[[(float(p[0]), float(p[1])) for p in ring] for ring in poly if ring] for poly in raw if poly]


def _point(g: dict) -> tuple[float, float]:
    c = g.get("coordinates")
    if not c or len(c) < 2:
        raise ValueError("Point geometry without coordinates")
    return float(c[0]), float(c[1])


def _all_points(g: dict) -> Iterator[tuple[float, float]]:
    if g.get("type") == "Point":
        yield _point(g)
        return
    for poly in _polygons(g):
        for ring in poly:
            yield from ring


def geom_bbox(g: dict) -> BBox:
    """(minLon, minLat, maxLon, maxLat); ValueError if the geometry has no coordinates."""
    pts = list(_all_points(g))
    if not pts:
        raise ValueError("geometry has no coordinates")
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_intersects(a: Sequence[float], b: Sequence[float]) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _signed_area(ring: _Ring) -> float:
    s = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def geom_centroid(g: dict) -> tuple[float, float]:
    """Point: itself. Polygons: area-weighted centroid of the largest outer ring (shoelace, lon/lat).
    Degenerate (zero area): bbox centre."""
    if g.get("type") == "Point":
        return _point(g)
    outers = [poly[0] for poly in _polygons(g) if poly and len(poly[0]) >= 3]
    if outers:
        ring = max(outers, key=lambda r: abs(_signed_area(r)))
        x0, y0 = ring[0]  # shift for numeric stability
        shifted = [(x - x0, y - y0) for x, y in ring]
        area = _signed_area(shifted)
        if abs(area) > 1e-12:
            cx = cy = 0.0
            n = len(shifted)
            for i in range(n):
                x1, y1 = shifted[i]
                x2, y2 = shifted[(i + 1) % n]
                cross = x1 * y2 - x2 * y1
                cx += (x1 + x2) * cross
                cy += (y1 + y2) * cross
            return (x0 + cx / (6 * area), y0 + cy / (6 * area))
    min_lon, min_lat, max_lon, max_lat = geom_bbox(g)
    return ((min_lon + max_lon) / 2, (min_lat + max_lat) / 2)


# --------------------------------------------------------------------------- containment and distance


def _in_ring(lon: float, lat: float, ring: _Ring) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_geometry(lon: float, lat: float, g: dict) -> bool:
    """Ray casting; holes excluded; a Point geometry contains nothing."""
    for poly in _polygons(g):
        if poly and _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:]):
            return True
    return False


def _seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    t = 0.0 if len2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def distance_km_to_geometry(lon: float, lat: float, g: dict) -> float:
    """0.0 inside a polygon; Point: haversine; otherwise the minimum point-to-segment distance over all ring
    edges (a point inside a hole measures to the hole edge)."""
    if g.get("type") == "Point":
        plon, plat = _point(g)
        return haversine_km(lon, lat, plon, plat)
    if point_in_geometry(lon, lat, g):
        return 0.0
    kx = math.cos(math.radians(lat)) * KM_PER_DEG
    best = math.inf
    for poly in _polygons(g):
        for ring in poly:
            n = len(ring)
            for i in range(n):
                x1, y1 = ring[i]
                x2, y2 = ring[(i + 1) % n]
                d = _seg_dist(0.0, 0.0, (x1 - lon) * kx, (y1 - lat) * KM_PER_DEG,
                              (x2 - lon) * kx, (y2 - lat) * KM_PER_DEG)
                best = min(best, d)
    if best is math.inf:
        raise ValueError("geometry has no coordinates")
    return best


# --------------------------------------------------------------------------- simplification


def _dedupe(ring: _Ring) -> _Ring:
    out: _Ring = []
    for p in ring:
        if not out or p != out[-1]:
            out.append(p)
    while len(out) > 1 and out[-1] == out[0]:
        out.pop()
    return out


def _dp(pts: _Ring, tol: float) -> _Ring:
    """Iterative Douglas-Peucker over a closed ring (pts[0] == pts[-1]); planar degrees."""
    n = len(pts)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi <= lo + 1:
            continue
        ax, ay = pts[lo]
        bx, by = pts[hi]
        far, idx = -1.0, -1
        for i in range(lo + 1, hi):
            d = _seg_dist(pts[i][0], pts[i][1], ax, ay, bx, by)
            if d > far:
                far, idx = d, i
        if far > tol:
            keep[idx] = True
            stack.append((lo, idx))
            stack.append((idx, hi))
    return [p for p, k in zip(pts, keep, strict=True) if k]


def _simplify_ring(open_ring: _Ring, max_vertices: int) -> _Ring | None:
    """Closed ring (first == last) with <= max_vertices points and >= 4 points, or None if degenerate."""
    if len(open_ring) < 3:
        return None
    closed = [*open_ring, open_ring[0]]
    if len(closed) <= max_vertices:
        return closed
    tol, prev = 0.0005, None
    while tol <= 90.0:
        res = _dp(closed, tol)
        if len(res) < 4:
            break
        if len(res) <= max_vertices:
            return res
        prev = res
        tol *= 2
    if prev is not None and len(prev) <= max_vertices:
        return prev
    step = math.ceil(len(open_ring) / (max_vertices - 1))
    sub = open_ring[::step]
    return [*sub, sub[0]] if len(sub) >= 3 else None


def simplify_geometry(g: dict, *, max_vertices: int = 400, precision: int = 5, max_parts: int = 25) -> dict:
    """Round to `precision`, drop duplicate vertices, Douglas-Peucker each ring to <= `max_vertices` points
    (tolerance 0.0005 deg, doubled until it fits; rings under the cap are only rounded and de-duplicated),
    drop holes with < 4 points, keep the `max_parts` largest MultiPolygon parts (by bbox area). An empty or
    degenerate result becomes the input's centroid as a Point. Pure and deterministic."""
    max_vertices = max(max_vertices, 4)
    if g.get("type") == "Point":
        x, y = _point(g)
        return {"type": "Point", "coordinates": [round(x, precision), round(y, precision)]}

    parts: list[tuple[float, list[list[list[float]]]]] = []
    for poly in _polygons(g):
        rings: list[_Ring] = []
        for i, raw in enumerate(poly):
            rounded = _dedupe([(round(x, precision), round(y, precision)) for x, y in raw])
            ring = _simplify_ring(rounded, max_vertices)
            if ring is None or len(ring) < 4 or (i == 0 and abs(_signed_area(ring[:-1])) == 0):
                if i == 0:
                    rings = []
                    break
                continue  # drop a degenerate hole
            rings.append(ring)
        if rings:
            xs = [p[0] for p in rings[0]]
            ys = [p[1] for p in rings[0]]
            parts.append(((max(xs) - min(xs)) * (max(ys) - min(ys)), [[[x, y] for x, y in r] for r in rings]))
    if not parts:
        cx, cy = geom_centroid(g)
        return {"type": "Point", "coordinates": [round(cx, precision), round(cy, precision)]}
    if g.get("type") == "Polygon":
        return {"type": "Polygon", "coordinates": parts[0][1]}
    parts.sort(key=lambda p: -p[0])  # stable: ties keep input order
    return {"type": "MultiPolygon", "coordinates": [p[1] for p in parts[:max_parts]]}


# --------------------------------------------------------------------------- WKT

_WKT_RE = re.compile(r"^\s*(?:SRID=\d+;)?\s*(POINT|POLYGON|MULTIPOLYGON)\s*(?:ZM|Z|M)?\s*(\(.*\))\s*$",
                     re.IGNORECASE | re.DOTALL)


def _wkt_group(text: str, pos: int) -> tuple[Any, int]:
    """Parse '( ... )' at `pos` into nested lists; leaves are (x, y) tuples. Returns (value, next pos)."""
    if text[pos] != "(":
        raise ValueError("expected (")
    pos += 1
    items: list[Any] = []
    while True:
        while text[pos] in " \t\r\n":
            pos += 1
        if text[pos] == "(":
            item, pos = _wkt_group(text, pos)
            items.append(item)
        else:
            end = pos
            while text[end] not in ",)":
                end += 1
            nums = text[pos:end].split()
            if len(nums) < 2:
                raise ValueError("bad coordinate")
            x, y = float(nums[0]), float(nums[1])
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError("non-finite coordinate")
            items.append((x, y))
            pos = end
        while text[pos] in " \t\r\n":
            pos += 1
        if text[pos] == ",":
            pos += 1
            continue
        if text[pos] == ")":
            return items, pos + 1
        raise ValueError("unexpected character")


def parse_wkt(text: str) -> dict | None:
    """POINT, POLYGON and MULTIPOLYGON to GeoJSON; anything else (or malformed text) gives None."""
    if not isinstance(text, str):
        return None
    m = _WKT_RE.match(text)
    if not m:
        return None
    kind = m.group(1).upper()
    body = m.group(2)
    try:
        value, end = _wkt_group(body + " ", 0)
        if body[end:].strip():
            return None
        if kind == "POINT":
            if len(value) != 1 or not isinstance(value[0], tuple):
                return None
            return {"type": "Point", "coordinates": list(value[0])}
        if kind == "POLYGON":
            polys = [value]
        else:
            polys = value
        out = []
        for poly in polys:
            rings = []
            for ring in poly:
                if not isinstance(ring, list) or len(ring) < 4 or not all(isinstance(p, tuple) for p in ring):
                    return None
                rings.append([list(p) for p in ring])
            if not rings:
                return None
            out.append(rings)
        if not out:
            return None
        if kind == "POLYGON":
            return {"type": "Polygon", "coordinates": out[0]}
        return {"type": "MultiPolygon", "coordinates": out}
    except (ValueError, IndexError, TypeError):
        return None
