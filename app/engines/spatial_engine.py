"""Pipeline B: Spatial Graph, Wheelchair Clearance Erosion, LOS Raycast & Crowd Bottleneck Engine."""

from dataclasses import dataclass, field
import math
from typing import Any

import networkx as nx
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import nearest_points, unary_union
from shapely.prepared import prep

from app.engines.geometry_ops import polygon_to_geojson


OBSTACLE_ZONE_TYPES = {"PILLAR_OBSTACLE", "STAGE_MANDAP", "BUFFET_COUNTER", "BAR_COUNTER"}


@dataclass(frozen=True)
class SpatialZoneInput:
    """Zone/POI input for Pipeline B."""

    zone_id: str
    zone_type: str
    geom: Polygon | Point
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SpatialTableInput:
    """Table polygon input for Pipeline B."""

    table_id: str
    table_code: str
    capacity: int
    geom: Polygon


@dataclass
class TableSpatialMetrics:
    """Computed deterministic metrics for a single table."""

    table_id: str
    wheelchair_accessible: bool
    pillar_blocked_stage: bool
    dist_stage_m: float
    dist_buffet_m: float
    dist_exit_m: float
    dist_washroom_m: float
    dist_speaker_m: float
    crowd_congestion_score: float


@dataclass
class BottleneckWarning:
    """High-flow narrow corridor (< 1.8m) flagged during 60% buffet flow simulation."""

    warning_id: str
    severity: str
    corridor_width_m: float
    flow_share_pct: float
    location: dict[str, Any]
    message: str


@dataclass
class SpatialAnalysisResult:
    """Complete output of Pipeline B spatial engine."""

    table_metrics: dict[str, TableSpatialMetrics]
    bottleneck_warnings: list[BottleneckWarning]
    navigable_area_m2: float
    eroded_wheelchair_area_m2: float


def _extract_polygons(geom: Any) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if not g.is_empty]
    if hasattr(geom, "geoms"):
        polys: list[Polygon] = []
        for g in geom.geoms:
            polys.extend(_extract_polygons(g))
        return polys
    return []


def _has_wheelchair_clearance_zone(table_poly: Polygon, free_space: Any) -> bool:
    """
    Verify a 1.5m x 1.5m wheelchair turning/transfer square exists adjacent to table_poly
    strictly inside navigable free space F (no overlap with tables, walls, or pillars).
    """
    if free_space.is_empty:
        return False
    cx, cy = table_poly.centroid.x, table_poly.centroid.y
    minx, miny, maxx, maxy = table_poly.bounds
    rx = (maxx - minx) / 2.0
    ry = (maxy - miny) / 2.0
    base_r = max(rx, ry)

    for k in range(16):
        angle = (2.0 * math.pi * k) / 16.0
        # Offset center so the 1.5m x 1.5m square sits right outside table perimeter
        dx = math.cos(angle)
        dy = math.sin(angle)
        # Distance from centroid to box center along direction + half diagonal safety
        dist = base_r + 0.78
        bx = cx + dx * dist
        by = cy + dy * dist
        candidate = box(bx - 0.75, by - 0.75, bx + 0.75, by + 0.75)
        if candidate.difference(free_space).area <= 1e-3:
            return True
    return False


