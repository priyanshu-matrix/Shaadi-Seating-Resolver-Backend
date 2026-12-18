"""Authentication REST endpoints: register, login, and current user profile."""

from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.controllers.auth_controller import AuthController
from app.database import get_db
from app.security.dependencies import get_current_claims
from app.views.auth_views import AuthTokenView, LoginRequest, RegisterRequest, UserView


router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/register", response_model=AuthTokenView, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> AuthTokenView:
    """Register a new HOST, PLANNER, or CHECKIN_STAFF user and return a JWT access token."""
    return AuthController(db).register(payload)


@router.post("/login", response_model=AuthTokenView)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthTokenView:
    """Authenticate with email and password and return a JWT access token."""
    return AuthController(db).login(payload)


@router.get("/me", response_model=UserView)
def get_me(
    claims: dict[str, Any] = Depends(get_current_claims),
    db: Session = Depends(get_db),
) -> UserView:
    """Return profile of the currently authenticated user."""
    return AuthController(db).get_me(claims["sub"])
