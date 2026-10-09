"""Typed, environment-based application settings."""

from __future__ import annotations

from functools import lru_cache
import logging
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[3]


class MissingDatabaseUrlError(RuntimeError):
    """Raised when a database operation is requested without configuration."""


class Settings(BaseSettings):
    """M1 application settings loaded from environment variables or ``.env``."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    input_folder: Path = Field(
        default=Path("data/inbox"), validation_alias="INPUT_FOLDER"
    )
    archive_folder: Path = Field(
        default=Path("data/archive"), validation_alias="ARCHIVE_FOLDER"
    )
    rejected_folder: Path = Field(
        default=Path("data/rejected"), validation_alias="REJECTED_FOLDER"
    )
    log_folder: Path = Field(default=Path("logs"), validation_alias="LOG_FOLDER")

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in logging.getLevelNamesMapping():
            raise ValueError("LOG_LEVEL must be a valid Python logging level")
        return normalized

    @field_validator(
        "input_folder", "archive_folder", "rejected_folder", "log_folder", mode="after"
    )
    @classmethod
    def resolve_project_path(cls, value: Path) -> Path:
        if value.is_absolute():
            return value.resolve()
        return (PROJECT_ROOT / value).resolve()

    def require_database_url(self) -> str:
        """Return the configured URL without exposing it in object representations."""
        if self.database_url is None:
            raise MissingDatabaseUrlError(
                "DATABASE_URL is required for database operations but is not configured."
            )
        value = self.database_url.get_secret_value().strip()
        if not value:
            raise MissingDatabaseUrlError(
                "DATABASE_URL is required for database operations but is empty."
            )
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and cache process-wide settings."""
    return Settings()
