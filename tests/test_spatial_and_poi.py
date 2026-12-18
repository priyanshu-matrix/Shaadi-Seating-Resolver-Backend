"""Unit tests for Pipeline A geometry/POI snapping and Pipeline B spatial graph engine."""

from shapely.geometry import Point, Polygon, box

from app.engines.geometry_ops import (
    simplify_and_orthogonalize_polygon,
    snap_poi_to_hall_geometry,
)
from app.engines.poi_tagger import (
    GeminiPOITagger,
    annotate_bev_with_grid,
    render_synthetic_bev_image,
)
from app.engines.spatial_engine import (
    SpatialTableInput,
    SpatialZoneInput,
    compute_spatial_metrics,
)
from app.views.floorplan_views import GeminiPOIPointSchema, GeminiPOITaggingSchema


def test_polygon_simplification_and_orthogonal_snapping() -> None:
    # Slightly skewed ~20m x 16m hall within 5 degrees of horizontal/vertical
    skewed_hall = Polygon([
        (0.0, 0.0),
        (10.0, 0.16),   # redundant nearly-collinear vertex (< 0.05m from chord)
        (20.0, 0.35),   # ~1 deg tilt
        (19.8, 16.0),   # ~0.7 deg tilt
        (0.1, 15.95),
        (0.0, 0.0),
    ])
    clean = simplify_and_orthogonalize_polygon(skewed_hall, tolerance_m=0.05, angle_snap_deg=5.0)
    assert clean.is_valid
    coords = list(clean.exterior.coords)[:-1]
    assert len(coords) == 4
    # Horizontal top/bottom edges should have exact matching Y values; vertical edges exact matching X
    xs = sorted({round(c[0], 3) for c in coords})
    ys = sorted({round(c[1], 3) for c in coords})
    assert len(xs) == 2
    assert len(ys) == 2


def test_poi_boundary_snapping_and_oob_filtering() -> None:
    hall = box(0.0, 0.0, 20.0, 16.0)
    # Near right wall (x=960/1000 -> 19.2m, y=500 -> 8m)
    snapped_exit = snap_poi_to_hall_geometry((500.0, 960.0), hall, "EXIT_DOOR")
    assert hall.exterior.distance(snapped_exit) < 1e-6
    assert abs(snapped_exit.x - 20.0) < 1e-4

    snapped_ramp = snap_poi_to_hall_geometry((970.0, 250.0), hall, "WHEELCHAIR_RAMP")
    assert hall.exterior.distance(snapped_ramp) < 1e-6
    assert abs(snapped_ramp.y - 0.0) < 1e-4

    # Test out-of-bounds hallucinated coordinate filtering + graceful fallback without API key
    tagger = GeminiPOITagger(api_key=None)
    raw = GeminiPOITaggingSchema(
        polygons=[],
        point_pois=[
            GeminiPOIPointSchema(poi_type="EXIT_DOOR", y=500.0, x=980.0, confidence=0.92),
            GeminiPOIPointSchema(poi_type="DJ_SPEAKER", y=1250.0, x=200.0, confidence=0.80),
        ],
    )
    sanitized, degraded, source = tagger.tag_bev(b"unused", mock_response=raw)
    assert degraded is False
    assert source == "MOCK_OVERRIDE"
    assert len(sanitized.point_pois) == 1
    assert sanitized.point_pois[0].poi_type == "EXIT_DOOR"

    # Graceful fallback when API key missing and no mock provided
    bev = render_synthetic_bev_image(hall, {"POLY_01": [[4.0, 4.0], [6.0, 4.0], [6.0, 6.0], [4.0, 6.0]]})
    annotated = annotate_bev_with_grid(bev, hall, {"POLY_01": [[4.0, 4.0], [6.0, 4.0], [6.0, 6.0], [4.0, 6.0]]})
    assert len(annotated) > 500
    fallback_res, degraded_flag, fb_source = tagger.tag_bev(annotated)
    assert degraded_flag is True
    assert fb_source == "FALLBACK_RAW"
    assert fallback_res.polygons == []


def test_spatial_engine_wheelchair_erosion_los_and_bottleneck() -> None:
    # 20m x 16m hall
    hall = box(0.0, 0.0, 20.0, 16.0)

    zones = [
        SpatialZoneInput("z_stage", "STAGE_MANDAP", box(7.0, 13.0, 13.0, 15.5)),
        SpatialZoneInput("z_buffet", "BUFFET_COUNTER", box(17.5, 4.0, 19.5, 11.0)),
        SpatialZoneInput("z_pillar", "PILLAR_OBSTACLE", box(9.5, 9.0, 10.5, 10.0)),
        # Narrow partition creating a 1.1m (< 1.2m wheelchair & < 1.8m crowd) corridor toward buffet
        SpatialZoneInput("z_wall_pinch", "PILLAR_OBSTACLE", box(14.5, 0.0, 15.5, 14.9)),
        SpatialZoneInput("z_ramp", "WHEELCHAIR_RAMP", Point(0.0, 8.0)),
        SpatialZoneInput("z_exit", "EXIT_DOOR", Point(0.0, 2.0)),
        SpatialZoneInput("z_wash", "WASHROOM_ENTRY", Point(2.0, 0.0)),
        SpatialZoneInput("z_dj", "DJ_SPEAKER", Point(13.5, 15.0)),
    ]

    tables = [
        # Wide open accessible table near ramp & clear view of stage
        SpatialTableInput("t_wc_open", "T01", 8, box(3.0, 7.0, 4.8, 8.8)),
        # Table directly behind pillar relative to stage (center x=10, y=5 -> stage x=10, y=14.25)
        SpatialTableInput("t_blocked", "T02", 8, box(9.1, 4.5, 10.9, 6.3)),
        # Table pinched in narrow alcove (< 1.2m aisle) on far right behind pinch wall
        SpatialTableInput("t_pinched", "T03", 8, box(15.6, 1.0, 17.4, 2.8)),
    ]

    res = compute_spatial_metrics(hall, zones, tables, grid_res=0.25, wheelchair_erosion_m=0.60)

    assert res.table_metrics["t_wc_open"].wheelchair_accessible is True
    assert res.table_metrics["t_wc_open"].pillar_blocked_stage is False

    assert res.table_metrics["t_blocked"].pillar_blocked_stage is True

    # Narrow 1.3m pinch wall separates t_pinched from the ramp's 0.60m-eroded polygon
    assert res.table_metrics["t_pinched"].wheelchair_accessible is False

    # Shortest path distances populated
    assert res.table_metrics["t_wc_open"].dist_buffet_m > 10.0
    assert res.table_metrics["t_wc_open"].dist_exit_m < 10.0

    # All traffic to buffet funnels through the 1.3m gap (y=14.7..16.0) -> BOTTLENECK_WARNING
    assert len(res.bottleneck_warnings) >= 1
    assert any(w.corridor_width_m < 1.8 for w in res.bottleneck_warnings)
