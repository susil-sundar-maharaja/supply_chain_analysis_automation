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
        hide_input_in_errors=True,
    )

    application_backend: Literal["postgresql", "sqlite"] = Field(
        default="sqlite", validation_alias="SCA_BACKEND"
    )
    sqlite_path: Path = Field(default=PROJECT_ROOT / "storage" / "database" / "application.sqlite", validation_alias="SCA_SQLITE_PATH")
    sqlite_root: Path = Field(default=PROJECT_ROOT / "storage" / "database", validation_alias="SCA_SQLITE_ROOT")
    sqlite_scratch_root: Path = Field(default=PROJECT_ROOT / "storage" / "scratch", validation_alias="SCA_SQLITE_SCRATCH_ROOT")
    sqlite_journal_mode: Literal["WAL", "DELETE"] = Field(default="WAL", validation_alias="SCA_SQLITE_JOURNAL_MODE")

    @field_validator("sqlite_path", "sqlite_root", "sqlite_scratch_root")
    @classmethod
    def validate_sqlite_path(cls, value: Path | None) -> Path | None:
        if value is not None and (not value.is_absolute() or ".." in value.parts):
            raise ValueError("SQLite storage paths must be absolute without traversal")
        return value

    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    chatbot_live_groq_enabled: bool = Field(default=False, validation_alias="CHATBOT_LIVE_GROQ_ENABLED")
    chatbot_session_token_budget: int = Field(default=20_000, ge=1024, le=20_000, validation_alias="CHATBOT_SESSION_TOKEN_BUDGET")
    chatbot_max_turns: int = Field(default=40, ge=1, le=40, validation_alias="CHATBOT_MAX_TURNS")
    chatbot_model_id: str = Field(default="openai/gpt-oss-20b", validation_alias="CHATBOT_MODEL_ID")
    # CHAT-FIX-1: gpt-oss reasoning tokens count toward the completion caps; keep them low.
    chatbot_reasoning_effort: Literal["low", "medium", "high"] = Field(default="low", validation_alias="CHATBOT_REASONING_EFFORT")
    chatbot_request_timeout_seconds: float = Field(default=20.0, ge=5.0, le=20.0, validation_alias="CHATBOT_REQUEST_TIMEOUT_SECONDS")
    chatbot_max_llm_calls_per_turn: int = Field(default=6, ge=1, le=6, validation_alias="CHATBOT_MAX_LLM_CALLS_PER_TURN")
    chatbot_max_plan_steps: int = Field(default=5, ge=1, le=5, validation_alias="CHATBOT_MAX_PLAN_STEPS")
    chatbot_max_tool_steps_per_turn: int = Field(default=8, ge=1, le=8, validation_alias="CHATBOT_MAX_TOOL_STEPS_PER_TURN")
    chatbot_max_question_length: int = Field(default=500, ge=50, le=500, validation_alias="CHATBOT_MAX_QUESTION_LENGTH")
    chatbot_max_evidence_bytes: int = Field(default=16_384, ge=1024, le=16_384, validation_alias="CHATBOT_MAX_EVIDENCE_BYTES")
    chatbot_max_groups_per_tool: int = Field(default=20, ge=1, le=20, validation_alias="CHATBOT_MAX_GROUPS_PER_TOOL")
    chatbot_planner_max_completion_tokens: int = Field(default=512, ge=64, le=512, validation_alias="CHATBOT_PLANNER_MAX_COMPLETION_TOKENS")
    chatbot_answer_max_completion_tokens: int = Field(default=1024, ge=64, le=1024, validation_alias="CHATBOT_ANSWER_MAX_COMPLETION_TOKENS")
    chatbot_plan_retry_budget: int = Field(default=2, ge=0, le=2, validation_alias="CHATBOT_PLAN_RETRY_BUDGET")
    chatbot_answer_retry_budget: int = Field(default=2, ge=0, le=2, validation_alias="CHATBOT_ANSWER_RETRY_BUDGET")
    chatbot_carrier_stale_months: int = Field(default=6, ge=1, le=36, validation_alias="CHATBOT_CARRIER_STALE_MONTHS")
    chatbot_audit_log_enabled: bool = Field(default=False, validation_alias="CHATBOT_AUDIT_LOG_ENABLED")
    chatbot_audit_log_path: Path = Field(
        default=Path.home() / "SupplyChainAnalytics" / "audit" / "chatbot_turns.jsonl",
        validation_alias="CHATBOT_AUDIT_LOG_PATH",
    )
    chatbot_audit_max_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1024 * 1024, le=100 * 1024 * 1024, validation_alias="CHATBOT_AUDIT_MAX_BYTES"
    )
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
        default=PROJECT_ROOT / "storage" / "scratch",
        validation_alias="ETL_SCRATCH_FOLDER",
    )
    # DEMO-M2: on first start, copy the bundled sample data into the inboxes once.
    sample_data_on_first_start: bool = Field(
        default=True, validation_alias="SAMPLE_DATA_ON_FIRST_START"
    )
    sample_shipments_file: Path = Field(
        default=PROJECT_ROOT / "data" / "sample" / "manufacturing_supply_chain_100k.csv",
        validation_alias="SAMPLE_SHIPMENTS_FILE",
    )
    sample_quotes_folder: Path = Field(
        default=PROJECT_ROOT / "data" / "quotes" / "sample", validation_alias="SAMPLE_QUOTES_FOLDER"
    )
    # Transporter quotation intake (PRD §10.5); folders separate from shipments.
    quote_input_folder: Path = Field(
        default=Path("data/quotes/inbox"), validation_alias="QUOTE_INPUT_FOLDER"
    )
    quote_archive_folder: Path = Field(
        default=Path("data/quotes/archive"), validation_alias="QUOTE_ARCHIVE_FOLDER"
    )
    quote_rejected_folder: Path = Field(
        default=Path("data/quotes/rejected"), validation_alias="QUOTE_REJECTED_FOLDER"
    )
    quote_max_file_size_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1, le=50 * 1024 * 1024,
        validation_alias="QUOTE_MAX_FILE_SIZE_BYTES",
    )
    quote_max_uncompressed_bytes: int = Field(
        default=64 * 1024 * 1024, ge=1, le=256 * 1024 * 1024,
        validation_alias="QUOTE_MAX_UNCOMPRESSED_BYTES",
    )
    quote_max_data_rows: int = Field(
        default=10_000, ge=1, le=100_000, validation_alias="QUOTE_MAX_DATA_ROWS"
    )

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in logging.getLevelNamesMapping():
            raise ValueError("LOG_LEVEL must be a valid Python logging level")
        return normalized

    @field_validator(
        "input_folder", "archive_folder", "rejected_folder", "log_folder",
        "quote_input_folder", "quote_archive_folder", "quote_rejected_folder", mode="after"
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

    @field_validator("chatbot_audit_log_path")
    @classmethod
    def validate_audit_log_path(cls, value: Path) -> Path:
        if not value.is_absolute() or ".." in value.parts:
            raise ValueError("CHATBOT_AUDIT_LOG_PATH must be an absolute path without traversal")
        if value.suffix != ".jsonl":
            raise ValueError("CHATBOT_AUDIT_LOG_PATH must end in .jsonl")
        if not value.is_relative_to(Path.home()):
            raise ValueError("CHATBOT_AUDIT_LOG_PATH must be inside the user home folder")
        return value

    @model_validator(mode="after")
    def validate_audit_log_location(self) -> "Settings":
        managed = (
            PROJECT_ROOT, self.input_folder, self.archive_folder, self.rejected_folder, self.log_folder,
            self.sqlite_root, self.sqlite_scratch_root, self.etl_scratch_folder,
            self.quote_input_folder, self.quote_archive_folder, self.quote_rejected_folder,
        )
        if any(self.chatbot_audit_log_path.is_relative_to(folder) for folder in managed):
            raise ValueError("CHATBOT_AUDIT_LOG_PATH must be outside project and managed data folders")
        return self

    @model_validator(mode="after")
    def validate_ingestion_folders_and_timing(self) -> "Settings":
        folders = {
            "INPUT_FOLDER": self.input_folder,
            "ARCHIVE_FOLDER": self.archive_folder,
            "REJECTED_FOLDER": self.rejected_folder,
            "QUOTE_INPUT_FOLDER": self.quote_input_folder,
            "QUOTE_ARCHIVE_FOLDER": self.quote_archive_folder,
            "QUOTE_REJECTED_FOLDER": self.quote_rejected_folder,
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
