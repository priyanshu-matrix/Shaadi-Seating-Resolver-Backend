"""REST endpoints for Event lifecycle, Presigned S3 Scans, BEV Tagging, and Floorplan HITL."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Header, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.controllers.event_controller import EventController
from app.controllers.floorplan_controller import FloorplanController
from app.database import get_db
from app.integrations.aws_gateways import ws_manager
from app.models.live_state import ShadiLiveStateRepository, get_live_state_repo
from app.security.dependencies import require_roles
from app.views.event_views import (
    EventCreateRequest,
    EventView,
    PresignedUploadRequest,
    PresignedUploadView,
)
from app.views.floorplan_views import (
    BEVTaggingRequest,
    FloorplanApproveResponseView,
    FloorplanGeoJSONView,
    HITLApproveRequest,
    MediaAnalysisResponseView,
)


router = APIRouter(prefix="/events", tags=["Events & Floorplan"])


@router.post("", response_model=EventView, status_code=status.HTTP_201_CREATED)
def create_event(
    payload: EventCreateRequest,
    claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
) -> EventView:
    """Create a new wedding event."""
    return EventController(db).create_event(payload, default_host_user_id=claims.get("sub"))


@router.get("/{event_id}", response_model=EventView)
def get_event(
    event_id: str,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
) -> EventView:
    """Fetch event details by ID."""
    return EventController(db).get_event(event_id)


@router.post("/{event_id}/scan/upload-url", response_model=PresignedUploadView)
def create_scan_upload_url(
    event_id: str,
    payload: PresignedUploadRequest,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
) -> PresignedUploadView:
    """Generate S3 presigned upload URL for hall walkthrough video or 360 panorama."""
    return EventController(db).create_scan_upload_url(event_id, payload)


@router.post("/{event_id}/scan/tag-bev", response_model=FloorplanGeoJSONView)
def tag_and_vectorize_bev(
    event_id: str,
    payload: BEVTaggingRequest,
    x_gemini_api_key: str | None = Header(default=None, alias="X-Gemini-Api-Key"),
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> FloorplanGeoJSONView:
    """Run Pipeline A Stage 4-5: Single-shot Gemini Vision POI tagging and Shapely snapping."""
    return FloorplanController(db, live_state).tag_and_vectorize_bev(
        event_id, payload, gemini_api_key=x_gemini_api_key
    )


@router.post("/{event_id}/scan/analyze-media", response_model=MediaAnalysisResponseView)
async def analyze_scan_media(
    event_id: str,
    file: UploadFile = File(...),
    view: Literal["auto", "overhead", "perspective"] = Query(default="auto"),
    conf: float = Query(default=0.25, gt=0.01, le=0.95),
    hfov: float | None = Query(default=None, gt=10.0, le=170.0),
    auto_approve: bool = Query(default=False),
    x_gemini_api_key: str | None = Header(default=None, alias="X-Gemini-Api-Key"),
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> MediaAnalysisResponseView:
    """
    Upload a venue photo or walkthrough video and run YOLO11x + SAHI + Depth Anything V2 +
    ByteTrack to populate tables, capacities, real chair coordinates, and zones in the database.
    """
    media_bytes = await file.read()
    res = FloorplanController(db, live_state).analyze_media(
        event_id=event_id,
        media_bytes=media_bytes,
        filename=file.filename or "upload.jpg",
        view_flag=view,
        conf=conf,
        hfov_override=hfov,
        auto_approve=auto_approve,
        gemini_api_key=x_gemini_api_key,
    )
    if auto_approve:
        await ws_manager.broadcast_event(
            event_id,
            "FLOORPLAN_APPROVED",
            {
                "tables_evaluated": res.tables_detected,
                "chairs_detected": res.chairs_detected,
                "view_mode": res.view_mode,
            },
        )
    return res


@router.get("/{event_id}/floorplan", response_model=FloorplanGeoJSONView)
def get_floorplan(
    event_id: str,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> FloorplanGeoJSONView:
    """Return canonical GeoJSON of hall, zones, Gemini POIs, tables, and bottleneck warnings."""
    return FloorplanController(db, live_state).get_floorplan(event_id)


@router.post("/{event_id}/floorplan/approve", response_model=FloorplanApproveResponseView)
async def approve_floorplan(
    event_id: str,
    payload: HITLApproveRequest,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> FloorplanApproveResponseView:
    """Approve HITL floorplan, resume Step Functions task token, and execute Pipeline B spatial graph."""
    res = FloorplanController(db, live_state).approve_floorplan(event_id, payload)
    await ws_manager.broadcast_event(
        event_id,
        "FLOORPLAN_APPROVED",
        {
            "tables_evaluated": res.tables_evaluated,
            "wheelchair_accessible_tables": res.wheelchair_accessible_tables,
            "bottleneck_count": len(res.bottleneck_warnings),
        },
    )
    return res