def _build_navigation_graph(
    free_space: Any,
    bounds: tuple[float, float, float, float],
    grid_res: float,
) -> tuple[nx.Graph, dict[tuple[int, int], tuple[float, float]]]:
    """Discretize navigable free space F into an 8-connected metric navigation graph."""
    minx, miny, maxx, maxy = bounds
    nx_steps = max(2, int(math.floor((maxx - minx) / grid_res)) + 1)
    ny_steps = max(2, int(math.floor((maxy - miny) / grid_res)) + 1)

    prepared_f = prep(free_space)
    graph = nx.Graph()
    coords_map: dict[tuple[int, int], tuple[float, float]] = {}

    for ix in range(nx_steps):
        x = minx + ix * grid_res
        for iy in range(ny_steps):
            y = miny + iy * grid_res
            if prepared_f.contains(Point(x, y)):
                node = (ix, iy)
                coords_map[node] = (x, y)
                graph.add_node(node, pos=(x, y))

    diag_cost = grid_res * math.sqrt(2.0)
    neighbor_offsets = [
        (1, 0, grid_res),
        (0, 1, grid_res),
        (1, 1, diag_cost),
        (1, -1, diag_cost),
    ]
    for (ix, iy), (x1, y1) in coords_map.items():
        for dx, dy, cost in neighbor_offsets:
            nb = (ix + dx, iy + dy)
            if nb in coords_map:
                x2, y2 = coords_map[nb]
                if dx != 0 and dy != 0:
                    # Prevent diagonal corner-cutting through solid obstacles
                    if not prepared_f.contains(Point((x1 + x2) / 2.0, (y1 + y2) / 2.0)):
                        continue
                graph.add_edge((ix, iy), nb, weight=cost)

    return graph, coords_map


def _nearest_graph_node(
    target_geom: Polygon | Point,
    coords_map: dict[tuple[int, int], tuple[float, float]],
    max_dist_m: float = 2.0,
) -> tuple[int, int] | None:
    """Find the deterministically nearest navigation graph node to a geometry."""
    if not coords_map:
        return None
    ref_pt = target_geom.centroid if isinstance(target_geom, Polygon) else target_geom
    best_node = None
    best_d2 = max_dist_m * max_dist_m
    for node in sorted(coords_map.keys()):
        nx_val, ny_val = coords_map[node]
        if isinstance(target_geom, Polygon):
            # Distance from boundary of polygon is best for perimeter access
            d = target_geom.exterior.distance(Point(nx_val, ny_val))
            d2 = d * d
        else:
            d2 = (nx_val - ref_pt.x) ** 2 + (ny_val - ref_pt.y) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_node = node
    return best_node


def _poi_source_nodes(
    zones: list[SpatialZoneInput],
    zone_type: str,
    coords_map: dict[tuple[int, int], tuple[float, float]],
) -> list[tuple[int, int]]:
    nodes: list[tuple[int, int]] = []
    for z in zones:
        if z.zone_type == zone_type:
            nd = _nearest_graph_node(z.geom, coords_map, max_dist_m=3.0)
            if nd is not None:
                nodes.append(nd)
    return sorted(set(nodes))


def _euclidean_fallback(
    table_poly: Polygon,
    zones: list[SpatialZoneInput],
    zone_type: str,
    default_val: float = 25.0,
) -> float:
    matching = [z for z in zones if z.zone_type == zone_type]
    if not matching:
        return default_val
    return round(min(table_poly.centroid.distance(z.geom) for z in matching), 3)


