"""Tests for JWT Authentication, ASGI Auth Middleware, RBAC, X-API-Key, and Live Gemini Key Tagging."""

import json

from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings


def test_middleware_blocks_unauthenticated_and_invalid_tokens(client: TestClient) -> None:
    # Public routes remain accessible
    assert client.get("/health").status_code == 200
    assert client.get("/openapi.json").status_code == 200

    # Protected routes reject unauthenticated callers with 401
    for method, path in [
        ("GET", "/v1/auth/me"),
        ("POST", "/v1/events"),
        ("GET", "/v1/events/evt-123"),
        ("POST", "/v1/events/evt-123/solve"),
        ("GET", "/v1/events/evt-123/seating-plans/active"),
    ]:
        resp = client.request(method, path)
        assert resp.status_code == 401
        assert resp.headers.get("www-authenticate") == "Bearer"

    # Tampered/malformed JWT is rejected by ASGI middleware
    bad_resp = client.get("/v1/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert bad_resp.status_code == 401

    # WebSocket without token closes with 1008
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/v1/ws/events/evt-123"):
            pass
    assert exc_info.value.code == 1008


def test_auth_register_login_me_and_rbac(client: TestClient) -> None:
    # Register a HOST user
    reg = client.post(
        "/v1/auth/register",
        json={
            "email": "Host@Shadi.test",
            "password": "HostPassword#1",
            "full_name": "Bride Father",
            "role": "HOST",
        },
    )
    assert reg.status_code == 201
    reg_body = reg.json()
    assert reg_body["token_type"] == "bearer"
    assert reg_body["user"]["email"] == "host@shadi.test"
    assert reg_body["user"]["role"] == "HOST"

    # Duplicate email -> 409 Conflict
    dup = client.post(
        "/v1/auth/register",
        json={
            "email": "host@shadi.test",
            "password": "HostPassword#1",
            "full_name": "Duplicate",
            "role": "HOST",
        },
    )
    assert dup.status_code == 409

    # Wrong password -> 401
    bad_login = client.post(
        "/v1/auth/login",
        json={"email": "host@shadi.test", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    # Valid login -> 200 + /v1/auth/me
    login = client.post(
        "/v1/auth/login",
        json={"email": "host@shadi.test", "password": "HostPassword#1"},
    )
    assert login.status_code == 200
    host_token = login.json()["access_token"]
    me = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {host_token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "host@shadi.test"

    # HOST creates an event without specifying host_user_id (auto-populated from JWT sub)
    ev = client.post(
        "/v1/events",
        headers={"Authorization": f"Bearer {host_token}"},
        json={
            "name": "RBAC Sangeet",
            "event_type": "SANGEET",
            "event_date": "2026-12-22T19:00:00Z",
        },
    )
    assert ev.status_code == 201
    event_id = ev.json()["event_id"]
    assert ev.json()["host_user_id"] == reg_body["user"]["user_id"]

    # Register CHECKIN_STAFF and verify RBAC boundaries
    staff_reg = client.post(
        "/v1/auth/register",
        json={
            "email": "gate@shadi.test",
            "password": "StaffPassword#1",
            "full_name": "Gate Staff",
            "role": "CHECKIN_STAFF",
        },
    )
    assert staff_reg.status_code == 201
    staff_headers = {"Authorization": f"Bearer {staff_reg.json()['access_token']}"}

    # Allowed read endpoints for CHECKIN_STAFF
    assert client.get(f"/v1/events/{event_id}", headers=staff_headers).status_code == 200
    assert client.get(f"/v1/events/{event_id}/guests", headers=staff_headers).status_code == 200

    # Forbidden write/admin endpoints for CHECKIN_STAFF -> 403
    assert (
        client.post(
            "/v1/events",
            headers=staff_headers,
            json={
                "name": "Unauthorized Event",
                "event_type": "HALDI",
                "event_date": "2026-12-22T10:00:00Z",
            },
        ).status_code
        == 403
    )
    assert client.post(f"/v1/events/{event_id}/solve", headers=staff_headers).status_code == 403


def test_service_api_key_authentication(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHADI_SERVICE_API_KEY", "internal-svc-secret-999")
    get_settings.cache_clear()
    try:
        # Wrong X-API-Key -> 401
        assert client.get("/v1/events/missing", headers={"X-API-Key": "wrong"}).status_code == 401
        # Valid X-API-Key passes middleware and reaches endpoint (404 because event doesn't exist)
        assert (
            client.get(
                "/v1/events/missing", headers={"X-API-Key": "internal-svc-secret-999"}
            ).status_code
            == 404
        )
    finally:
        monkeypatch.delenv("SHADI_SERVICE_API_KEY", raising=False)
        get_settings.cache_clear()


def test_gemini_api_key_header_and_strict_live_mode(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ev = client.post(
        "/v1/events",
        headers=auth_headers,
        json={
            "name": "Live Gemini Tagging Hall",
            "event_type": "WEDDING",
            "event_date": "2026-12-25T18:00:00Z",
        },
    ).json()
    eid = ev["event_id"]

    hall_poly = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [20.0, 0.0], [20.0, 16.0], [0.0, 16.0], [0.0, 0.0]]],
    }
    base_payload = {
        "hall_boundary": hall_poly,
        "detected_polygons": [
            {"poly_id": "POLY_01", "coordinates_m": [[7.0, 13.0], [13.0, 13.0], [13.0, 15.5], [7.0, 15.5]], "capacity": 8},
            {"poly_id": "POLY_02", "coordinates_m": [[3.0, 8.0], [4.8, 8.0], [4.8, 9.8], [3.0, 9.8]], "capacity": 8},
        ],
    }

    # 1. require_live_gemini=True without any Gemini key -> 400 Bad Request
    missing_key_resp = client.post(
        f"/v1/events/{eid}/scan/tag-bev",
        headers=auth_headers,
        json={**base_payload, "require_live_gemini": True},
    )
    assert missing_key_resp.status_code == 400
    assert "Gemini API key" in missing_key_resp.json()["detail"]

    # 2. Live Gemini call via X-Gemini-Api-Key header (mocking outbound HTTP call)
    captured_urls: list[str] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "polygons": [
                                                {"poly_id": "POLY_01", "semantic_type": "STAGE_MANDAP", "confidence": 0.98, "label": "Mandap"},
                                                {"poly_id": "POLY_02", "semantic_type": "TABLE_ROUND", "confidence": 0.95, "label": "T01"},
                                            ],
                                            "point_pois": [
                                                {"poi_type": "EXIT_DOOR", "y": 980.0, "x": 100.0, "confidence": 0.91, "label": "Main Exit"},
                                            ],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    class _FakeHttpxClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, json: dict):  # noqa: A002
            captured_urls.append(url)
            return _FakeResp()

    monkeypatch.setattr("app.engines.poi_tagger.httpx.Client", _FakeHttpxClient)

    live_resp = client.post(
        f"/v1/events/{eid}/scan/tag-bev",
        headers={**auth_headers, "X-Gemini-Api-Key": "AIzaFakeTestKey123"},
        json={**base_payload, "require_live_gemini": True},
    )
    assert live_resp.status_code == 200
    body = live_resp.json()
    assert body["tagging_source"] == "GEMINI_LIVE"
    assert body["degraded_fallback_used"] is False
    assert len(captured_urls) == 1
    assert "key=AIzaFakeTestKey123" in captured_urls[0]
