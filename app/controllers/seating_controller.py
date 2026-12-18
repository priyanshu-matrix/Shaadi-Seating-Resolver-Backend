"""Seating Controller: Pipeline C OR-Tools CP-SAT execution, plan versioning, and <2s Walk-In path."""

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.engines.seating_solver import (
    SolverConstraint,
    SolverGuest,
    SolverTable,
    solve_seating_cpsat,
)
from app.models.entities import (
    Event,
    Guest,
    GuestConstraint,
    GuestParty,
    SeatAssignment,
    SeatingPlan,
    VenueTable,
)
from app.models.live_state import ShadiLiveStateRepository
from app.views.rsvp_views import WalkInRequest, WalkInView
from app.views.seating_views import (
    ExplainabilityMetricsView,
    SeatAssignmentView,
    SeatingPlanView,
    SolveRequest,
    TableAssignmentSummaryView,
)


class SeatingController:
    """Orchestrates deterministic CP-SAT seating solves and incremental walk-in placement."""

    def __init__(self, db: Session, live_state: ShadiLiveStateRepository) -> None:
        self.db = db
        self.live_state = live_state

    def _get_event_or_404(self, event_id: str) -> Event:
        event = self.db.get(Event, event_id)
        if event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Event '{event_id}' not found.",
            )
        return event

    def _build_plan_view(self, plan: SeatingPlan) -> SeatingPlanView:
        tables = list(
            self.db.scalars(
                select(VenueTable)
                .where(VenueTable.event_id == plan.event_id)
                .order_by(VenueTable.table_code)
            ).all()
        )
        guests_map = {
            g.guest_id: g
            for g in self.db.scalars(select(Guest).where(Guest.event_id == plan.event_id)).all()
        }
        parties_map = {
            p.party_id: p
            for p in self.db.scalars(
                select(GuestParty).where(GuestParty.event_id == plan.event_id)
            ).all()
        }
        assignments = list(
            self.db.scalars(
                select(SeatAssignment).where(SeatAssignment.plan_id == plan.plan_id)
            ).all()
        )

        by_table: dict[str, list[SeatAssignment]] = {t.table_id: [] for t in tables}
        for a in assignments:
            by_table.setdefault(a.table_id, []).append(a)

        table_views: list[TableAssignmentSummaryView] = []
        for t in tables:
            seat_views: list[SeatAssignmentView] = []
            used_weight = 0
            chairs = t.chair_positions or []
            for a in sorted(by_table.get(t.table_id, []), key=lambda item: (item.seat_index or 0)):
                g = guests_map.get(a.guest_id)
                if g is None:
                    continue
                p = parties_map.get(g.party_id) if g.party_id else None
                used_weight += g.seat_weight
                seat_idx = a.seat_index or 1
                seat_xy = chairs[seat_idx - 1] if 1 <= seat_idx <= len(chairs) else None
                seat_views.append(
                    SeatAssignmentView(
                        guest_id=g.guest_id,
                        full_name=g.full_name,
                        party_id=g.party_id,
                        family_name=p.family_name if p else None,
                        side=p.side if p else None,
                        vip_tier=p.vip_tier if p else None,
                        is_wheelchair=g.is_wheelchair,
                        is_elderly=g.is_elderly,
                        seat_weight=g.seat_weight,
                        seat_index=seat_idx,
                        seat_xy=seat_xy,
                    )
                )
            table_views.append(
                TableAssignmentSummaryView(
                    table_id=t.table_id,
                    table_code=t.table_code,
                    capacity=t.capacity,
                    used_seat_weight=used_weight,
                    wheelchair_accessible=t.wheelchair_accessible,
                    pillar_blocked_stage=t.pillar_blocked_stage,
                    chair_positions=chairs,
                    guests=seat_views,
                )
            )

        explain = ExplainabilityMetricsView.model_validate(plan.metrics_json)
        return SeatingPlanView(
            plan_id=plan.plan_id,
            event_id=plan.event_id,
            version=plan.version,
            status=plan.status,
            objective_score=plan.objective_score,
            solver_time_ms=plan.solver_time_ms,
            is_active=plan.is_active,
            explainability=explain,
            tables=table_views,
        )

    def _run_solver_and_persist(
        self,
        event_id: str,
        mode: str,
        buffer_seats_per_table: int,
        max_time_seconds: float,
        lock_existing_active: bool = False,
    ) -> SeatingPlan:
        tables = list(
            self.db.scalars(
                select(VenueTable)
                .where(VenueTable.event_id == event_id)
                .order_by(VenueTable.table_code)
            ).all()
        )
        guests = list(
            self.db.scalars(
                select(Guest).where(
                    Guest.event_id == event_id,
                    Guest.rsvp_status.in_(["CONFIRMED", "WALK_IN"]),
                )
            ).all()
        )
        parties_map = {
            p.party_id: p
            for p in self.db.scalars(
                select(GuestParty).where(GuestParty.event_id == event_id)
            ).all()
        }
        constraints = list(
            self.db.scalars(
                select(GuestConstraint).where(GuestConstraint.event_id == event_id)
            ).all()
        )

        locked_map: dict[str, str] = {}
        active_plan = self.db.scalar(
            select(SeatingPlan).where(
                SeatingPlan.event_id == event_id,
                SeatingPlan.is_active.is_(True),
            )
        )
        checked_in_ids = self.live_state.get_checked_in_guest_ids(event_id)
        if active_plan is not None and (mode == "INCREMENTAL_DELTA" or lock_existing_active):
            for a in self.db.scalars(
                select(SeatAssignment).where(SeatAssignment.plan_id == active_plan.plan_id)
            ).all():
                if lock_existing_active or a.guest_id in checked_in_ids:
                    locked_map[a.guest_id] = a.table_id

        solver_tables = [
            SolverTable(
                table_id=t.table_id,
                table_code=t.table_code,
                capacity=t.capacity,
                centroid_x=t.centroid_xy[0],
                centroid_y=t.centroid_xy[1],
                wheelchair_accessible=t.wheelchair_accessible,
                pillar_blocked_stage=t.pillar_blocked_stage,
                dist_stage_m=t.dist_stage_m if t.dist_stage_m is not None else 15.0,
                dist_buffet_m=t.dist_buffet_m if t.dist_buffet_m is not None else 15.0,
                dist_exit_m=t.dist_exit_m if t.dist_exit_m is not None else 15.0,
                dist_washroom_m=t.dist_washroom_m if t.dist_washroom_m is not None else 15.0,
                dist_speaker_m=t.dist_speaker_m if t.dist_speaker_m is not None else 20.0,
                crowd_congestion_score=t.crowd_congestion_score,
            )
            for t in tables
        ]

        solver_guests = []
        for g in guests:
            party = parties_map.get(g.party_id) if g.party_id else None
            pinned = g.pinned_table_id or locked_map.get(g.guest_id)
            solver_guests.append(
                SolverGuest(
                    guest_id=g.guest_id,
                    full_name=g.full_name,
                    party_id=g.party_id or f"SOLO_{g.guest_id}",
                    side=party.side if party else "MUTUAL",
                    vip_tier=party.vip_tier if party else "STANDARD",
                    is_wheelchair=g.is_wheelchair,
                    is_elderly=g.is_elderly,
                    needs_highchair=g.needs_highchair,
                    pinned_table_id=pinned,
                )
            )

        solver_constraints = [
            SolverConstraint(
                guest_a_id=c.guest_a_id,
                guest_b_id=c.guest_b_id,
                constraint_type=c.constraint_type,
                weight=c.weight,
            )
            for c in constraints
        ]

        settings = get_settings()
        result = solve_seating_cpsat(
            guests=solver_guests,
            tables=solver_tables,
            constraints=solver_constraints,
            buffer_seats_per_table=buffer_seats_per_table,
            adjacent_threshold_m=settings.adjacent_table_threshold_m,
            seed=settings.solver_seed,
            max_time_seconds=max_time_seconds,
        )

        # Deactivate previous active plans and create new version
        max_ver = self.db.scalar(
            select(func.max(SeatingPlan.version)).where(SeatingPlan.event_id == event_id)
        )
        next_version = (max_ver or 0) + 1
        self.db.execute(
            update(SeatingPlan)
            .where(SeatingPlan.event_id == event_id)
            .values(is_active=False)
        )

        plan = SeatingPlan(
            event_id=event_id,
            version=next_version,
            status=result.status,
            objective_score=result.objective_score,
            solver_time_ms=result.solver_time_ms,
            is_active=True,
            metrics_json=result.explainability,
        )
        self.db.add(plan)
        self.db.flush()

        for gid, tid in result.assignments.items():
            self.db.add(
                SeatAssignment(
                    plan_id=plan.plan_id,
                    guest_id=gid,
                    table_id=tid,
                    seat_index=result.seat_indices[gid],
                )
            )

        self.db.commit()
        self.db.refresh(plan)
        return plan

    def solve_seating(self, event_id: str, payload: SolveRequest) -> SeatingPlanView:
        """Trigger Pipeline C CP-SAT optimization for the event."""
        self._get_event_or_404(event_id)
        settings = get_settings()
        max_t = payload.max_time_seconds or settings.solver_max_time_seconds
        plan = self._run_solver_and_persist(
            event_id=event_id,
            mode=payload.mode,
            buffer_seats_per_table=payload.buffer_seats_per_table,
            max_time_seconds=max_t,
            lock_existing_active=False,
        )
        return self._build_plan_view(plan)

    def get_active_seating_plan(self, event_id: str) -> SeatingPlanView:
        """Return currently active seating plan with explainability metrics."""
        self._get_event_or_404(event_id)
        plan = self.db.scalar(
            select(SeatingPlan).where(
                SeatingPlan.event_id == event_id,
                SeatingPlan.is_active.is_(True),
            )
        )
        if plan is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No active seating plan exists for event '{event_id}'.",
            )
        return self._build_plan_view(plan)

    def assign_walk_in(self, event_id: str, payload: WalkInRequest) -> WalkInView:
        """
        Fast-path (< 2s) incremental assignment for an unannounced wedding-day walk-in guest.
        Locks all currently seated guests so nobody is displaced.
        """
        self._get_event_or_404(event_id)
        settings = get_settings()

        party_id = payload.prefer_party_id
        if party_id is None:
            walkin_party = GuestParty(
                event_id=event_id,
                family_name=payload.family_name,
                side=payload.side,
                vip_tier=payload.vip_tier,
            )
            self.db.add(walkin_party)
            self.db.flush()
            party_id = walkin_party.party_id

        guest = Guest(
            event_id=event_id,
            party_id=party_id,
            full_name=payload.full_name,
            rsvp_status="WALK_IN",
            is_wheelchair=payload.is_wheelchair,
            is_elderly=payload.is_elderly,
            needs_highchair=payload.needs_highchair,
        )
        self.db.add(guest)
        self.db.flush()

        plan = self._run_solver_and_persist(
            event_id=event_id,
            mode="INCREMENTAL_DELTA",
            buffer_seats_per_table=0,
            max_time_seconds=settings.walkin_solver_max_time_seconds,
            lock_existing_active=True,
        )

        assignment = self.db.scalar(
            select(SeatAssignment).where(
                SeatAssignment.plan_id == plan.plan_id,
                SeatAssignment.guest_id == guest.guest_id,
            )
        )
        assert assignment is not None
        table = self.db.get(VenueTable, assignment.table_id)
        assert table is not None

        return WalkInView(
            event_id=event_id,
            plan_id=plan.plan_id,
            guest_id=guest.guest_id,
            full_name=guest.full_name,
            assigned_table_id=table.table_id,
            assigned_table_code=table.table_code,
            seat_index=assignment.seat_index or 1,
            solver_time_ms=plan.solver_time_ms or 0,
            displaced_guests=0,
        )
