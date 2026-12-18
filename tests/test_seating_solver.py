"""Unit tests for Pipeline C OR-Tools CP-SAT Seating Solver & IIS Diagnostics."""

import math
import pytest

from app.engines.seating_solver import (
    InfeasibilityDiagnosticError,
    SolverConstraint,
    SolverGuest,
    SolverTable,
    solve_seating_cpsat,
)


def _sample_tables() -> list[SolverTable]:
    # 6 tables of capacity 8 = 48 seats; T01 & T02 adjacent (2.5m apart), T05 & T06 near exit/quiet
    return [
        SolverTable("t1", "T01", 8, 5.0, 10.0, True, False, 3.0, 12.0, 9.0, 10.0, 8.0, 0.1),
        SolverTable("t2", "T02", 8, 7.5, 10.0, True, False, 3.5, 10.0, 11.0, 11.0, 6.0, 0.1),
        SolverTable("t3", "T03", 8, 12.0, 10.0, False, True, 4.0, 8.0, 13.0, 12.0, 2.0, 0.2),
        SolverTable("t4", "T04", 8, 5.0, 4.0, False, False, 10.0, 11.0, 4.0, 4.0, 14.0, 0.1),
        SolverTable("t5", "T05", 8, 10.0, 4.0, True, False, 11.0, 7.0, 2.0, 2.0, 18.0, 0.05),
        SolverTable("t6", "T06", 8, 15.0, 4.0, False, False, 12.0, 4.0, 3.0, 3.0, 16.0, 0.3),
    ]


def test_cpsat_determinism_family_cohesion_wheelchair_elderly_vip_and_conflicts() -> None:
    tables = _sample_tables()
    guests: list[SolverGuest] = []

    # 1. Oversized 14-member Indian joint family on Bride side (exceeds 8-seat table -> must split onto adjacent tables < 3.5m)
    for i in range(14):
        guests.append(
            SolverGuest(
                guest_id=f"joint_{i:02d}",
                full_name=f"Sharma Member {i}",
                party_id="p_sharma_joint",
                side="BRIDE",
                vip_tier="V_VIP" if i < 2 else "STANDARD",
                is_wheelchair=(i == 0),  # consumes 2 seat slots -> total party weight = 15
                is_elderly=False,
                needs_highchair=False,
            )
        )

    # 2. Elderly Groom-side couple (should prefer quiet table far from DJ speaker, e.g. T05/T06)
    for i in range(2):
        guests.append(
            SolverGuest(
                guest_id=f"elder_{i}",
                full_name=f"Dadi {i}",
                party_id="p_kapoor_elder",
                side="GROOM",
                vip_tier="STANDARD",
                is_wheelchair=False,
                is_elderly=True,
                needs_highchair=False,
            )
        )

    # 3. Conflict pair who MUST NOT sit at the same table
    guests.append(
        SolverGuest("rival_a", "Rival A", "p_rival_a", "GROOM", "STANDARD", False, False, False)
    )
    guests.append(
        SolverGuest("rival_b", "Rival B", "p_rival_b", "GROOM", "STANDARD", False, False, False)
    )

    constraints = [
        SolverConstraint("rival_a", "rival_b", "DO_NOT_SIT_WITH", 100),
    ]

    res1 = solve_seating_cpsat(guests, tables, constraints, seed=42)
    res2 = solve_seating_cpsat(guests, tables, constraints, seed=42)

    # Determinism check
    assert res1.assignments == res2.assignments
    assert res1.seat_indices == res2.seat_indices
    assert res1.objective_score == res2.objective_score

    # Wheelchair guest at accessible table & seat weight = 2 respected
    wc_table_id = res1.assignments["joint_00"]
    table_map = {t.table_id: t for t in tables}
    assert table_map[wc_table_id].wheelchair_accessible is True

    # Conflict respected
    assert res1.assignments["rival_a"] != res1.assignments["rival_b"]
    assert res1.explainability["conflict_violations"] == 0
    assert res1.explainability["wheelchair_compliance_pct"] == 100.0

    # Oversized joint family split across exactly 2 adjacent tables (< 3.5m apart)
    joint_tables = {res1.assignments[f"joint_{i:02d}"] for i in range(14)}
    assert len(joint_tables) == 2
    t_pair = [table_map[tid] for tid in joint_tables]
    dist = math.hypot(t_pair[0].centroid_x - t_pair[1].centroid_x, t_pair[0].centroid_y - t_pair[1].centroid_y)
    assert dist < 3.5

    # V_VIP guests placed at unobstructed stage tables
    assert table_map[res1.assignments["joint_00"]].pillar_blocked_stage is False
    assert table_map[res1.assignments["joint_01"]].pillar_blocked_stage is False

    # Elderly guests placed at high dist_speaker_m (>= 14m, away from T03 speaker)
    for idx in range(2):
        assert table_map[res1.assignments[f"elder_{idx}"]].dist_speaker_m >= 14.0


def test_cpsat_infeasibility_iis_diagnostics() -> None:
    tables = [
        SolverTable("t1", "T01", 4, 0.0, 0.0, True, False, 3.0, 5.0, 4.0, 4.0, 10.0, 0.0),
        SolverTable("t2", "T02", 4, 4.0, 0.0, False, False, 4.0, 5.0, 3.0, 4.0, 10.0, 0.0),
    ]

    # 3 wheelchair guests = 6 seat weight > 4 accessible capacity
    wc_guests = [
        SolverGuest(f"wc_{i}", f"WC {i}", f"p_{i}", "BRIDE", "STANDARD", True, False, False)
        for i in range(3)
    ]
    with pytest.raises(InfeasibilityDiagnosticError) as exc_wc:
        solve_seating_cpsat(wc_guests, tables, [])
    assert exc_wc.value.reason == "WHEELCHAIR_CAPACITY_EXCEEDED"
    assert exc_wc.value.required == 6
    assert exc_wc.value.available == 4
    assert "T02" in exc_wc.value.suggested_tables_to_clear

    # Total capacity exceeded (9 guests for 8 total seats)
    too_many = [
        SolverGuest(f"g_{i}", f"Guest {i}", f"p_{i}", "MUTUAL", "STANDARD", False, False, False)
        for i in range(9)
    ]
    with pytest.raises(InfeasibilityDiagnosticError) as exc_cap:
        solve_seating_cpsat(too_many, tables, [])
    assert exc_cap.value.reason == "TOTAL_CAPACITY_EXCEEDED"
    assert exc_cap.value.required == 9
    assert exc_cap.value.available == 8

    # Impossible MUST_SIT_WITH + DO_NOT_SIT_WITH contradiction
    contradict = [
        SolverGuest("a", "A", "p1", "BRIDE", "STANDARD", False, False, False),
        SolverGuest("b", "B", "p1", "BRIDE", "STANDARD", False, False, False),
    ]
    with pytest.raises(InfeasibilityDiagnosticError) as exc_con:
        solve_seating_cpsat(
            contradict,
            tables,
            [
                SolverConstraint("a", "b", "MUST_SIT_WITH"),
                SolverConstraint("a", "b", "DO_NOT_SIT_WITH"),
            ],
        )
    assert exc_con.value.reason in (
        "CONFLICT_CONSTRAINT_UNSATISFIABLE",
        "MUST_SIT_WITH_UNSATISFIABLE",
    )
    assert set(exc_con.value.conflicting_guest_ids) == {"a", "b"}
