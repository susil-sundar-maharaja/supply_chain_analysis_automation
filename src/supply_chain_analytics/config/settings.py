"""Typed, environment-based application settings."""

from __future__ import annotations

from functools import lru_cache
import logging
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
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

    application_backend: Literal["postgresql", "sqlite"] = Field(
        default="sqlite", validation_alias="SCA_BACKEND"
    )
    sqlite_path: Path = Field(default=Path.home() / "SupplyChainAnalytics" / "database" / "application.sqlite", validation_alias="SCA_SQLITE_PATH")
    sqlite_root: Path = Field(default=Path.home() / "SupplyChainAnalytics" / "database", validation_alias="SCA_SQLITE_ROOT")
    sqlite_scratch_root: Path = Field(default=Path.home() / "SupplyChainAnalyticsScratch", validation_alias="SCA_SQLITE_SCRATCH_ROOT")
    sqlite_journal_mode: Literal["WAL", "DELETE"] = Field(default="WAL", validation_alias="SCA_SQLITE_JOURNAL_MODE")

    @field_validator("sqlite_path", "sqlite_root", "sqlite_scratch_root")
    @classmethod
    def validate_sqlite_path(cls, value: Path | None) -> Path | None:
        if value is not None and (not value.is_absolute() or ".." in value.parts):
            raise ValueError("SQLite storage paths must be absolute without traversal")
        return value

    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    automatic_ai_generation: bool = Field(
        default=False, validation_alias="AUTOMATIC_AI_GENERATION"
    )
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
    max_input_file_size_bytes: int = Field(
        default=524_288_000, gt=0, validation_alias="MAX_INPUT_FILE_SIZE_BYTES"
    )
    file_stability_interval_seconds: float = Field(
        default=2.0, gt=0, validation_alias="FILE_STABILITY_INTERVAL_SECONDS"
    )
    file_stability_required_checks: int = Field(
        default=3, ge=2, validation_alias="FILE_STABILITY_REQUIRED_CHECKS"
    )
    file_stability_timeout_seconds: float = Field(
        default=300.0, gt=0, validation_alias="FILE_STABILITY_TIMEOUT_SECONDS"
    )
    folder_watcher_use_polling: bool = Field(
        default=False, validation_alias="FOLDER_WATCHER_USE_POLLING"
    )
    folder_watcher_poll_interval_seconds: float = Field(
        default=2.0, gt=0, validation_alias="FOLDER_WATCHER_POLL_INTERVAL_SECONDS"
    )
    etl_max_quarantine_ratio: float = Field(
        default=0.10,
        ge=0.0,
        le=1.0,
        validation_alias="ETL_MAX_QUARANTINE_RATIO",
    )
    etl_source_chunk_rows: int = Field(
        default=5_000, gt=0, validation_alias="ETL_SOURCE_CHUNK_ROWS"
    )
    etl_scratch_folder: Path = Field(
        default=Path.home() / "SupplyChainAnalyticsScratch",
        validation_alias="ETL_SCRATCH_FOLDER",
    )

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

    @field_validator("etl_scratch_folder")
    @classmethod
    def validate_scratch_path(cls, value: Path) -> Path:
        if not value.is_absolute() or ".." in value.parts:
            raise ValueError("ETL_SCRATCH_FOLDER must be an absolute path without traversal")
        return value

    @model_validator(mode="after")
    def validate_ingestion_folders_and_timing(self) -> "Settings":
        folders = {
            "INPUT_FOLDER": self.input_folder,
            "ARCHIVE_FOLDER": self.archive_folder,
            "REJECTED_FOLDER": self.rejected_folder,
        }
        items = list(folders.items())
        for index, (left_name, left_path) in enumerate(items):
            for right_name, right_path in items[index + 1 :]:
                if left_path == right_path or left_path.is_relative_to(
                    right_path
                ) or right_path.is_relative_to(left_path):
                    raise ValueError(
                        f"{left_name} and {right_name} must be distinct, non-nested paths"
                    )
        minimum_window = self.file_stability_interval_seconds * (
            self.file_stability_required_checks - 1
        )
        if self.file_stability_timeout_seconds < minimum_window:
            raise ValueError(
                "FILE_STABILITY_TIMEOUT_SECONDS is too short for the configured checks"
            )
        return self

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
