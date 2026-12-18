"""SQLAlchemy ORM Models mirroring Architecture.md §6.1 Aurora PostgreSQL + PostGIS schema."""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.spatial_types import SpatialGeometry, to_shapely


def _uuid() -> str:
    return str(uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """Authenticated user account (HOST, PLANNER, or CHECKIN_STAFF)."""

    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="PLANNER", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class Event(Base):
    """Wedding event and top-level venue floorplan metadata."""

    __tablename__ = "events"

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    host_user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    event_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scale_meters_per_pixel: Mapped[float | None] = mapped_column(Float, nullable=True)
    hall_boundary: Mapped[dict[str, Any] | None] = mapped_column(SpatialGeometry, nullable=True)
    floorplan_status: Mapped[str] = mapped_column(String(32), default="PENDING_SCAN", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    zones: Mapped[list["VenueZone"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    tables: Mapped[list["VenueTable"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    parties: Mapped[list["GuestParty"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    guests: Mapped[list["Guest"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    constraints: Mapped[list["GuestConstraint"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    seating_plans: Mapped[list["SeatingPlan"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )


class VenueZone(Base):
    """Spatial zones and POIs (STAGE_MANDAP, BUFFET_COUNTER, EXIT_DOOR, WHEELCHAIR_RAMP, etc.)."""

    __tablename__ = "venue_zones"

    zone_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    zone_type: Mapped[str] = mapped_column(String(50), nullable=False)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    geom: Mapped[dict[str, Any]] = mapped_column(SpatialGeometry, nullable=False)
    ai_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict, nullable=False)

    event: Mapped["Event"] = relationship(back_populates="zones")


class VenueTable(Base):
    """Banquet tables with precomputed deterministic spatial and accessibility metrics."""

    __tablename__ = "venue_tables"
    __table_args__ = (CheckConstraint("capacity > 0", name="ck_venue_tables_capacity_pos"),)

    table_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    table_code: Mapped[str] = mapped_column(String(32), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    geom: Mapped[dict[str, Any]] = mapped_column(SpatialGeometry, nullable=False)
    wheelchair_accessible: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pillar_blocked_stage: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dist_stage_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    dist_buffet_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    dist_exit_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    dist_washroom_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    dist_speaker_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    crowd_congestion_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    chair_positions: Mapped[list[list[float]]] = mapped_column(JSON, default=list, nullable=False)

    event: Mapped["Event"] = relationship(back_populates="tables")

    @property
    def centroid_xy(self) -> tuple[float, float]:
        """Compute deterministic (x, y) centroid from stored table polygon."""
        geom_obj = to_shapely(self.geom)
        if geom_obj is None:
            return (0.0, 0.0)
        c = geom_obj.centroid
        return (float(c.x), float(c.y))


class GuestParty(Base):
    """Family unit (Party) with Bride/Groom/Mutual side and VIP tier."""

    __tablename__ = "guest_parties"

    party_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    family_name: Mapped[str] = mapped_column(String(255), nullable=False)
    side: Mapped[str] = mapped_column(String(20), nullable=False)
    vip_tier: Mapped[str] = mapped_column(String(20), default="STANDARD", nullable=False)

    event: Mapped["Event"] = relationship(back_populates="parties")
    guests: Mapped[list["Guest"]] = relationship(back_populates="party")


class Guest(Base):
    """Individual wedding guest with RSVP status, accessibility needs, and optional pinned table."""

    __tablename__ = "guests"

    guest_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    party_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("guest_parties.party_id", ondelete="SET NULL"), nullable=True
    )
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    rsvp_status: Mapped[str] = mapped_column(String(20), default="PENDING", nullable=False)
    is_wheelchair: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_elderly: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    needs_highchair: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pinned_table_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("venue_tables.table_id", ondelete="SET NULL"), nullable=True
    )

    event: Mapped["Event"] = relationship(back_populates="guests")
    party: Mapped["GuestParty | None"] = relationship(back_populates="guests")

    @property
    def seat_weight(self) -> int:
        """Wheelchair guests consume 2 seat slots for physical clearance & transfer."""
        return 2 if self.is_wheelchair else 1


class GuestConstraint(Base):
    """Pairwise social constraints: MUST_SIT_WITH, PREFER_NEAR, DO_NOT_SIT_WITH."""

    __tablename__ = "guest_constraints"

    constraint_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    guest_a_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("guests.guest_id", ondelete="CASCADE"), nullable=False
    )
    guest_b_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("guests.guest_id", ondelete="CASCADE"), nullable=False
    )
    constraint_type: Mapped[str] = mapped_column(String(32), nullable=False)
    weight: Mapped[int] = mapped_column(Integer, default=100, nullable=False)

    event: Mapped["Event"] = relationship(back_populates="constraints")


class SeatingPlan(Base):
    """Versioned CP-SAT seating solution with explainability metrics."""

    __tablename__ = "seating_plans"

    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    objective_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    solver_time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    event: Mapped["Event"] = relationship(back_populates="seating_plans")
    assignments: Mapped[list["SeatAssignment"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )


class SeatAssignment(Base):
    """Guest-to-table assignment for a specific seating plan version."""

    __tablename__ = "seat_assignments"

    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("seating_plans.plan_id", ondelete="CASCADE"), primary_key=True
    )
    guest_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("guests.guest_id", ondelete="CASCADE"), primary_key=True
    )
    table_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("venue_tables.table_id", ondelete="CASCADE"), nullable=False
    )
    seat_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    plan: Mapped["SeatingPlan"] = relationship(back_populates="assignments")
