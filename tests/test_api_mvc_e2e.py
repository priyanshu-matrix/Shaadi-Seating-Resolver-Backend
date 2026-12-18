"""End-to-end MVC FastAPI TestClient verification of all Section 7 REST & WebSocket endpoints."""

from fastapi.testclient import TestClient


def test_full_shadi_mvc_lifecycle_and_websocket(
    client: TestClient, auth_headers: dict[str, str], auth_token: str
) -> None:
    # 1. Create Event
    ev_resp = client.post(
        "/v1/events",
        headers=auth_headers,
        json={
            "host_user_id": "host_001",
            "name": "Meera & Aarav Reception",
            "event_type": "RECEPTION",
            "event_date": "2026-12-20T19:00:00Z",
        },
    )
    assert ev_resp.status_code == 201
    event_id = ev_resp.json()["event_id"]
    assert ev_resp.json()["floorplan_status"] == "PENDING_SCAN"

    # 2. Request Presigned S3 Upload URL
    presign_resp = client.post(
        f"/v1/events/{event_id}/scan/upload-url",
        headers=auth_headers,
        json={
            "filename": "grand_ballroom.mp4",
            "content_type": "video/mp4",
            "media_kind": "WALKTHROUGH_VIDEO",
            "scale_anchor": {"anchor_type": "ARUCO_MARKER", "reference_meters": 0.20, "reference_pixels": 10.0},
        },
    )
    assert presign_resp.status_code == 200
    assert presign_resp.json()["floorplan_status"] == "SCANNING"
    assert "upload_url" in presign_resp.json()

    # 3. Single-Shot BEV Tagging & Vectorization (mock Gemini response with 1 low-confidence POI)
    hall_poly = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [20.0, 0.0], [20.0, 16.0], [0.0, 16.0], [0.0, 0.0]]],
    }
    tag_resp = client.post(
        f"/v1/events/{event_id}/scan/tag-bev",
        headers=auth_headers,
        json={
            "hall_boundary": hall_poly,
            "detected_polygons": [
                {"poly_id": "POLY_01", "coordinates_m": [[7.0, 13.0], [13.0, 13.0], [13.0, 15.5], [7.0, 15.5]], "capacity": 8},
                {"poly_id": "POLY_02", "coordinates_m": [[17.5, 4.0], [19.5, 4.0], [19.5, 11.0], [17.5, 11.0]], "capacity": 8},
                {"poly_id": "POLY_03", "coordinates_m": [[3.0, 8.0], [4.8, 8.0], [4.8, 9.8], [3.0, 9.8]], "capacity": 8},
                {"poly_id": "POLY_04", "coordinates_m": [[6.5, 8.0], [8.3, 8.0], [8.3, 9.8], [6.5, 9.8]], "capacity": 8},
                {"poly_id": "POLY_05", "coordinates_m": [[11.0, 4.0], [12.8, 4.0], [12.8, 5.8], [11.0, 5.8]], "capacity": 8},
            ],
            "mock_gemini_response": {
                "polygons": [
                    {"poly_id": "POLY_01", "semantic_type": "STAGE_MANDAP", "confidence": 0.96, "label": "Main Mandap"},
                    {"poly_id": "POLY_02", "semantic_type": "BUFFET_COUNTER", "confidence": 0.94, "label": "Chaat & Buffet"},
                    {"poly_id": "POLY_03", "semantic_type": "TABLE_ROUND", "confidence": 0.95, "label": "T01"},
                    {"poly_id": "POLY_04", "semantic_type": "TABLE_ROUND", "confidence": 0.95, "label": "T02"},
                    {"poly_id": "POLY_05", "semantic_type": "TABLE_ROUND", "confidence": 0.93, "label": "T03"},
                ],
                "point_pois": [
                    {"poi_type": "WHEELCHAIR_RAMP", "y": 500.0, "x": 15.0, "confidence": 0.90, "label": "West Ramp"},
                    {"poi_type": "EXIT_DOOR", "y": 985.0, "x": 150.0, "confidence": 0.88, "label": "South Exit"},
                    {"poi_type": "WASHROOM_ENTRY", "y": 950.0, "x": 450.0, "confidence": 0.85, "label": "Washrooms"},
                    {"poi_type": "DJ_SPEAKER", "y": 100.0, "x": 700.0, "confidence": 0.55, "label": "Uncertain Speaker"},
                ],
            },
        },
    )
    assert tag_resp.status_code == 200
    fp_data = tag_resp.json()
    assert fp_data["floorplan_status"] == "AWAITING_HITL"
    assert fp_data["tagging_source"] == "MOCK_OVERRIDE"
    assert fp_data["degraded_fallback_used"] is False
    needs_review_flags = [
        f["properties"]["needs_review"]
        for f in fp_data["features"]
        if f["properties"].get("zone_type") == "DJ_SPEAKER"
    ]
    assert needs_review_flags == [True]

    # Verify EXIT_DOOR was snapped cleanly onto hall perimeter (y == 0.0)
    exit_feats = [
        f for f in fp_data["features"] if f["properties"].get("zone_type") == "EXIT_DOOR"
    ]
    assert len(exit_feats) == 1
    assert abs(exit_feats[0]["geometry"]["coordinates"][1] - 0.0) < 1e-4

    # 4. HITL Approve Floorplan (triggers Pipeline B + resumes Step Functions token)
    approve_resp = client.post(
        f"/v1/events/{event_id}/floorplan/approve",
        headers=auth_headers,
        json={"step_functions_task_token": "tok_hitl_12345"},
    )
    assert approve_resp.status_code == 200
    approve_json = approve_resp.json()
    assert approve_json["floorplan_status"] == "APPROVED"
    assert approve_json["step_functions_resumed"] is True
    assert approve_json["tables_evaluated"] == 3
    assert approve_json["wheelchair_accessible_tables"] >= 2

    # GET /floorplan reflects APPROVED status
    get_fp = client.get(f"/v1/events/{event_id}/floorplan", headers=auth_headers)
    assert get_fp.status_code == 200
    assert get_fp.json()["floorplan_status"] == "APPROVED"

    # 5. Bulk RSVP Import with Idempotency-Key
    rsvp_payload = {
        "parties": [
            {"party_key": "fam_kapoor", "family_name": "Kapoor Family", "side": "BRIDE", "vip_tier": "V_VIP"},
            {"party_key": "fam_verma", "family_name": "Verma Family", "side": "GROOM", "vip_tier": "STANDARD"},
        ],
        "guests": [
            {"guest_key": "g1", "party_key": "fam_kapoor", "full_name": "Dada Kapoor", "is_wheelchair": True, "is_elderly": True},
            {"guest_key": "g2", "party_key": "fam_kapoor", "full_name": "Meera Kapoor", "is_wheelchair": False},
            {"guest_key": "g3", "party_key": "fam_kapoor", "full_name": "Rohan Kapoor", "is_wheelchair": False},
            {"guest_key": "g4", "party_key": "fam_verma", "full_name": "Vikram Verma", "is_wheelchair": False},
            {"guest_key": "g5", "party_key": "fam_verma", "full_name": "Ananya Verma", "is_elderly": True},
        ],
        "constraints": [
            {"guest_a_key": "g2", "guest_b_key": "g4", "constraint_type": "DO_NOT_SIT_WITH", "weight": 100},
        ],
    }
    rsvp1 = client.post(
        f"/v1/events/{event_id}/rsvps/bulk",
        json=rsvp_payload,
        headers={**auth_headers, "Idempotency-Key": "batch-001"},
    )
    assert rsvp1.status_code == 201
    assert rsvp1.json()["guests_created"] == 5
    assert rsvp1.json()["idempotent_replay"] is False
    guest_id_map = rsvp1.json()["guest_id_map"]

    # Replay same Idempotency-Key -> zero duplicate inserts
    rsvp2 = client.post(
        f"/v1/events/{event_id}/rsvps/bulk",
        json=rsvp_payload,
        headers={**auth_headers, "Idempotency-Key": "batch-001"},
    )
    assert rsvp2.status_code == 201
    assert rsvp2.json()["idempotent_replay"] is True
    assert len(client.get(f"/v1/events/{event_id}/guests", headers=auth_headers).json()) == 5

    # 6. Solve Seating + Verify WebSocket Live Broadcast
    with client.websocket_connect(f"/v1/ws/events/{event_id}?token={auth_token}") as ws:
        solve_resp = client.post(
            f"/v1/events/{event_id}/solve", headers=auth_headers, json={"mode": "FULL"}
        )
        assert solve_resp.status_code == 200
        plan = solve_resp.json()
        assert plan["status"] == "OPTIMAL"
        assert plan["explainability"]["wheelchair_compliance_pct"] == 100.0
        assert plan["explainability"]["conflict_violations"] == 0

        ws_msg = ws.receive_json()
        assert ws_msg["type"] == "SEATING_PLAN_SOLVED"
        assert ws_msg["payload"]["plan_id"] == plan["plan_id"]

    # Verify active seating plan retrieval
    active_resp = client.get(f"/v1/events/{event_id}/seating-plans/active", headers=auth_headers)
    assert active_resp.status_code == 200
    assert active_resp.json()["plan_id"] == plan["plan_id"]

    # 7. QR Check-in + Fast-Path Walk-In (< 2s without displacing seated guests)
    g1_id = guest_id_map["g1"]
    checkin_resp = client.post(
        f"/v1/events/{event_id}/check-in", headers=auth_headers, json={"guest_id": g1_id}
    )
    assert checkin_resp.status_code == 200
    g1_original_table = checkin_resp.json()["assigned_table_id"]
    assert g1_original_table is not None

    walkin_resp = client.post(
        f"/v1/events/{event_id}/walk-in",
        headers=auth_headers,
        json={"full_name": "Uncle Sharma Walk-In", "side": "MUTUAL"},
    )
    assert walkin_resp.status_code == 200
    walkin_data = walkin_resp.json()
    assert walkin_data["displaced_guests"] == 0
    assert walkin_data["solver_time_ms"] < 2000

    # Verify g1 stayed at the exact same table in the updated active plan
    updated_active = client.get(
        f"/v1/events/{event_id}/seating-plans/active", headers=auth_headers
    ).json()
    g1_new_table = next(
        t["table_id"]
        for t in updated_active["tables"]
        for g in t["guests"]
        if g["guest_id"] == g1_id
    )
    assert g1_new_table == g1_original_table


