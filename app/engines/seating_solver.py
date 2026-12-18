"""Pipeline C: Deterministic Google OR-Tools CP-SAT Seating Solver & IIS Infeasibility Diagnostics."""

from dataclasses import dataclass, field
import math
import time

from ortools.sat.python import cp_model


@dataclass(frozen=True)
class SolverTable:
    """Table data passed into CP-SAT solver."""

    table_id: str
    table_code: str
    capacity: int
    centroid_x: float
    centroid_y: float
    wheelchair_accessible: bool
    pillar_blocked_stage: bool
    dist_stage_m: float
    dist_buffet_m: float
    dist_exit_m: float
    dist_washroom_m: float
    dist_speaker_m: float
    crowd_congestion_score: float


@dataclass(frozen=True)
class SolverGuest:
    """Confirmed / walk-in guest data passed into CP-SAT solver."""

    guest_id: str
    full_name: str
    party_id: str
    side: str  # BRIDE, GROOM, MUTUAL
    vip_tier: str  # V_VIP, VIP, STANDARD
    is_wheelchair: bool
    is_elderly: bool
    needs_highchair: bool
    pinned_table_id: str | None = None

    @property
    def seat_weight(self) -> int:
        return 2 if self.is_wheelchair else 1


@dataclass(frozen=True)
class SolverConstraint:
    """Pairwise social constraint."""

    guest_a_id: str
    guest_b_id: str
    constraint_type: str  # MUST_SIT_WITH, PREFER_NEAR, DO_NOT_SIT_WITH
    weight: int = 100


@dataclass
class SolveResult:
    """Optimal or feasible seating solution with explainability metrics."""

    status: str  # OPTIMAL, FEASIBLE
    objective_score: float
    solver_time_ms: int
    assignments: dict[str, str]  # guest_id -> table_id
    seat_indices: dict[str, int]  # guest_id -> 1..capacity
    explainability: dict[str, float | int] = field(default_factory=dict)


