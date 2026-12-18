"""Pydantic v2 Views for User Registration, Login, and JWT Bearer Token responses."""

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


UserRole = Literal["HOST", "PLANNER", "CHECKIN_STAFF"]


class RegisterRequest(BaseModel):
    """Request payload for POST /v1/auth/register."""

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=1, max_length=255)
    role: UserRole = "PLANNER"


class LoginRequest(BaseModel):
    """Request payload for POST /v1/auth/login."""

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class UserView(BaseModel):
    """Serialized user profile view (never exposes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    user_id: str
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime


class AuthTokenView(BaseModel):
    """JWT Bearer access token payload returned by /register and /login."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in_seconds: int
    user: UserView
