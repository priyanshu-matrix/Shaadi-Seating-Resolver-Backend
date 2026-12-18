"""
Convert projected BEV chairs, tables, and couches into canonical metric floorplan geometry
and ordered per-table chair coordinates for Pipeline A/B/C.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np
from shapely.geometry import MultiPoint, Point, Polygon, box

from app.engines.perception.depth_bev import BEVObject
from app.views.floorplan_views import (
    GeminiPOIPointSchema,
    GeminiPOITaggingSchema,
    GeminiPolygonClassSchema,
)


@dataclass
class TableLayoutRecord:
    """Metadata for a real or virtual seating unit."""

    poly_id: str
    table_code: str
    is_virtual: bool
    capacity: int
    capacity_estimated: bool
    center_xy: tuple[float, float]
    chair_points_xy: list[tuple[float, float]]


@dataclass
class BuiltLayout:
    """Complete metric floorplan layout derived from BEV detections."""

    hall_boundary: dict[str, Any]
    detected_polygons: list[dict[str, Any]]
    mock_gemini_response: GeminiPOITaggingSchema
    table_records: list[TableLayoutRecord]
    chair_positions_by_table: dict[str, list[list[float]]]
    assumed_pois: list[str]


def _poly_to_coords_list(poly: Polygon) -> list[list[float]]:
    return [[round(float(x), 3), round(float(y), 3)] for x, y in list(poly.exterior.coords)[:-1]]


def _single_linkage_clusters(points: list[tuple[float, float]], eps: float = 1.2) -> list[list[int]]:
    n = len(points)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        xi, yi = points[i]
        for j in range(i + 1, n):
            if math.hypot(xi - points[j][0], yi - points[j][1]) <= eps:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _split_along_principal_axis(
    pts: list[tuple[float, float]], max_group_size: int = 10
) -> list[list[tuple[float, float]]]:
    arr = np.array(pts, dtype=np.float64)
    centered = arr - arr.mean(axis=0)
    if len(pts) >= 2:
        cov = np.cov(centered.T)
        eigvals, eigvecs = np.linalg.eigh(cov)
        principal = eigvecs[:, int(np.argmax(eigvals))]
        proj = centered @ principal
    else:
        proj = np.zeros(len(pts))

    order = np.argsort(proj)
    ordered = [pts[int(i)] for i in order]
    if len(ordered) <= max_group_size:
        return [ordered]

    n_chunks = math.ceil(len(ordered) / max_group_size)
    chunk_size = math.ceil(len(ordered) / n_chunks)
    return [ordered[i : i + chunk_size] for i in range(0, len(ordered), chunk_size)]


def _order_chairs_for_table(
    chair_pts: list[tuple[float, float]],
    center: tuple[float, float],
    is_virtual: bool,
) -> list[tuple[float, float]]:
    if len(chair_pts) <= 1:
        return list(chair_pts)
    if is_virtual:
        return _split_along_principal_axis(chair_pts, max_group_size=len(chair_pts) + 1)[0]
    cx, cy = center
    return sorted(chair_pts, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))


def build_layout(
    bev_objects: list[BEVObject],
    gemini_stage_boxes: list[tuple[float, float, float]] | None = None,
    gemini_extra_pois: list[tuple[str, float, float, float, str]] | None = None,
    hall_override: dict[str, Any] | None = None,
) -> BuiltLayout:
    """Group BEV objects into tables, virtual chair rows, stage, hall boundary, and POIs."""
    tables = [o for o in bev_objects if o.det.cls_name == "dining table"]
    chairs = [o for o in bev_objects if o.det.cls_name == "chair"]
    couches = [o for o in bev_objects if o.det.cls_name == "couch"]

    table_entries: list[dict[str, Any]] = []
    for t in tables:
        w_m = max(0.8, min(4.0, t.w_m))
        h_m = max(0.8, min(4.0, t.h_m if t.h_m is not None else t.w_m))
        aspect = max(w_m, h_m) / max(min(w_m, h_m), 1e-3)
        is_rect = aspect >= 1.4
        if is_rect:
            assign_dist = max(w_m, h_m) / 2.0 + 0.9
            poly = box(t.x_m - w_m / 2.0, t.z_m - h_m / 2.0, t.x_m + w_m / 2.0, t.z_m + h_m / 2.0)
        else:
            rad = max(0.6, min(1.2, w_m / 2.0))
            assign_dist = rad + 1.2
            poly = Point(t.x_m, t.z_m).buffer(rad, resolution=6)
        table_entries.append(
            {
                "center": (t.x_m, t.z_m),
                "poly": poly,
                "assign_dist": assign_dist,
                "is_rect": is_rect,
                "chairs": [],
                "is_virtual": False,
            }
        )

    leftover_chairs: list[tuple[float, float]] = []
    for c in chairs:
        cx, cz = c.x_m, c.z_m
        best_idx = None
        best_dist = float("inf")
        for idx, te in enumerate(table_entries):
            tx, tz = te["center"]
            d = math.hypot(cx - tx, cz - tz)
            if d <= te["assign_dist"] and d < best_dist:
                best_dist = d
                best_idx = idx
        if best_idx is not None:
            table_entries[best_idx]["chairs"].append((cx, cz))
        else:
            leftover_chairs.append((cx, cz))

    if leftover_chairs:
        clusters = _single_linkage_clusters(leftover_chairs, eps=1.2)
        for grp in clusters:
            grp_pts = [leftover_chairs[i] for i in grp]
            for sub_pts in _split_along_principal_axis(grp_pts, max_group_size=10):
                hull = MultiPoint(sub_pts).convex_hull.buffer(0.35, resolution=4)
                c_pt = hull.centroid
                table_entries.append(
                    {
                        "center": (float(c_pt.x), float(c_pt.y)),
                        "poly": hull,
                        "chairs": sub_pts,
                        "is_virtual": True,
                    }
                )

    table_entries.sort(key=lambda te: (round(te["center"][1], 1), te["center"][0]))

    detected_polygons: list[dict[str, Any]] = []
    poly_classes: list[GeminiPolygonClassSchema] = []
    table_records: list[TableLayoutRecord] = []
    chair_positions_by_table: dict[str, list[list[float]]] = {}

    poly_idx = 1
    for t_num, te in enumerate(table_entries, start=1):
        pid = f"POLY_{poly_idx:02d}"
        poly_idx += 1
        t_code = f"T{t_num:02d}"
        assigned_chairs: list[tuple[float, float]] = te["chairs"]
        is_virtual = bool(te["is_virtual"])
        poly = te["poly"]

        if is_virtual:
            cap = max(1, len(assigned_chairs))
            cap_est = False
            sem_type = "TABLE_RECT"
        else:
            sem_type = "TABLE_RECT" if te.get("is_rect") else "TABLE_ROUND"
            if len(assigned_chairs) >= 2:
                cap = len(assigned_chairs)
                cap_est = False
            else:
                cap = 8
                cap_est = True

        ordered_chairs = _order_chairs_for_table(assigned_chairs, te["center"], is_virtual)
        chair_positions_by_table[t_code] = [
            [round(float(px), 3), round(float(py), 3)] for px, py in ordered_chairs
        ]
        table_records.append(
            TableLayoutRecord(
                poly_id=pid,
                table_code=t_code,
                is_virtual=is_virtual,
                capacity=cap,
                capacity_estimated=cap_est,
                center_xy=(round(te["center"][0], 3), round(te["center"][1], 3)),
                chair_points_xy=ordered_chairs,
            )
        )
        detected_polygons.append(
            {"poly_id": pid, "coordinates_m": _poly_to_coords_list(poly), "capacity": cap}
        )
        poly_classes.append(
            GeminiPolygonClassSchema(
                poly_id=pid,
                semantic_type=sem_type,
                confidence=0.92,
                label=t_code,
            )
        )

    stage_poly: Polygon | None = None
    if couches:
        couch_pts = [(c.x_m, c.z_m) for c in couches]
        stage_poly = MultiPoint(couch_pts).convex_hull.buffer(1.5, resolution=4)
    elif gemini_stage_boxes:
        sx, sz, sw = gemini_stage_boxes[0]
        stage_poly = Point(sx, sz).buffer(max(1.2, sw / 2.0), cap_style=3)

    if stage_poly is not None:
        pid = f"POLY_{poly_idx:02d}"
        poly_idx += 1
        detected_polygons.append(
            {"poly_id": pid, "coordinates_m": _poly_to_coords_list(stage_poly), "capacity": 8}
        )
        poly_classes.append(
            GeminiPolygonClassSchema(
                poly_id=pid,
                semantic_type="STAGE_MANDAP",
                confidence=0.94,
                label="Stage / Mandap",
            )
        )

    if hall_override is not None:
        hall_boundary = hall_override
        hb_coords = hall_boundary["coordinates"][0]
        min_x = min(c[0] for c in hb_coords)
        max_x = max(c[0] for c in hb_coords)
        min_y = min(c[1] for c in hb_coords)
        max_y = max(c[1] for c in hb_coords)
    else:
        all_xs: list[float] = [o.x_m for o in bev_objects]
        all_zs: list[float] = [o.z_m for o in bev_objects]
        for dp in detected_polygons:
            for cx, cy in dp["coordinates_m"]:
                all_xs.append(cx)
                all_zs.append(cy)

        if not all_xs:
            all_xs = [-4.0, 4.0]
            all_zs = [2.0, 10.0]

        min_x = round(min(all_xs) - 1.5, 2)
        max_x = round(max(all_xs) + 1.5, 2)
        min_y = 0.0
        max_y = round(max(all_zs) + 1.5, 2)

        hall_boundary = {
            "type": "Polygon",
            "coordinates": [
                [
                    [min_x, min_y],
                    [max_x, min_y],
                    [max_x, max_y],
                    [min_x, max_y],
                    [min_x, min_y],
                ]
            ],
        }

    point_pois = [
        GeminiPOIPointSchema(
            poi_type="WHEELCHAIR_RAMP",
            y=995.0,
            x=420.0,
            confidence=0.80,
            label="West Ramp (ASSUMED)",
        ),
        GeminiPOIPointSchema(
            poi_type="EXIT_DOOR",
            y=995.0,
            x=550.0,
            confidence=0.80,
            label="Camera-Side Exit (ASSUMED)",
        ),
    ]
    assumed_pois = ["WHEELCHAIR_RAMP (ASSUMED)", "EXIT_DOOR (ASSUMED)"]

    if gemini_extra_pois:
        span_x = max(max_x - min_x, 1e-3)
        span_y = max(max_y - min_y, 1e-3)
        for ptype, px_m, pz_m, pconf, plabel in gemini_extra_pois:
            nx = max(0.0, min(1000.0, ((px_m - min_x) / span_x) * 1000.0))
            ny = max(0.0, min(1000.0, (1.0 - ((pz_m - min_y) / span_y)) * 1000.0))
            if ptype in {"EXIT_DOOR", "WHEELCHAIR_RAMP", "WASHROOM_ENTRY", "DJ_SPEAKER", "BAR_COUNTER", "ENTRY_ARCH"}:
                point_pois.append(
                    GeminiPOIPointSchema(
                        poi_type=ptype,  # type: ignore[arg-type]
                        y=round(ny, 1),
                        x=round(nx, 1),
                        confidence=pconf,
                        label=plabel,
                    )
                )

    return BuiltLayout(
        hall_boundary=hall_boundary,
        detected_polygons=detected_polygons,
        mock_gemini_response=GeminiPOITaggingSchema(polygons=poly_classes, point_pois=point_pois),
        table_records=table_records,
        chair_positions_by_table=chair_positions_by_table,
        assumed_pois=assumed_pois,
    )