def test_solve_returns_422_on_infeasible_rsvps(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    ev = client.post(
        "/v1/events",
        headers=auth_headers,
        json={
            "host_user_id": "host_422",
            "name": "Overflow Sangeet",
            "event_type": "SANGEET",
            "event_date": "2026-12-21T19:00:00Z",
        },
    ).json()
    eid = ev["event_id"]

    client.post(
        f"/v1/events/{eid}/floorplan/approve",
        headers=auth_headers,
        json={
            "hall_boundary": {
                "type": "Polygon",
                "coordinates": [[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]],
            },
            "zones": [{"zone_type": "EXIT_DOOR", "geom": {"type": "Point", "coordinates": [0.0, 5.0]}}],
            "tables": [
                {
                    "table_code": "T01",
                    "capacity": 4,
                    "geom": {"type": "Polygon", "coordinates": [[[4.0, 4.0], [5.5, 4.0], [5.5, 5.5], [4.0, 5.5], [4.0, 4.0]]]},
                }
            ],
        },
    )

    client.post(
        f"/v1/events/{eid}/rsvps/bulk",
        headers=auth_headers,
        json={
            "guests": [
                {"guest_key": f"k{i}", "full_name": f"Guest {i}"} for i in range(6)
            ]
        },
    )

    resp = client.post(
        f"/v1/events/{eid}/solve", headers=auth_headers, json={"mode": "FULL"}
    )
    assert resp.status_code == 422
    err = resp.json()
    assert err["reason"] == "TOTAL_CAPACITY_EXCEEDED"
    assert err["required"] == 6
    assert err["available"] == 4
