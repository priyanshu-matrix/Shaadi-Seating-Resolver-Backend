"""REST endpoints for CP-SAT Seating Solver, Active Seating Plan, and Walk-In Fast Path."""

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.controllers.seating_controller import SeatingController
from app.database import get_db
from app.integrations.aws_gateways import ws_manager
from app.models.live_state import ShadiLiveStateRepository, get_live_state_repo
from app.security.dependencies import require_roles
from app.views.rsvp_views import WalkInRequest, WalkInView
from app.views.seating_views import SeatingPlanView, SolveRequest


router = APIRouter(prefix="/events/{event_id}", tags=["Seating Solver"])


@router.post("/solve", response_model=SeatingPlanView)
async def solve_seating(
    event_id: str,
    payload: SolveRequest = SolveRequest(),
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> SeatingPlanView:
    """Trigger Pipeline C deterministic OR-Tools CP-SAT solver (FULL or INCREMENTAL_DELTA)."""
    res = SeatingController(db, live_state).solve_seating(event_id, payload)
    await ws_manager.broadcast_event(
        event_id,
        "SEATING_PLAN_SOLVED",
        {
            "plan_id": res.plan_id,
            "version": res.version,
            "status": res.status,
            "solver_time_ms": res.solver_time_ms,
        },
    )
    return res


@router.get("/seating-plans/active", response_model=SeatingPlanView)
def get_active_seating_plan(
    event_id: str,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> SeatingPlanView:
    """Return active seating chart with per-table breakdown and explainability metrics."""
    return SeatingController(db, live_state).get_active_seating_plan(event_id)


@router.post("/walk-in", response_model=WalkInView)
async def assign_walk_in(
    event_id: str,
    payload: WalkInRequest,
    _claims: dict[str, Any] = Depends(require_roles("HOST", "PLANNER", "CHECKIN_STAFF")),
    db: Session = Depends(get_db),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> WalkInView:
    """Fast-path (< 2s) delta assignment for unannounced wedding-day guests."""
    res = SeatingController(db, live_state).assign_walk_in(event_id, payload)
    await ws_manager.broadcast_event(
        event_id,
        "WALK_IN_ASSIGNED",
        {
            "plan_id": res.plan_id,
            "guest_id": res.guest_id,
            "full_name": res.full_name,
            "assigned_table_code": res.assigned_table_code,
            "seat_index": res.seat_index,
        },
    )
    return res
