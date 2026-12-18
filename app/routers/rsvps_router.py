"""REST endpoints for Bulk RSVPs, Guest listing, and Wedding-Day QR Check-Ins."""

from typing import Any

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.controllers.rsvp_controller import RSVPController
from app.database import get_db
from app.integrations.aws_gateways import ws_manager
from app.models.live_state import ShadiLiveStateRepository, get_live_state_repo
from app.security.dependencies import require_roles
from app.views.rsvp_views import (
    BulkRSVPRequest,
    BulkRSVPView,
    CheckInRequest,
    CheckInView,
    GuestView,
)


router = APIRouter(prefix="/events/{event_id}", tags=["RSVPs & Check-In"])


@router.post("/rsvps/bulk", response_model=BulkRSVPView, status_code=status.HTTP_201_CREATED)
def bulk_import_rsvps(
    event_id: str,
    payload: BulkRSVPRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> BulkRSVPView:
    """Idempotent bulk import of guest families, accessibility flags, and social constraints."""
    return RSVPController(db, live_state).bulk_import_rsvps(
        event_id=event_id,
        payload=payload,
        idempotency_key=idempotency_key,
    )


@router.get("/guests", response_model=list[GuestView])
def list_guests(
    event_id: str,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> list[GuestView]:
    """List all guests for an event."""
    return RSVPController(db, live_state).list_guests(event_id)


@router.post("/check-in", response_model=CheckInView)
async def check_in_guest(
    event_id: str,
    payload: CheckInRequest,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> CheckInView:
    """Record wedding-day QR check-in and broadcast over WebSocket."""
    res = RSVPController(db, live_state).check_in_guest(event_id, payload)
    await ws_manager.broadcast_event(
        event_id,
        "GUEST_CHECKED_IN",
        {
            "guest_id": res.guest_id,
            "full_name": res.full_name,
            "assigned_table_code": res.assigned_table_code,
            "seat_index": res.seat_index,
        },
    )
    return res
