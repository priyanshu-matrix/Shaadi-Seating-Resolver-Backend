"""Event Controller: event lifecycle, scale calibration, and presigned S3 upload URLs."""

from fastapi import HTTPException, status
from shapely.geometry import Polygon
from sqlalchemy.orm import Session

from app.engines.geometry_ops import polygon_to_geojson, simplify_and_orthogonalize_polygon
from app.integrations.aws_gateways import S3PresignGateway
from app.models.entities import Event
from app.views.event_views import (
    EventCreateRequest,
    EventView,
    PresignedUploadRequest,
    PresignedUploadView,
)


class EventController:
    """Orchestrates Event creation, lookup, and scan upload initiation."""

    def __init__(self, db: Session, s3_gateway: S3PresignGateway | None = None) -> None:
        self.db = db
        self.s3_gateway = s3_gateway or S3PresignGateway()

    def create_event(
        self, payload: EventCreateRequest, default_host_user_id: str | None = None
    ) -> EventView:
        """Create a new wedding event and optionally normalize an initial hall boundary."""
        hall_geojson = payload.hall_boundary
        if hall_geojson is not None and hall_geojson.get("type") == "Polygon":
            poly = Polygon(hall_geojson["coordinates"][0])
            hall_geojson = polygon_to_geojson(simplify_and_orthogonalize_polygon(poly))

        host_id = payload.host_user_id or default_host_user_id or "host_unknown"
        event = Event(
            host_user_id=host_id,
            name=payload.name,
            event_type=payload.event_type,
            event_date=payload.event_date,
            scale_meters_per_pixel=payload.scale_meters_per_pixel,
            hall_boundary=hall_geojson,
            floorplan_status="PENDING_SCAN",
        )
        self.db.add(event)
        self.db.commit()
        self.db.refresh(event)
        return EventView.model_validate(event)

    def get_event_or_404(self, event_id: str) -> Event:
        """Fetch an Event ORM entity or raise HTTP 404."""
        event = self.db.get(Event, event_id)
        if event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Event '{event_id}' not found.",
            )
        return event

    def get_event(self, event_id: str) -> EventView:
        """Return serialized EventView."""
        return EventView.model_validate(self.get_event_or_404(event_id))

    def create_scan_upload_url(
        self, event_id: str, payload: PresignedUploadRequest
    ) -> PresignedUploadView:
        """Generate S3 presigned URL for walkthrough video / 360 panorama and mark status SCANNING."""
        event = self.get_event_or_404(event_id)
        if payload.scale_anchor and payload.scale_anchor.reference_pixels:
            event.scale_meters_per_pixel = (
                payload.scale_anchor.reference_meters / payload.scale_anchor.reference_pixels
            )

        presign = self.s3_gateway.create_presigned_upload(
            event_id=event_id,
            filename=payload.filename,
            content_type=payload.content_type,
        )
        event.floorplan_status = "SCANNING"
        self.db.commit()

        return PresignedUploadView(
            event_id=event_id,
            scan_job_id=presign["scan_job_id"],
            upload_url=presign["upload_url"],
            s3_key=presign["s3_key"],
            expires_in_seconds=presign["expires_in_seconds"],
            floorplan_status=event.floorplan_status,
        )
