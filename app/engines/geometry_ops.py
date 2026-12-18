"""Deterministic polygon simplification, orthogonal wall snapping, and POI boundary snapping."""

import json
import math
from typing import Any

from shapely import make_valid
from shapely.geometry import Point, Polygon, mapping
from shapely.ops import nearest_points


BOUNDARY_SNAP_ZONE_TYPES = {"EXIT_DOOR", "WHEELCHAIR_RAMP", "ENTRY_ARCH"}


def polygon_to_geojson(geom: Polygon | Point | Any) -> dict[str, Any]:
    """Convert Shapely geometry into a JSON-serializable GeoJSON dict."""
    return json.loads(json.dumps(mapping(geom)))


def simplify_and_orthogonalize_polygon(
    poly: Polygon,
    tolerance_m: float = 0.05,
    angle_snap_deg: float = 5.0,
) -> Polygon:
    """
    Pipeline A Stage 5:
      1. Simplify contour deterministically via Douglas-Peucker (epsilon=0.05m).
      2. Snap near-horizontal/near-vertical edges within angle_snap_deg (5 deg) to exact 90-deg axes.
      3. Enforce topological validity via shapely.make_valid.
    """
    if not poly.is_valid:
        repaired = make_valid(poly)
        if isinstance(repaired, Polygon):
            poly = repaired
        else:
            poly = max(repaired.geoms, key=lambda g: g.area)

    simplified = poly.simplify(tolerance_m, preserve_topology=True)
    if not isinstance(simplified, Polygon) or simplified.is_empty:
        return poly

    coords = list(simplified.exterior.coords)
    if len(coords) < 4:
        return simplified

    # Drop closing duplicate vertex while snapping edges
    pts = [[float(x), float(y)] for x, y in coords[:-1]]
    n = len(pts)
    tan_thresh = math.tan(math.radians(angle_snap_deg))

    for i in range(n):
        j = (i + 1) % n
        dx = pts[j][0] - pts[i][0]
        dy = pts[j][1] - pts[i][1]
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            continue
        if abs(dx) > abs(dy):
            # Near-horizontal edge
            if abs(dy) <= tan_thresh * abs(dx):
                mid_y = round((pts[i][1] + pts[j][1]) / 2.0, 4)
                pts[i][1] = mid_y
                pts[j][1] = mid_y
        else:
            # Near-vertical edge
            if abs(dx) <= tan_thresh * abs(dy):
                mid_x = round((pts[i][0] + pts[j][0]) / 2.0, 4)
                pts[i][0] = mid_x
                pts[j][0] = mid_x

    pts.append(pts[0])
    snapped = Polygon(pts)
    if not snapped.is_valid:
        repaired = make_valid(snapped)
        if isinstance(repaired, Polygon) and not repaired.is_empty:
            snapped = repaired
        elif hasattr(repaired, "geoms") and repaired.geoms:
            polys = [g for g in repaired.geoms if isinstance(g, Polygon)]
            snapped = max(polys, key=lambda g: g.area) if polys else simplified
        else:
            snapped = simplified

    if snapped.is_empty or snapped.area <= 1e-6:
        return simplified
    return snapped.simplify(1e-6, preserve_topology=True)


def normalized_yx_to_metric(
    y_norm: float,
    x_norm: float,
    hall_polygon: Polygon,
) -> Point:
    """Convert normalized [y, x] (0..1000, top-left origin) into local metric (X, Y) space."""
    minx, miny, maxx, maxy = hall_polygon.bounds
    x_m = minx + (x_norm / 1000.0) * (maxx - minx)
    y_m = miny + (1.0 - (y_norm / 1000.0)) * (maxy - miny)
    return Point(round(x_m, 4), round(y_m, 4))


def snap_poi_to_hall_geometry(
    norm_yx: tuple[float, float],
    hall_polygon: Polygon,
    zone_type: str,
) -> Point:
    """
    Convert Gemini's [y, x] coordinate into metric (X, Y) space and deterministically
    snap perimeter POIs (EXIT_DOOR, WHEELCHAIR_RAMP, ENTRY_ARCH) to HALL_BOUNDARY exterior.
    """
    y_norm, x_norm = norm_yx
    pt = normalized_yx_to_metric(y_norm, x_norm, hall_polygon)

    if zone_type in BOUNDARY_SNAP_ZONE_TYPES:
        snapped_pt, _ = nearest_points(hall_polygon.exterior, pt)
        return Point(round(snapped_pt.x, 4), round(snapped_pt.y, 4))

    if not hall_polygon.covers(pt):
        snapped_pt, _ = nearest_points(hall_polygon, pt)
        return Point(round(snapped_pt.x, 4), round(snapped_pt.y, 4))

    return pt
