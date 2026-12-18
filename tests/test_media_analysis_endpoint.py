"""Tests for POST /v1/events/{id}/scan/analyze-media, DB chair_positions persistence, and seat_xy output."""

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.engines.perception.depth_bev import BEVObject
from app.engines.perception.detector import Detection
from app.engines.perception.layout_builder import build_layout
from app.engines.perception.pipeline import MediaAnalysisResult


def test_analyze_media_persists_chair_positions_and_seat_xy(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ev = client.post(
        "/v1/events",
        headers=auth_headers,
        json={
            "name": "Perception Integrated Wedding",
            "event_type": "RECEPTION",
            "event_date": "2026-12-28T19:00:00Z",
        },
    ).json()
    eid = ev["event_id"]

    # Build a realistic BEV layout via the real layout_builder
    bev_objs = [
        BEVObject(Detection("dining table", 60, 0.90, (0, 0, 10, 10)), x_m=4.0, z_m=5.0, w_m=1.6, h_m=1.6),
        BEVObject(Detection("chair", 56, 0.85, (0, 0, 5, 5)), x_m=3.1, z_m=5.0, w_m=0.5, h_m=0.5),
        BEVObject(Detection("chair", 56, 0.84, (0, 0, 5, 5)), x_m=4.0, z_m=5.9, w_m=0.5, h_m=0.5),
        BEVObject(Detection("chair", 56, 0.82, (0, 0, 5, 5)), x_m=4.9, z_m=5.0, w_m=0.5, h_m=0.5),
        BEVObject(Detection("chair", 56, 0.81, (0, 0, 5, 5)), x_m=4.0, z_m=4.1, w_m=0.5, h_m=0.5),
    ]
    layout = build_layout(
        bev_objs,
        hall_override={
            "type": "Polygon",
            "coordinates": [[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]],
        },
    )

    def _fake_analyze(media_path: Path, **_kwargs) -> MediaAnalysisResult:
        assert media_path.exists()
        return MediaAnalysisResult(
            media_kind="PHOTO",
            view_mode="overhead",
            view_ratio=0.05,
            scale_m_per_px=0.012,
            yolo_counts={"chair": 4, "dining table": 1},
            bytetrack_unique_counts=None,
            chairs_detected=4,
            tables_detected=1,
            layout=layout,
        )

    monkeypatch.setattr("app.engines.perception.pipeline.analyze_media_file", _fake_analyze)

    # 1. Unsupported extension -> 400
    bad_resp = client.post(
        f"/v1/events/{eid}/scan/analyze-media",
        headers=auth_headers,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_resp.status_code == 400

    # 2. Valid photo upload with auto_approve=true
    resp = client.post(
        f"/v1/events/{eid}/scan/analyze-media?auto_approve=true",
        headers=auth_headers,
        files={"file": ("hall.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["floorplan_status"] == "APPROVED"
    assert body["view_mode"] == "overhead"
    assert body["chairs_detected"] == 4
    assert body["tables_detected"] == 1

    table_feat = next(
        f for f in body["floorplan"]["features"] if f["properties"].get("feature_kind") == "TABLE"
    )
    assert table_feat["properties"]["capacity"] == 4
    assert len(table_feat["properties"]["chair_positions"]) == 4

    # 3. Import RSVPs & Solve -> verify seat_xy matches persisted chair_positions
    client.post(
        f"/v1/events/{eid}/rsvps/bulk",
        headers=auth_headers,
        json={
            "parties": [{"party_key": "p1", "family_name": "Kapoor", "side": "BRIDE", "vip_tier": "V_VIP"}],
            "guests": [
                {"guest_key": "g1", "party_key": "p1", "full_name": "Aarav Kapoor"},
                {"guest_key": "g2", "party_key": "p1", "full_name": "Meera Kapoor"},
            ],
        },
    )

    solve_resp = client.post(f"/v1/events/{eid}/solve", headers=auth_headers, json={"mode": "FULL"})
    assert solve_resp.status_code == 200
    plan = solve_resp.json()
    tbl = plan["tables"][0]
    assert len(tbl["chair_positions"]) == 4
    for g in tbl["guests"]:
        assert g["seat_xy"] == tbl["chair_positions"][g["seat_index"] - 1]


def test_analyze_media_auth_and_rbac(client: TestClient) -> None:
    # Unauthenticated -> 401
    assert (
        client.post(
            "/v1/events/evt-1/scan/analyze-media",
            files={"file": ("hall.png", b"data", "image/png")},
        ).status_code
        == 401
    )

    # CHECKIN_STAFF -> 403
    staff_token = client.post(
        "/v1/auth/register",
        json={
            "email": "staff_media@shadi.test",
            "password": "StaffPassword#1",
            "full_name": "Gate Staff",
            "role": "CHECKIN_STAFF",
        },
    ).json()["access_token"]

    assert (
        client.post(
            "/v1/events/evt-1/scan/analyze-media",
            headers={"Authorization": f"Bearer {staff_token}"},
            files={"file": ("hall.png", b"data", "image/png")},
        ).status_code
        == 403
    )
