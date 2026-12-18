"""FastAPI routers package."""

from app.routers.auth_router import router as auth_router
from app.routers.events_router import router as events_router
from app.routers.rsvps_router import router as rsvps_router
from app.routers.seating_router import router as seating_router
from app.routers.ws_router import router as ws_router

__all__ = [
    "auth_router",
    "events_router",
    "rsvps_router",
    "seating_router",
    "ws_router",
]
