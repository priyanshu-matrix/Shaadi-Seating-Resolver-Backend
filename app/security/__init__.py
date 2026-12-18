"""Security layer: PBKDF2 password hashing, HS256 JWT tokens, ASGI middleware, and RBAC."""

from app.security.dependencies import bearer_scheme, get_current_claims, require_roles
from app.security.jwt_handler import (
    AuthError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.security.middleware import AuthenticationMiddleware, extract_bearer_or_apikey_claims

__all__ = [
    "AuthError",
    "hash_password",
    "verify_password",
    "create_access_token",
    "decode_access_token",
    "AuthenticationMiddleware",
    "extract_bearer_or_apikey_claims",
    "bearer_scheme",
    "get_current_claims",
    "require_roles",
]
