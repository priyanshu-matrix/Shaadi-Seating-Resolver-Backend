"""Shared test fixtures for spatial, solver, and FastAPI MVC E2E tests."""

from collections.abc import Generator
import os
from pathlib import Path

# Isolate test suite from any local `.env` overrides (e.g. Postgres / live AWS / live Gemini)
os.environ["SHADI_DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SHADI_USE_AWS_S3"] = "false"
os.environ["SHADI_USE_AWS_DYNAMODB"] = "false"
os.environ["SHADI_USE_AWS_STEPFUNCTIONS"] = "false"
os.environ["SHADI_GEMINI_API_KEY"] = ""
os.environ["SHADI_REQUIRE_GEMINI_KEY"] = "false"

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database import Base, get_db
from app.main import create_app
from app.models.live_state import get_live_state_repo

get_settings.cache_clear()


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session per test."""
    db_file = tmp_path / "test_shadi.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    import app.models.entities  # noqa: F401

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    """FastAPI TestClient wired to isolated SQLite DB and fresh ShadiLiveState."""
    live_repo = get_live_state_repo()
    live_repo.clear()

    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    live_repo.clear()


@pytest.fixture()
def auth_token(client: TestClient) -> str:
    """Register a PLANNER user and return a valid Bearer JWT."""
    resp = client.post(
        "/v1/auth/register",
        json={
            "email": "planner@shadi.test",
            "password": "StrongPassword#2026",
            "full_name": "Default Planner",
            "role": "PLANNER",
        },
    )
    assert resp.status_code == 201
    return resp.json()["access_token"]


@pytest.fixture()
def auth_headers(auth_token: str) -> dict[str, str]:
    """Authorization headers for authenticated requests."""
    return {"Authorization": f"Bearer {auth_token}"}
