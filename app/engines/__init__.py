"""Deterministic geometry, Gemini Vision POI, spatial graph, and CP-SAT seating engines."""

from app.engines.geometry_ops import (
    polygon_to_geojson,
    simplify_and_orthogonalize_polygon,
    snap_poi_to_hall_geometry,
)
from app.engines.poi_tagger import GeminiPOITagger, annotate_bev_with_grid, render_synthetic_bev_image
from app.engines.seating_solver import (
    InfeasibilityDiagnosticError,
    SolveResult,
    SolverGuest,
    SolverTable,
    solve_seating_cpsat,
)
from app.engines.spatial_engine import (
    SpatialAnalysisResult,
    SpatialTableInput,
    SpatialZoneInput,
    compute_spatial_metrics,
)

__all__ = [
    "simplify_and_orthogonalize_polygon",
    "snap_poi_to_hall_geometry",
    "polygon_to_geojson",
    "annotate_bev_with_grid",
    "render_synthetic_bev_image",
    "GeminiPOITagger",
    "SpatialZoneInput",
    "SpatialTableInput",
    "SpatialAnalysisResult",
    "compute_spatial_metrics",
    "SolverTable",
    "SolverGuest",
    "SolveResult",
    "InfeasibilityDiagnosticError",
    "solve_seating_cpsat",
]
