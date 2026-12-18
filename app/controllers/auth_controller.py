"""Auth Controller: user registration, credential login, and profile resolution."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import User
from app.security.jwt_handler import create_access_token, hash_password, verify_password
from app.views.auth_views import AuthTokenView, LoginRequest, RegisterRequest, UserView


class AuthController:
    """Orchestrates user registration, password verification, and JWT issuance."""

    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _normalize_email(email: str) -> str:
        return email.strip().lower()

    def register(self, payload: RegisterRequest) -> AuthTokenView:
        """Create a new user account and issue a signed HS256 JWT token."""
        email = self._normalize_email(payload.email)
        existing = self.db.scalar(select(User).where(User.email == email))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"User with email '{email}' already exists.",
            )

        user = User(
            email=email,
            full_name=payload.full_name.strip(),
            password_hash=hash_password(payload.password),
            role=payload.role,
            is_active=True,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)

        token, expires_in = create_access_token(
            user_id=user.user_id, email=user.email, role=user.role
        )
        return AuthTokenView(
            access_token=token,
            expires_in_seconds=expires_in,
            user=UserView.model_validate(user),
        )

    def login(self, payload: LoginRequest) -> AuthTokenView:
        """Verify email + password and issue a signed HS256 JWT token."""
        email = self._normalize_email(payload.email)
        user = self.db.scalar(select(User).where(User.email == email))
        if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        token, expires_in = create_access_token(
            user_id=user.user_id, email=user.email, role=user.role
        )
        return AuthTokenView(
            access_token=token,
            expires_in_seconds=expires_in,
            user=UserView.model_validate(user),
        )

    def get_me(self, user_id: str) -> UserView:
        """Load the authenticated user profile."""
        user = self.db.get(User, user_id)
        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authenticated user account not found or inactive.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return UserView.model_validate(user)
