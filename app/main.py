"""FastAPI Application Factory for Shadi Seating Resolver (MVC Architecture)."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.database import init_db
from app.engines.seating_solver import InfeasibilityDiagnosticError
from app.routers import auth_router, events_router, rsvps_router, seating_router, ws_router
from app.security.middleware import AuthenticationMiddleware
from app.views.seating_views import InfeasibilityDiagnosticView


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize relational schema on startup."""
    init_db()
    yield


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description=(
            "Deterministic spatial floorplan analysis, single-shot Gemini Vision POI tagging, "
            "and OR-Tools CP-SAT Indian wedding seating optimizer."
        ),
        lifespan=lifespan,
    )

    # AuthenticationMiddleware runs inside CORSMiddleware so 401 responses also receive CORS headers
    app.add_middleware(AuthenticationMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(InfeasibilityDiagnosticError)
    async def handle_infeasibility(
        _request: Request, exc: InfeasibilityDiagnosticError
    ) -> JSONResponse:
        body = InfeasibilityDiagnosticView(
            reason=exc.reason,
            detail=exc.detail,
            required=exc.required,
            available=exc.available,
            conflicting_guest_ids=exc.conflicting_guest_ids,
            suggested_tables_to_clear=exc.suggested_tables_to_clear,
        )
        return JSONResponse(
            status_code=422,
            content=body.model_dump(),
        )

    @app.get("/health", tags=["Health"])
    def healthcheck() -> dict[str, str]:
        return {"status": "ok", "service": settings.app_name}

    app.include_router(auth_router, prefix=settings.api_prefix)
    app.include_router(events_router, prefix=settings.api_prefix)
    app.include_router(rsvps_router, prefix=settings.api_prefix)
    app.include_router(seating_router, prefix=settings.api_prefix)
    app.include_router(ws_router, prefix=settings.api_prefix)

    return app


app = create_app()
