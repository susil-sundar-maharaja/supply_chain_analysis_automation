from __future__ import annotations

import logging
from pathlib import Path

import pytest

from supply_chain_analytics.config.settings import (
    MissingDatabaseUrlError,
    PROJECT_ROOT,
    Settings,
)
from supply_chain_analytics.utils.logging_config import (
    LoggingContextFilter,
    configure_logging,
)


SENTINEL = "SENTINEL_DB_PASSWORD_DO_NOT_LEAK"


SETTING_NAMES = (
    "DATABASE_URL",
    "LOG_LEVEL",
    "INPUT_FOLDER",
    "ARCHIVE_FOLDER",
    "REJECTED_FOLDER",
    "LOG_FOLDER",
    "MAX_INPUT_FILE_SIZE_BYTES",
    "FILE_STABILITY_INTERVAL_SECONDS",
    "FILE_STABILITY_REQUIRED_CHECKS",
    "FILE_STABILITY_TIMEOUT_SECONDS",
    "FOLDER_WATCHER_USE_POLLING",
    "FOLDER_WATCHER_POLL_INTERVAL_SECONDS",
    "AUTOMATIC_AI_GENERATION",
    "CHATBOT_LIVE_GROQ_ENABLED",
)


def clear_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_and_project_relative_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_settings_environment(monkeypatch)
    settings = Settings(_env_file=None)

    assert settings.database_url is None
    assert settings.log_level == "INFO"
    assert settings.input_folder == (PROJECT_ROOT / "data/inbox").resolve()
    assert settings.archive_folder == (PROJECT_ROOT / "data/archive").resolve()
    assert settings.rejected_folder == (PROJECT_ROOT / "data/rejected").resolve()
    assert settings.log_folder == (PROJECT_ROOT / "logs").resolve()
    assert settings.max_input_file_size_bytes == 524_288_000
    assert settings.file_stability_interval_seconds == 2
    assert settings.file_stability_required_checks == 3
    assert settings.file_stability_timeout_seconds == 300
    assert not settings.folder_watcher_use_polling
    assert settings.folder_watcher_poll_interval_seconds == 2
    assert settings.automatic_ai_generation is False
    assert settings.chatbot_live_groq_enabled is False


def test_ingestion_folders_must_be_distinct_and_non_nested(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distinct, non-nested"):
        Settings(
            _env_file=None,
            input_folder=tmp_path / "data",
            archive_folder=tmp_path / "data/archive",
            rejected_folder=tmp_path / "rejected",
        )


def test_stability_timeout_must_allow_configured_checks(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="too short"):
        Settings(
            _env_file=None,
            input_folder=tmp_path / "inbox",
            archive_folder=tmp_path / "archive",
            rejected_folder=tmp_path / "rejected",
            file_stability_interval_seconds=2,
            file_stability_required_checks=3,
            file_stability_timeout_seconds=3,
        )


def test_environment_overrides_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_settings_environment(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("INPUT_FOLDER", str(tmp_path / "incoming"))
    monkeypatch.setenv("AUTOMATIC_AI_GENERATION", "true")
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "true")

    settings = Settings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.input_folder == (tmp_path / "incoming").resolve()
    assert settings.automatic_ai_generation is True
    assert settings.chatbot_live_groq_enabled is True


def test_dotenv_loading_uses_placeholders_safely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clear_settings_environment(monkeypatch)
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        f"DATABASE_URL=postgresql+psycopg://demo:{SENTINEL}@localhost/demo\n"
        "LOG_LEVEL=WARNING\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=dotenv_file)

    assert settings.log_level == "WARNING"
    assert settings.require_database_url().endswith("@localhost/demo")
    assert SENTINEL not in repr(settings)
    assert SENTINEL not in str(settings.model_dump())


def test_missing_database_url_fails_only_when_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_settings_environment(monkeypatch)
    settings = Settings(_env_file=None)

    with pytest.raises(MissingDatabaseUrlError, match="DATABASE_URL is required"):
        settings.require_database_url()


def test_logging_filter_redacts_common_secrets() -> None:
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=(
            "database=postgresql+psycopg://user:password@localhost/db "
            "api_key=very-secret"
        ),
        args=(),
        exc_info=None,
    )

    assert LoggingContextFilter().filter(record)
    rendered = record.getMessage()
    assert "password" not in rendered
    assert "very-secret" not in rendered
    assert record.run_id == "-"


def test_logging_writes_structured_context_to_file(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, log_folder=tmp_path, log_level="INFO")
    root_logger = configure_logging(settings, log_filename="test.log")

    try:
        logging.getLogger("test.component").info(
            "batch processed", extra={"run_id": "run-123"}
        )
        for handler in root_logger.handlers:
            handler.flush()

        log_text = (tmp_path / "test.log").read_text(encoding="utf-8")
        assert "severity=INFO" in log_text
        assert "component=test.component" in log_text
        assert "run_id=run-123" in log_text
        assert "message=batch processed" in log_text
    finally:
        for handler in list(root_logger.handlers):
            if getattr(handler, "_supply_chain_handler", False):
                root_logger.removeHandler(handler)
                handler.close()


def test_logging_redacts_message_arguments_and_exception_traceback(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, log_folder=tmp_path, log_level="INFO")
    root_logger = configure_logging(settings, log_filename="redaction.log")

    try:
        try:
            raise RuntimeError(f"password={SENTINEL}")
        except RuntimeError:
            logging.getLogger("test.security").exception(
                "database=postgresql+psycopg://user:%s@localhost/example",
                SENTINEL,
            )
        for handler in root_logger.handlers:
            handler.flush()

        rendered = (tmp_path / "redaction.log").read_text(encoding="utf-8")
        assert SENTINEL not in rendered
        assert "[REDACTED]" in rendered
        assert "Traceback" in rendered
    finally:
        for handler in list(root_logger.handlers):
            if getattr(handler, "_supply_chain_handler", False):
                root_logger.removeHandler(handler)
                handler.close()


def test_storage_defaults_live_inside_the_project(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SCA_SQLITE_PATH", "SCA_SQLITE_ROOT", "SCA_SQLITE_SCRATCH_ROOT", "ETL_SCRATCH_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)
    storage = Path(__file__).resolve().parents[1] / "storage"
    assert PROJECT_ROOT == storage.parent
    assert settings.sqlite_path == storage / "database" / "application.sqlite"
    assert settings.sqlite_root == storage / "database"
    assert settings.sqlite_scratch_root == storage / "scratch"
    assert settings.etl_scratch_folder == storage / "scratch"
    assert settings.chatbot_audit_log_path.is_relative_to(Path.home())
    from supply_chain_analytics.database.sqlite_storage import default_database_path
    assert default_database_path() == settings.sqlite_path
