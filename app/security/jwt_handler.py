"""Standard-library PBKDF2-HMAC-SHA256 password hashing and RFC 7519 HS256 JWT handling."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from uuid import uuid4

from app.config import get_settings


PBKDF2_ITERATIONS = 260_000


class AuthError(Exception):
    """Raised when JWT decoding, signature verification, or expiration fails."""


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a 16-byte random salt."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iters_str, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iters_str)
    except ValueError:
        return False

    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    )
    return hmac.compare_digest(dk.hex(), expected_hex)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def create_access_token(
    user_id: str,
    email: str,
    role: str,
    expires_minutes: int | None = None,
) -> tuple[str, int]:
    """Create a signed HS256 JWT token and return (token, expires_in_seconds)."""
    settings = get_settings()
    ttl_minutes = expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes
    expires_in = ttl_minutes * 60
    now = int(time.time())

    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "iat": now,
        "exp": now + expires_in,
        "jti": str(uuid4()),
    }

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    sig = hmac.new(
        settings.jwt_secret_key.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{header_b64}.{payload_b64}.{sig_b64}", expires_in


def decode_access_token(token: str) -> dict[str, Any]:
    """Verify HS256 signature and expiration of a JWT token, returning its claims."""
    settings = get_settings()
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("Malformed JWT token.")

    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        settings.jwt_secret_key.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()

    try:
        actual_sig = _b64url_decode(sig_b64)
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise AuthError("Invalid JWT encoding.") from exc

    if header.get("alg") != "HS256":
        raise AuthError("Unsupported JWT algorithm.")

    if not hmac.compare_digest(actual_sig, expected_sig):
        raise AuthError("Invalid JWT signature.")

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(time.time()) >= int(exp):
        raise AuthError("JWT token has expired.")

    if not payload.get("sub") or not payload.get("role"):
        raise AuthError("JWT missing required claims.")

    return payload
