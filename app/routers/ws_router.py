"""WebSocket endpoint for real-time floorplan, solver, and QR check-in updates."""

from uuid import uuid4

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status

from app.integrations.aws_gateways import ws_manager
from app.models.live_state import ShadiLiveStateRepository, get_live_state_repo
from app.security.jwt_handler import AuthError
from app.security.middleware import extract_bearer_or_apikey_claims


router = APIRouter(tags=["WebSocket Live Updates"])


@router.websocket("/ws/events/{event_id}")
async def event_live_updates(
    websocket: WebSocket,
    event_id: str,
    token: str | None = Query(default=None),
    live_state: ShadiLiveStateRepository = Depends(get_live_state_repo),
) -> None:
    """Subscribe to real-time updates for an event (authenticated via ?token=<jwt>, Bearer header, or X-API-Key)."""
    auth_header = websocket.headers.get("authorization")
    if not auth_header and token:
        auth_header = f"Bearer {token}"

    try:
        extract_bearer_or_apikey_claims(
            auth_header=auth_header,
            api_key_header=websocket.headers.get("x-api-key"),
        )
    except AuthError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    conn_id = str(uuid4())
    await ws_manager.connect(event_id, conn_id, websocket)
    live_state.register_ws_connection(event_id, conn_id)
    try:
        while True:
            # Keep socket alive; echo ping/ack if client sends control text
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "PONG", "event_id": event_id})
    except WebSocketDisconnect:
        ws_manager.disconnect(event_id, conn_id)
        live_state.remove_ws_connection(event_id, conn_id)
