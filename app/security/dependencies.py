"""FastAPI security dependencies for Swagger Bearer UI and Role-Based Access Control (RBAC)."""

from collections.abc import Callable
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.security.jwt_handler import AuthError
from app.security.middleware import extract_bearer_or_apikey_claims


bearer_scheme = HTTPBearer(auto_error=False)


def get_current_claims(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    """Return validated auth claims populated by AuthenticationMiddleware (or validate directly)."""
    claims = getattr(request.state, "auth_claims", None)
    if claims is not None:
        return claims

    try:
        claims = extract_bearer_or_apikey_claims(
            auth_header=request.headers.get("authorization"),
            api_key_header=request.headers.get("x-api-key"),
        )
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    request.state.auth_claims = claims
    return claims


def require_roles(*allowed_roles: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Dependency factory enforcing that the authenticated user holds one of `allowed_roles`."""

    def _role_checker(claims: dict[str, Any] = Depends(get_current_claims)) -> dict[str, Any]:
        role = claims.get("role")
        if role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{role}' is not authorized for this action. Required: {list(allowed_roles)}.",
            )
        return claims

    return _role_checker
