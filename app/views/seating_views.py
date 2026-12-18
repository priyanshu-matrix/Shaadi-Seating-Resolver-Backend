"""Pydantic v2 Views for Pipeline C CP-SAT Solver, Explainability Metrics, and 422 IIS Diagnostics."""

from typing import Literal
from pydantic import BaseModel, Field


SolveMode = Literal["FULL", "INCREMENTAL_DELTA"]


class SolveRequest(BaseModel):
    """Request payload for POST /v1/events/{id}/solve."""

    mode: SolveMode = "FULL"
    buffer_seats_per_table: int = Field(default=0, ge=0, le=4)
    max_time_seconds: float | None = Field(default=None, gt=0.1, le=120.0)


class ExplainabilityMetricsView(BaseModel):
    """Explainability KPIs returned with seating charts (Architecture.md §7)."""

    total_confirmed_guests: int
    total_seat_weight_used: int
    total_table_capacity: int
    families_kept_together_pct: float
    wheelchair_compliance_pct: float
    vip_unobstructed_stage_pct: float
    elderly_away_from_speaker_pct: float
    conflict_violations: int = 0


class SeatAssignmentView(BaseModel):
    """Single guest assignment inside a table."""

    guest_id: str
    full_name: str
    party_id: str | None
    family_name: str | None = None
    side: str | None = None
    vip_tier: str | None = None
    is_wheelchair: bool
    is_elderly: bool
    seat_weight: int
    seat_index: int
    seat_xy: list[float] | None = None


class TableAssignmentSummaryView(BaseModel):
    """Per-table seat breakdown inside an active seating plan."""

    table_id: str
    table_code: str
    capacity: int
    used_seat_weight: int
    wheelchair_accessible: bool
    pillar_blocked_stage: bool
    chair_positions: list[list[float]] = Field(default_factory=list)
    guests: list[SeatAssignmentView]


class SeatingPlanView(BaseModel):
    """Versioned seating plan response for /solve and /seating-plans/active."""

    plan_id: str
    event_id: str
    version: int
    status: str
    objective_score: float | None
    solver_time_ms: int | None
    is_active: bool
    explainability: ExplainabilityMetricsView
    tables: list[TableAssignmentSummaryView]


class InfeasibilityDiagnosticView(BaseModel):
    """Structured 422 payload returned when CP-SAT is infeasible (Architecture.md §5.2)."""

    reason: str
    detail: str
    required: int | None = None
    available: int | None = None
    conflicting_guest_ids: list[str] = Field(default_factory=list)
    suggested_tables_to_clear: list[str] = Field(default_factory=list)