def compute_spatial_metrics(
    hall_boundary: Polygon,
    zones: list[SpatialZoneInput],
    tables: list[SpatialTableInput],
    grid_res: float = 0.25,
    wheelchair_erosion_m: float = 0.60,
) -> SpatialAnalysisResult:
    """
    Execute Pipeline B deterministic spatial calculations:
      1. Navigable Free Space F = P_hall \\ (Obstacles U Tables U Stage U Buffet)
      2. Wheelchair erosion test: F_wc = buffer(F, -0.60) + continuous path from ramp + 1.5x1.5m clearance
      3. Line-of-sight raycast from table centroid to STAGE_MANDAP centroid across PILLAR_OBSTACLE
      4. 0.25m Navigation Grid + Multi-Source Dijkstra shortest path distances
      5. 60% Buffet peak crowd simulation & narrow corridor (< 1.8m) bottleneck detection
    """
    blocking_geoms: list[Any] = [t.geom for t in tables]
    for z in zones:
        if z.zone_type in OBSTACLE_ZONE_TYPES and isinstance(z.geom, Polygon):
            blocking_geoms.append(z.geom)

    if blocking_geoms:
        occupied = unary_union(blocking_geoms)
        free_space = hall_boundary.difference(occupied)
    else:
        free_space = hall_boundary

    # 1. Wheelchair erosion F_wc = buffer(F, -0.60)
    f_wc = free_space.buffer(-wheelchair_erosion_m)
    wc_components = _extract_polygons(f_wc)

    ramps = [z for z in zones if z.zone_type == "WHEELCHAIR_RAMP"]
    accessible_exits = [
        z for z in zones if z.zone_type == "EXIT_DOOR" and z.metadata.get("wheelchair_accessible", False)
    ]
    if not ramps and not accessible_exits:
        accessible_exits = [z for z in zones if z.zone_type == "EXIT_DOOR"]
    wc_entry_zones = ramps + accessible_exits

    reachable_wc_components: list[Polygon] = []
    for comp in wc_components:
        for entry in wc_entry_zones:
            # Eroded space sits >= 0.60m away from hall wall; allow 0.90m reach from entry point
            if entry.geom.buffer(wheelchair_erosion_m + 0.30).intersects(comp):
                reachable_wc_components.append(comp)
                break

    # 2. Adaptive grid resolution for huge halls to stay fast
    effective_res = grid_res
    if hall_boundary.area > 2500.0 and grid_res < 0.50:
        effective_res = 0.50

    graph, coords_map = _build_navigation_graph(free_space, hall_boundary.bounds, effective_res)

    table_nodes: dict[str, tuple[int, int] | None] = {
        t.table_id: _nearest_graph_node(t.geom, coords_map, max_dist_m=2.5) for t in tables
    }

    poi_types = ["STAGE_MANDAP", "BUFFET_COUNTER", "EXIT_DOOR", "WASHROOM_ENTRY", "DJ_SPEAKER"]
    dist_maps: dict[str, dict[tuple[int, int], float]] = {}
    for ptype in poi_types:
        sources = _poi_source_nodes(zones, ptype, coords_map)
        if sources and graph.number_of_nodes() > 0:
            dist_maps[ptype] = nx.multi_source_dijkstra_path_length(graph, sources, weight="weight")
        else:
            dist_maps[ptype] = {}

    # 3. Crowd-flow simulation: 60% of each table moving to nearest BUFFET_COUNTER
    node_flow: dict[tuple[int, int], float] = {}
    table_paths: dict[str, list[tuple[int, int]]] = {}
    buffet_sources = _poi_source_nodes(zones, "BUFFET_COUNTER", coords_map)
    total_simulated_guests = 0.0

    if buffet_sources and graph.number_of_nodes() > 0:
        # Add virtual super-sink to compute shortest path from any table to nearest buffet
        super_graph = graph.copy()
        super_sink = (-1, -1)
        super_graph.add_node(super_sink)
        for bs in buffet_sources:
            super_graph.add_edge(bs, super_sink, weight=0.0)

        try:
            _, all_paths = nx.single_source_dijkstra(super_graph, super_sink, weight="weight")
        except Exception:
            all_paths = {}

        for t in sorted(tables, key=lambda x: x.table_code):
            t_node = table_nodes.get(t.table_id)
            if t_node is None or t_node not in all_paths:
                continue
            path_nodes = [nd for nd in reversed(all_paths[t_node]) if nd != super_sink]
            table_paths[t.table_id] = path_nodes
            flow_weight = 0.60 * float(t.capacity)
            total_simulated_guests += flow_weight
            for nd in path_nodes:
                node_flow[nd] = node_flow.get(nd, 0.0) + flow_weight

    # Measure local corridor width at high-flow nodes and identify < 1.8m bottlenecks
    boundary_geom = free_space.boundary
    node_congestion: dict[tuple[int, int], float] = {}
    bottleneck_candidates: list[tuple[tuple[int, int], float, float]] = []

    max_flow = max(node_flow.values()) if node_flow else 1.0
    for nd, flow in sorted(node_flow.items()):
        pt = Point(*coords_map[nd])
        half_width = float(boundary_geom.distance(pt))
        corridor_width = round(2.0 * half_width, 3)
        norm_flow = flow / max(max_flow, 1.0)
        width_penalty = max(0.0, (1.8 - corridor_width) / 1.8)
        node_congestion[nd] = round(min(1.0, norm_flow * (0.4 + 0.6 * width_penalty)), 4)

        if corridor_width < 1.8 and flow >= max(3.0, 0.15 * max(total_simulated_guests, 1.0)):
            bottleneck_candidates.append((nd, corridor_width, flow))

    # Cluster nearby bottleneck candidates (within 1.5m) into concise warnings
    bottleneck_warnings: list[BottleneckWarning] = []
    clustered_pts: list[Point] = []
    for idx, (nd, width_m, flow) in enumerate(
        sorted(bottleneck_candidates, key=lambda item: (-item[2], item[1], item[0]))
    ):
        pt = Point(*coords_map[nd])
        if any(pt.distance(prev) < 1.5 for prev in clustered_pts):
            continue
        clustered_pts.append(pt)
        share_pct = round((flow / max(total_simulated_guests, 1.0)) * 100.0, 1)
        severity = "HIGH" if width_m < 1.3 or share_pct >= 35.0 else "MEDIUM"
        bottleneck_warnings.append(
            BottleneckWarning(
                warning_id=f"BN_{len(bottleneck_warnings) + 1:02d}",
                severity=severity,
                corridor_width_m=width_m,
                flow_share_pct=share_pct,
                location=polygon_to_geojson(pt),
                message=(
                    f"Narrow corridor ({width_m:.2f}m < 1.80m) carrying {share_pct:.1f}% "
                    f"of peak buffet traffic."
                ),
            )
        )

    # 4. Line-of-sight & per-table final metrics
    stages = [z for z in zones if z.zone_type == "STAGE_MANDAP"]
    pillars = [z for z in zones if z.zone_type == "PILLAR_OBSTACLE" and isinstance(z.geom, Polygon)]

    table_metrics: dict[str, TableSpatialMetrics] = {}
    for t in tables:
        t_node = table_nodes.get(t.table_id)

        # Wheelchair reachability + 1.5m x 1.5m adjacent clearance
        path_reaches_table = any(
            t.geom.buffer(wheelchair_erosion_m + 0.25).intersects(comp)
            for comp in reachable_wc_components
        )
        has_turning_space = _has_wheelchair_clearance_zone(t.geom, free_space)
        wc_ok = bool(path_reaches_table and has_turning_space)

        # Stage Line-of-Sight raycast
        los_blocked = False
        if stages and pillars:
            nearest_stage = min(stages, key=lambda s: t.geom.centroid.distance(s.geom.centroid))
            ray = LineString([t.geom.centroid, nearest_stage.geom.centroid])
            los_blocked = any(ray.intersects(p.geom) for p in pillars)

        def resolve_dist(ptype: str, default_val: float) -> float:
            if t_node is not None and t_node in dist_maps[ptype]:
                return round(float(dist_maps[ptype][t_node]), 3)
            return _euclidean_fallback(t.geom, zones, ptype, default_val=default_val)

        path_scores = [node_congestion.get(nd, 0.0) for nd in table_paths.get(t.table_id, [])]
        congestion_score = round(max(path_scores), 4) if path_scores else 0.0

        table_metrics[t.table_id] = TableSpatialMetrics(
            table_id=t.table_id,
            wheelchair_accessible=wc_ok,
            pillar_blocked_stage=los_blocked,
            dist_stage_m=resolve_dist("STAGE_MANDAP", 15.0),
            dist_buffet_m=resolve_dist("BUFFET_COUNTER", 15.0),
            dist_exit_m=resolve_dist("EXIT_DOOR", 15.0),
            dist_washroom_m=resolve_dist("WASHROOM_ENTRY", 15.0),
            dist_speaker_m=resolve_dist("DJ_SPEAKER", 20.0),
            crowd_congestion_score=congestion_score,
        )

    return SpatialAnalysisResult(
        table_metrics=table_metrics,
        bottleneck_warnings=bottleneck_warnings,
        navigable_area_m2=round(float(free_space.area), 3),
        eroded_wheelchair_area_m2=round(float(f_wc.area), 3),
    )
