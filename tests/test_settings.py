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


SETTING_NAMES = (
    "DATABASE_URL",
    "LOG_LEVEL",
    "INPUT_FOLDER",
    "ARCHIVE_FOLDER",
    "REJECTED_FOLDER",
    "LOG_FOLDER",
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


def test_environment_overrides_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_settings_environment(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("INPUT_FOLDER", str(tmp_path / "incoming"))

    settings = Settings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.input_folder == (tmp_path / "incoming").resolve()


def test_dotenv_loading_uses_placeholders_safely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clear_settings_environment(monkeypatch)
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "DATABASE_URL=postgresql+psycopg://demo:private-value@localhost/demo\n"
        "LOG_LEVEL=WARNING\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=dotenv_file)

    assert settings.log_level == "WARNING"
    assert settings.require_database_url().endswith("@localhost/demo")
    assert "private-value" not in repr(settings)
    assert "private-value" not in str(settings.model_dump())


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
