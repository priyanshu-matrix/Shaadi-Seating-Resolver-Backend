"""Pydantic v2 Views for Event creation and S3 Presigned Scan Upload."""

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


EventType = Literal["RECEPTION", "SANGEET", "HALDI", "WEDDING"]
FloorplanStatus = Literal["PENDING_SCAN", "SCANNING", "AWAITING_HITL", "APPROVED"]
ScaleAnchorType = Literal["STANDARD_OBJECT", "ARUCO_MARKER", "MANUAL_LINE"]


class ScaleAnchorSpec(BaseModel):
    """Scale calibration reference (Architecture.md §3.1)."""

    anchor_type: ScaleAnchorType = "STANDARD_OBJECT"
    reference_meters: float = Field(..., gt=0, description="Physical length in meters (e.g., 1.83m table or 0.20m ArUco)")
    reference_pixels: float | None = Field(default=None, gt=0, description="Optional pixel span in BEV image")


class EventCreateRequest(BaseModel):
    """Request payload for POST /v1/events."""

    host_user_id: str | None = Field(default=None, min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=255)
    event_type: EventType
    event_date: datetime
    scale_meters_per_pixel: float | None = Field(default=None, gt=0)
    hall_boundary: dict[str, Any] | None = Field(
        default=None, description="Optional initial GeoJSON Polygon in metric coordinates (SRID=0)"
    )


class EventView(BaseModel):
    """Response representation of an Event."""

    model_config = ConfigDict(from_attributes=True)

    event_id: str
    host_user_id: str
    name: str
    event_type: str
    event_date: datetime
    scale_meters_per_pixel: float | None = None
    hall_boundary: dict[str, Any] | None = None
    floorplan_status: str
    created_at: datetime


class PresignedUploadRequest(BaseModel):
    """Request payload for POST /v1/events/{id}/scan/upload-url."""

    filename: str = Field(..., min_length=1, max_length=255)
    content_type: str = Field(default="video/mp4")
    media_kind: Literal["WALKTHROUGH_VIDEO", "PANORAMA_360"] = "WALKTHROUGH_VIDEO"
    scale_anchor: ScaleAnchorSpec | None = None


class PresignedUploadView(BaseModel):
    """Presigned S3 upload details and scan job tracking ID."""

    event_id: str
    scan_job_id: str
    upload_url: str
    s3_key: str
    expires_in_seconds: int = 900
    floorplan_status: str
