"""Pure ASGI authentication middleware enforcing JWT Bearer or X-API-Key on protected endpoints."""

import hmac
from typing import Any

from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.security.jwt_handler import AuthError, decode_access_token


PUBLIC_EXACT_PATHS = {
    "/health",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
    "/v1/auth/register",
    "/v1/auth/login",
}


def _headers_dict(scope: Scope) -> dict[str, str]:
    result: dict[str, str] = {}
    for k, v in scope.get("headers", []):
        result[k.decode("latin-1").lower()] = v.decode("latin-1")
    return result


def extract_bearer_or_apikey_claims(
    auth_header: str | None,
    api_key_header: str | None,
) -> dict[str, Any]:
    """
    Validate either `Authorization: Bearer <jwt>` or `X-API-Key: <service_key>`.
    Raises AuthError if credentials are missing or invalid.
    """
    if auth_header:
        parts = auth_header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AuthError("Invalid Authorization header format. Expected 'Bearer <token>'.")
        return decode_access_token(parts[1].strip())

    settings = get_settings()
    if api_key_header and settings.service_api_key:
        if hmac.compare_digest(api_key_header, settings.service_api_key):
            return {
                "sub": "service_api_key",
                "email": "service@internal",
                "role": "PLANNER",
            }
        raise AuthError("Invalid X-API-Key.")

    raise AuthError("Authentication required. Provide Authorization: Bearer <token> or X-API-Key.")


class AuthenticationMiddleware:
    """
    Pure ASGI middleware that secures all HTTP endpoints except public health/docs/auth routes.
    Attaches decoded claims to `scope["state"]["auth_claims"]` (`request.state.auth_claims`).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        path = scope.get("path", "/")

        if method == "OPTIONS" or path in PUBLIC_EXACT_PATHS:
            await self.app(scope, receive, send)
            return

        headers = _headers_dict(scope)
        try:
            claims = extract_bearer_or_apikey_claims(
                auth_header=headers.get("authorization"),
                api_key_header=headers.get("x-api-key"),
            )
        except AuthError as exc:
            resp = JSONResponse(
                status_code=401,
                content={"detail": str(exc)},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        scope.setdefault("state", {})["auth_claims"] = claims
        await self.app(scope, receive, send)
