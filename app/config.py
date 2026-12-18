"""Application configuration using Pydantic Settings."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for local execution and AWS deployment."""

    model_config = SettingsConfigDict(
        env_prefix="SHADI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Shadi Seating Resolver"
    api_prefix: str = "/v1"
    debug: bool = False

    # Database: SQLite locally by default; override with postgresql+psycopg://... for Aurora PostGIS
    database_url: str = "sqlite:///./shadi_resolver.db"

    # Gemini Vision API (Single-Shot POI Tagging)
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_seconds: float = 15.0
    require_gemini_key: bool = False

    # Authentication & Middleware Security
    jwt_secret_key: str = "shadi-dev-secret-change-in-production-min-32-chars"
    jwt_expire_minutes: int = 480
    service_api_key: str | None = None

    # AWS Integration Flags (local mocks used when disabled)
    use_aws_s3: bool = False
    use_aws_dynamodb: bool = False
    use_aws_stepfunctions: bool = False
    aws_region: str = "ap-south-1"
    s3_venues_bucket: str = "shadi-venues"
    dynamodb_table_name: str = "ShadiLiveState"

    # Spatial & Solver Parameters (Architecture.md §3-5)
    grid_resolution_m: float = 0.25
    wheelchair_erosion_m: float = 0.60
    adjacent_table_threshold_m: float = 3.5
    solver_seed: int = 42
    solver_max_time_seconds: float = 25.0
    walkin_solver_max_time_seconds: float = 1.8
    default_walkin_buffer_pct: float = 0.05

    # Perception Engine (YOLO11x + SAHI + Depth Anything V2 + ByteTrack)
    perception_models_dir: str = "demo_visualizer/models"
    perception_default_conf: float = 0.25


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