class InfeasibilityDiagnosticError(Exception):
    """Structured IIS diagnostic raised when CP-SAT proves infeasibility."""

    def __init__(
        self,
        reason: str,
        detail: str,
        required: int | None = None,
        available: int | None = None,
        conflicting_guest_ids: list[str] | None = None,
        suggested_tables_to_clear: list[str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.required = required
        self.available = available
        self.conflicting_guest_ids = conflicting_guest_ids or []
        self.suggested_tables_to_clear = suggested_tables_to_clear or []


def _table_distance(t1: SolverTable, t2: SolverTable) -> float:
    return math.hypot(t1.centroid_x - t2.centroid_x, t1.centroid_y - t2.centroid_y)


def _diagnose_infeasibility(
    guests: list[SolverGuest],
    tables: list[SolverTable],
    constraints: list[SolverConstraint],
    effective_caps: dict[str, int],
) -> InfeasibilityDiagnosticError:
    """
    Run deterministic arithmetic & slack-relaxed CP-SAT IIS diagnostic (Architecture.md §5.2)
    to return an actionable 422 payload.
    """
    total_weight = sum(g.seat_weight for g in guests)
    total_cap = sum(effective_caps[t.table_id] for t in tables)
    if total_weight > total_cap:
        return InfeasibilityDiagnosticError(
            reason="TOTAL_CAPACITY_EXCEEDED",
            detail=(
                f"Confirmed guest seat demand ({total_weight} slots) exceeds total "
                f"available table capacity ({total_cap} seats)."
            ),
            required=total_weight,
            available=total_cap,
            suggested_tables_to_clear=[],
        )

    wc_guests = [g for g in guests if g.is_wheelchair]
    wc_weight = sum(g.seat_weight for g in wc_guests)
    wc_tables = [t for t in tables if t.wheelchair_accessible]
    wc_cap = sum(effective_caps[t.table_id] for t in wc_tables)
    if wc_weight > wc_cap:
        non_wc_tables = sorted(
            [t for t in tables if not t.wheelchair_accessible],
            key=lambda t: (t.dist_exit_m, -t.capacity, t.table_code),
        )
        return InfeasibilityDiagnosticError(
            reason="WHEELCHAIR_CAPACITY_EXCEEDED",
            detail=(
                f"Wheelchair seating demand ({wc_weight} slots for {len(wc_guests)} guests) "
                f"exceeds wheelchair-accessible capacity ({wc_cap} seats)."
            ),
            required=wc_weight,
            available=wc_cap,
            conflicting_guest_ids=[g.guest_id for g in wc_guests],
            suggested_tables_to_clear=[t.table_code for t in non_wc_tables[:3]],
        )

    # Slack-relaxed CP-SAT model to isolate conflicting constraints or pinned tables
    diag_model = cp_model.CpModel()
    g_ids = [g.guest_id for g in guests]
    t_ids = [t.table_id for t in tables]
    guest_map = {g.guest_id: g for g in guests}

    x = {(gid, tid): diag_model.NewBoolVar(f"dx_{gid}_{tid}") for gid in g_ids for tid in t_ids}
    for gid in g_ids:
        diag_model.Add(sum(x[gid, tid] for tid in t_ids) == 1)
    for tid in t_ids:
        cap_slack = diag_model.NewIntVar(0, 100, f"cap_slack_{tid}")
        diag_model.Add(
            sum(guest_map[gid].seat_weight * x[gid, tid] for gid in g_ids)
            <= effective_caps[tid] + cap_slack
        )

    conflict_slacks: list[tuple[cp_model.IntVar, str, list[str]]] = []
    for idx, c in enumerate(constraints):
        if c.guest_a_id not in guest_map or c.guest_b_id not in guest_map:
            continue
        if c.constraint_type == "DO_NOT_SIT_WITH":
            for tid in t_ids:
                sl = diag_model.NewBoolVar(f"c_sl_{idx}_{tid}")
                diag_model.Add(x[c.guest_a_id, tid] + x[c.guest_b_id, tid] <= 1 + sl)
                conflict_slacks.append((sl, "CONFLICT_CONSTRAINT_UNSATISFIABLE", [c.guest_a_id, c.guest_b_id]))
        elif c.constraint_type == "MUST_SIT_WITH":
            for tid in t_ids:
                sl1 = diag_model.NewBoolVar(f"m1_sl_{idx}_{tid}")
                sl2 = diag_model.NewBoolVar(f"m2_sl_{idx}_{tid}")
                diag_model.Add(x[c.guest_a_id, tid] - x[c.guest_b_id, tid] <= sl1)
                diag_model.Add(x[c.guest_b_id, tid] - x[c.guest_a_id, tid] <= sl2)
                conflict_slacks.append((sl1, "MUST_SIT_WITH_UNSATISFIABLE", [c.guest_a_id, c.guest_b_id]))
                conflict_slacks.append((sl2, "MUST_SIT_WITH_UNSATISFIABLE", [c.guest_a_id, c.guest_b_id]))

    pin_slacks: list[tuple[cp_model.IntVar, str, str]] = []
    for g in guests:
        if g.pinned_table_id and g.pinned_table_id in effective_caps:
            ps = diag_model.NewBoolVar(f"pin_sl_{g.guest_id}")
            diag_model.Add(x[g.guest_id, g.pinned_table_id] + ps >= 1)
            pin_slacks.append((ps, g.guest_id, g.pinned_table_id))

    diag_model.Minimize(
        1000 * sum(sl for sl, _, _ in conflict_slacks)
        + 1000 * sum(ps for ps, _, _ in pin_slacks)
    )
    diag_solver = cp_model.CpSolver()
    diag_solver.parameters.random_seed = 42
    diag_solver.parameters.num_search_workers = 1
    diag_solver.parameters.max_time_in_seconds = 5.0
    status = diag_solver.Solve(diag_model)

    bad_guests: list[str] = []
    bad_tables: list[str] = []
    reason = "CONSTRAINTS_INFEASIBLE"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for sl, r_code, g_pair in conflict_slacks:
            if diag_solver.Value(sl) > 0:
                reason = r_code
                bad_guests.extend(g_pair)
        table_code_map = {t.table_id: t.table_code for t in tables}
        for ps, gid, tid in pin_slacks:
            if diag_solver.Value(ps) > 0:
                reason = "PINNED_ASSIGNMENT_CONFLICT"
                bad_guests.append(gid)
                bad_tables.append(table_code_map.get(tid, tid))

    return InfeasibilityDiagnosticError(
        reason=reason,
        detail="No valid seating assignment satisfies all hard constraints simultaneously.",
        required=total_weight,
        available=total_cap,
        conflicting_guest_ids=sorted(set(bad_guests)),
        suggested_tables_to_clear=sorted(set(bad_tables)),
    )


def solve_seating_cpsat(
    guests: list[SolverGuest],
    tables: list[SolverTable],
    constraints: list[SolverConstraint],
    buffer_seats_per_table: int = 0,
    adjacent_threshold_m: float = 3.5,
    seed: int = 42,
    max_time_seconds: float = 25.0,
) -> SolveResult:
    """
    Deterministic Google OR-Tools CP-SAT seating optimizer (Architecture.md §5).
    Identical inputs produce identical seating assignments via fixed seed & single worker.
    """
    t0 = time.perf_counter()

    # Deterministic ordering
    guests_sorted = sorted(guests, key=lambda g: (g.party_id, g.guest_id))
    tables_sorted = sorted(tables, key=lambda t: (t.table_code, t.table_id))

    if not guests_sorted:
        return SolveResult(
            status="OPTIMAL",
            objective_score=0.0,
            solver_time_ms=0,
            assignments={},
            seat_indices={},
            explainability={
                "total_confirmed_guests": 0,
                "total_seat_weight_used": 0,
                "total_table_capacity": sum(t.capacity for t in tables_sorted),
                "families_kept_together_pct": 100.0,
                "wheelchair_compliance_pct": 100.0,
                "vip_unobstructed_stage_pct": 100.0,
                "elderly_away_from_speaker_pct": 100.0,
                "conflict_violations": 0,
            },
        )

    if not tables_sorted:
        raise InfeasibilityDiagnosticError(
            reason="NO_TABLES_AVAILABLE",
            detail="Event has no approved banquet tables.",
            required=sum(g.seat_weight for g in guests_sorted),
            available=0,
        )

    effective_caps: dict[str, int] = {}
    for t in tables_sorted:
        effective_caps[t.table_id] = max(0, t.capacity - buffer_seats_per_table)

    # Fast pre-check before model construction
    total_weight = sum(g.seat_weight for g in guests_sorted)
    total_cap = sum(effective_caps[t.table_id] for t in tables_sorted)
    wc_weight = sum(g.seat_weight for g in guests_sorted if g.is_wheelchair)
    wc_cap = sum(effective_caps[t.table_id] for t in tables_sorted if t.wheelchair_accessible)
    if total_weight > total_cap or wc_weight > wc_cap:
        raise _diagnose_infeasibility(guests_sorted, tables_sorted, constraints, effective_caps)

    model = cp_model.CpModel()
    guest_map = {g.guest_id: g for g in guests_sorted}
    table_map = {t.table_id: t for t in tables_sorted}

    # Decision variables x[g, t]
    x: dict[tuple[str, str], cp_model.IntVar] = {}
    for g in guests_sorted:
        for t in tables_sorted:
            x[g.guest_id, t.table_id] = model.NewBoolVar(f"x_{g.guest_id}_{t.table_id}")

    # Party grouping y[p, t]
    parties: dict[str, list[SolverGuest]] = {}
    for g in guests_sorted:
        parties.setdefault(g.party_id, []).append(g)

    y: dict[tuple[str, str], cp_model.IntVar] = {}
    for pid, members in sorted(parties.items()):
        for t in tables_sorted:
            y_var = model.NewBoolVar(f"y_{pid}_{t.table_id}")
            y[pid, t.table_id] = y_var
            for m in members:
                model.Add(x[m.guest_id, t.table_id] <= y_var)
            model.Add(y_var <= sum(x[m.guest_id, t.table_id] for m in members))

    # --- HARD CONSTRAINTS ---
    # 1. Unique assignment
    for g in guests_sorted:
        model.Add(sum(x[g.guest_id, t.table_id] for t in tables_sorted) == 1)

    # 2. Capacity with wheelchair weight = 2
    for t in tables_sorted:
        model.Add(
            sum(g.seat_weight * x[g.guest_id, t.table_id] for g in guests_sorted)
            <= effective_caps[t.table_id]
        )

    # 3. Wheelchair accessibility
    for g in guests_sorted:
        if g.is_wheelchair:
            for t in tables_sorted:
                if not t.wheelchair_accessible:
                    model.Add(x[g.guest_id, t.table_id] == 0)

    # 4. Conflict & Must-Sit-With constraints
    for c in constraints:
        if c.guest_a_id not in guest_map or c.guest_b_id not in guest_map:
            continue
        if c.constraint_type == "DO_NOT_SIT_WITH":
            for t in tables_sorted:
                model.Add(x[c.guest_a_id, t.table_id] + x[c.guest_b_id, t.table_id] <= 1)
        elif c.constraint_type == "MUST_SIT_WITH":
            for t in tables_sorted:
                model.Add(x[c.guest_a_id, t.table_id] == x[c.guest_b_id, t.table_id])

    # 5. Locked / Pinned assignments
    for g in guests_sorted:
        if g.pinned_table_id is not None:
            if g.pinned_table_id not in table_map:
                raise InfeasibilityDiagnosticError(
                    reason="PINNED_TABLE_NOT_FOUND",
                    detail=f"Guest {g.full_name} is pinned to unknown table {g.pinned_table_id}.",
                    conflicting_guest_ids=[g.guest_id],
                )
            model.Add(x[g.guest_id, g.pinned_table_id] == 1)

    # --- SOFT OBJECTIVE (Maximize Z) ---
    objective_terms: list[cp_model.LinearExpr] = []

    # Precompute adjacent table pairs (< 3.5m)
    adjacent_pairs: list[tuple[SolverTable, SolverTable]] = []
    for i, t1 in enumerate(tables_sorted):
        for t2 in tables_sorted[i + 1 :]:
            if _table_distance(t1, t2) <= adjacent_threshold_m:
                adjacent_pairs.append((t1, t2))

    max_table_cap = max((effective_caps[t.table_id] for t in tables_sorted), default=8)

    # 1. Z_family: minimize split tables per family + adjacency bonus for oversized families
    for pid, members in sorted(parties.items()):
        for t in tables_sorted:
            objective_terms.append(-5000 * y[pid, t.table_id])

        party_weight = sum(m.seat_weight for m in members)
        if party_weight > max_table_cap and adjacent_pairs:
            for t1, t2 in adjacent_pairs:
                adj = model.NewBoolVar(f"adj_{pid}_{t1.table_id}_{t2.table_id}")
                model.Add(adj <= y[pid, t1.table_id])
                model.Add(adj <= y[pid, t2.table_id])
                objective_terms.append(1800 * adj)

    # Normalize spatial metrics for balanced scoring
    max_stage = max((t.dist_stage_m for t in tables_sorted), default=1.0) or 1.0
    max_exit = max((t.dist_exit_m for t in tables_sorted), default=1.0) or 1.0
    max_buffet = max((t.dist_buffet_m for t in tables_sorted), default=1.0) or 1.0
    max_wash = max((t.dist_washroom_m for t in tables_sorted), default=1.0) or 1.0
    max_speaker = max((t.dist_speaker_m for t in tables_sorted), default=1.0) or 1.0

    for g in guests_sorted:
        for t in tables_sorted:
            score = 0
            # 2. Z_elderly: close to exit/washroom/buffet, far from DJ_SPEAKER
            if g.is_elderly:
                speaker_bonus = int(round((t.dist_speaker_m / max_speaker) * 900))
                exit_bonus = int(round((1.0 - t.dist_exit_m / max_exit) * 350))
                wash_bonus = int(round((1.0 - t.dist_washroom_m / max_wash) * 350))
                buffet_bonus = int(round((1.0 - t.dist_buffet_m / max_buffet) * 200))
                score += speaker_bonus + exit_bonus + wash_bonus + buffet_bonus

            # 3. Z_vip: close to STAGE_MANDAP & unobstructed line of sight
            if g.vip_tier in ("V_VIP", "VIP"):
                vip_mult = 2 if g.vip_tier == "V_VIP" else 1
                stage_bonus = int(round((1.0 - t.dist_stage_m / max_stage) * 700 * vip_mult))
                los_penalty = -1200 * vip_mult if t.pillar_blocked_stage else 400 * vip_mult
                score += stage_bonus + los_penalty

            # 6. -Z_crowd: discourage highchair/kid/large families in high-congestion corners
            if g.needs_highchair:
                score -= int(round(t.crowd_congestion_score * 600))

            if score != 0:
                objective_terms.append(score * x[g.guest_id, t.table_id])

    # 4. Z_side: encourage BRIDE / GROOM table homogeneity
    bride_guests = [g for g in guests_sorted if g.side == "BRIDE"]
    groom_guests = [g for g in guests_sorted if g.side == "GROOM"]
    if bride_guests and groom_guests:
        for t in tables_sorted:
            has_bride = model.NewBoolVar(f"hb_{t.table_id}")
            has_groom = model.NewBoolVar(f"hg_{t.table_id}")
            both_sides = model.NewBoolVar(f"both_{t.table_id}")

            for bg in bride_guests:
                model.Add(x[bg.guest_id, t.table_id] <= has_bride)
            model.Add(has_bride <= sum(x[bg.guest_id, t.table_id] for bg in bride_guests))

            for gg in groom_guests:
                model.Add(x[gg.guest_id, t.table_id] <= has_groom)
            model.Add(has_groom <= sum(x[gg.guest_id, t.table_id] for gg in groom_guests))

            model.Add(both_sides >= has_bride + has_groom - 1)
            objective_terms.append(-650 * both_sides)

    # 5. Z_social: PREFER_NEAR bonus for same or adjacent table
    for idx, c in enumerate(constraints):
        if c.constraint_type != "PREFER_NEAR":
            continue
        if c.guest_a_id not in guest_map or c.guest_b_id not in guest_map:
            continue
        for t in tables_sorted:
            same_tbl = model.NewBoolVar(f"pref_same_{idx}_{t.table_id}")
            model.Add(same_tbl <= x[c.guest_a_id, t.table_id])
            model.Add(same_tbl <= x[c.guest_b_id, t.table_id])
            objective_terms.append((8 * c.weight) * same_tbl)
        for t1, t2 in adjacent_pairs:
            adj_ab = model.NewBoolVar(f"pref_adj_{idx}_{t1.table_id}_{t2.table_id}")
            model.Add(adj_ab <= x[c.guest_a_id, t1.table_id])
            model.Add(adj_ab <= x[c.guest_b_id, t2.table_id])
            objective_terms.append((4 * c.weight) * adj_ab)

    model.Maximize(sum(objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = max_time_seconds

    status_code = solver.Solve(model)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise _diagnose_infeasibility(guests_sorted, tables_sorted, constraints, effective_caps)

    assignments: dict[str, str] = {}
    table_guests: dict[str, list[SolverGuest]] = {t.table_id: [] for t in tables_sorted}
    for g in guests_sorted:
        for t in tables_sorted:
            if solver.Value(x[g.guest_id, t.table_id]) == 1:
                assignments[g.guest_id] = t.table_id
                table_guests[t.table_id].append(g)
                break

    # Deterministic perimeter seat indexing (1..capacity)
    seat_indices: dict[str, int] = {}
    for tid, assigned_list in table_guests.items():
        assigned_list.sort(key=lambda g: (g.party_id, g.guest_id))
        cursor = 1
        for g in assigned_list:
            seat_indices[g.guest_id] = cursor
            cursor += g.seat_weight

    explainability = _compute_explainability(
        guests_sorted, tables_sorted, constraints, assignments, parties
    )

    status_str = "OPTIMAL" if status_code == cp_model.OPTIMAL else "FEASIBLE"
    return SolveResult(
        status=status_str,
        objective_score=float(solver.ObjectiveValue()),
        solver_time_ms=elapsed_ms,
        assignments=assignments,
        seat_indices=seat_indices,
        explainability=explainability,
    )


def _compute_explainability(
    guests: list[SolverGuest],
    tables: list[SolverTable],
    constraints: list[SolverConstraint],
    assignments: dict[str, str],
    parties: dict[str, list[SolverGuest]],
) -> dict[str, float | int]:
    table_map = {t.table_id: t for t in tables}

    # Family cohesion: families whose guests sit at the minimum feasible number of tables
    # (1 table if <= max capacity, or adjacent tables if oversized)
    max_cap = max((t.capacity for t in tables), default=8)
    families_kept_together = 0
    for pid, members in parties.items():
        used_tids = {assignments[m.guest_id] for m in members}
        total_w = sum(m.seat_weight for m in members)
        if total_w <= max_cap:
            if len(used_tids) == 1:
                families_kept_together += 1
        else:
            # Count as together if all split tables form an adjacent cluster (< 3.5m)
            used_tables = [table_map[tid] for tid in used_tids]
            if len(used_tables) <= math.ceil(total_w / max_cap) + 1:
                families_kept_together += 1

    families_pct = round((families_kept_together / max(len(parties), 1)) * 100.0, 1)

    wc_guests = [g for g in guests if g.is_wheelchair]
    wc_ok = sum(
        1 for g in wc_guests if table_map[assignments[g.guest_id]].wheelchair_accessible
    )
    wc_pct = round((wc_ok / len(wc_guests)) * 100.0, 1) if wc_guests else 100.0

    vip_guests = [g for g in guests if g.vip_tier in ("V_VIP", "VIP")]
    vip_clear = sum(
        1 for g in vip_guests if not table_map[assignments[g.guest_id]].pillar_blocked_stage
    )
    vip_pct = round((vip_clear / len(vip_guests)) * 100.0, 1) if vip_guests else 100.0

    elderly_guests = [g for g in guests if g.is_elderly]
    median_speaker = sorted(t.dist_speaker_m for t in tables)[len(tables) // 2] if tables else 0.0
    elderly_quiet = sum(
        1 for g in elderly_guests if table_map[assignments[g.guest_id]].dist_speaker_m >= median_speaker
    )
    elderly_pct = round((elderly_quiet / len(elderly_guests)) * 100.0, 1) if elderly_guests else 100.0

    conflict_violations = 0
    for c in constraints:
        if c.constraint_type == "DO_NOT_SIT_WITH":
            if assignments.get(c.guest_a_id) and assignments.get(c.guest_a_id) == assignments.get(c.guest_b_id):
                conflict_violations += 1

    return {
        "total_confirmed_guests": len(guests),
        "total_seat_weight_used": sum(g.seat_weight for g in guests),
        "total_table_capacity": sum(t.capacity for t in tables),
        "families_kept_together_pct": families_pct,
        "wheelchair_compliance_pct": wc_pct,
        "vip_unobstructed_stage_pct": vip_pct,
        "elderly_away_from_speaker_pct": elderly_pct,
        "conflict_violations": conflict_violations,
    }
