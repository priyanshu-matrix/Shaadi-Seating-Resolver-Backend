"""Pydantic v2 Views for Pipeline A (Gemini POI Schema), GeoJSON Floorplan, and HITL Approval."""

from typing import Any, Literal
from pydantic import BaseModel, Field


PolygonSemanticType = Literal[
    "TABLE_ROUND",
    "TABLE_RECT",
    "STAGE_MANDAP",
    "BUFFET_COUNTER",
    "PILLAR_OBSTACLE",
    "BAR_COUNTER",
    "UNKNOWN",
]

POIPointType = Literal[
    "EXIT_DOOR",
    "WHEELCHAIR_RAMP",
    "WASHROOM_ENTRY",
    "DJ_SPEAKER",
    "BAR_COUNTER",
    "ENTRY_ARCH",
]

ZoneType = Literal[
    "STAGE_MANDAP",
    "BUFFET_COUNTER",
    "EXIT_DOOR",
    "WHEELCHAIR_RAMP",
    "WASHROOM_ENTRY",
    "PILLAR_OBSTACLE",
    "DJ_SPEAKER",
    "BAR_COUNTER",
    "ENTRY_ARCH",
]


class GeminiPolygonClassSchema(BaseModel):
    """Single numbered polygon classification returned by Gemini Vision."""

    poly_id: str = Field(..., description="Identifier printed on BEV image, e.g. POLY_01")
    semantic_type: PolygonSemanticType
    confidence: float = Field(..., ge=0.0, le=1.0)
    label: str | None = None


class GeminiPOIPointSchema(BaseModel):
    """Normalized [y, x] (0..1000) point POI returned by Gemini Vision."""

    poi_type: POIPointType
    y: float = Field(..., description="Normalized Y coordinate 0..1000")
    x: float = Field(..., description="Normalized X coordinate 0..1000")
    confidence: float = Field(..., ge=0.0, le=1.0)
    label: str | None = None


class GeminiPOITaggingSchema(BaseModel):
    """Strict response_schema for single-shot Gemini Vision POI tagging (Architecture.md §3.2)."""

    polygons: list[GeminiPolygonClassSchema] = Field(default_factory=list)
    point_pois: list[GeminiPOIPointSchema] = Field(default_factory=list)


class RawDetectedPolygon(BaseModel):
    """Unlabeled geometric footprint extracted by Stage 3 CV masking."""

    poly_id: str
    coordinates_m: list[list[float]] = Field(..., min_length=3, description="Metric polygon outer ring [[x, y], ...]")
    capacity: int = Field(default=8, gt=0)


class BEVTaggingRequest(BaseModel):
    """Request to run Stage 4-5 Gemini POI Tagging & Polygon Vectorization on a 2D BEV image."""

    hall_boundary: dict[str, Any] = Field(..., description="GeoJSON Polygon of outer walkable perimeter")
    detected_polygons: list[RawDetectedPolygon] = Field(default_factory=list)
    bev_image_base64: str | None = Field(
        default=None, description="Optional base64 JPEG/PNG BEV image; synthetic BEV rendered if omitted"
    )
    mock_gemini_response: GeminiPOITaggingSchema | None = Field(
        default=None, description="Optional deterministic override for offline/unit-test runs"
    )
    require_live_gemini: bool = Field(
        default=False,
        description="If true, fail with 400/502 instead of raw-polygon fallback when Gemini key is missing or call fails",
    )


class HITLZoneInput(BaseModel):
    """Zone/POI input submitted during Human-in-the-Loop verification."""

    zone_id: str | None = None
    zone_type: ZoneType
    label: str | None = None
    geom: dict[str, Any]
    ai_confidence: float | None = Field(default=1.0, ge=0.0, le=1.0)
    needs_review: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class HITLTableInput(BaseModel):
    """Table polygon & seat capacity confirmed during HITL."""

    table_id: str | None = None
    table_code: str = Field(..., min_length=1, max_length=32)
    capacity: int = Field(..., gt=0)
    geom: dict[str, Any]


class HITLApproveRequest(BaseModel):
    """Request payload for POST /v1/events/{id}/floorplan/approve."""

    hall_boundary: dict[str, Any] | None = None
    scale_meters_per_pixel: float | None = Field(default=None, gt=0)
    zones: list[HITLZoneInput] | None = None
    tables: list[HITLTableInput] | None = None
    step_functions_task_token: str | None = None


class BottleneckWarningView(BaseModel):
    """Crowd bottleneck warning identified by Pipeline B (corridor < 1.8m with high flow)."""

    warning_id: str
    severity: Literal["HIGH", "MEDIUM"]
    corridor_width_m: float
    flow_share_pct: float
    location: dict[str, Any]
    message: str


class FloorplanGeoJSONView(BaseModel):
    """Canonical GeoJSON FeatureCollection returned by GET /v1/events/{id}/floorplan."""

    type: Literal["FeatureCollection"] = "FeatureCollection"
    event_id: str
    floorplan_status: str
    features: list[dict[str, Any]]
    bottleneck_warnings: list[BottleneckWarningView] = Field(default_factory=list)
    tagging_source: str | None = None
    degraded_fallback_used: bool = False


class FloorplanApproveResponseView(BaseModel):
    """Response returned after HITL approval and Pipeline B spatial metric calculation."""

    event_id: str
    floorplan_status: str
    tables_evaluated: int
    wheelchair_accessible_tables: int
    pillar_blocked_tables: int
    bottleneck_warnings: list[BottleneckWarningView] = Field(default_factory=list)
    step_functions_resumed: bool = False


class MediaAnalysisResponseView(BaseModel):
    """Response returned by POST /v1/events/{id}/scan/analyze-media."""

    event_id: str
    floorplan_status: str
    media_kind: str
    view_mode: Literal["overhead", "perspective"]
    view_ratio: float | None = None
    scale_m_per_px: float | None = None
    yolo_counts: dict[str, int] = Field(default_factory=dict)
    bytetrack_unique_counts: dict[str, int] | None = None
    tables_detected: int
    chairs_detected: int
    assumed_pois: list[str] = Field(default_factory=list)
    auto_approved: bool = False
    floorplan: FloorplanGeoJSONView
