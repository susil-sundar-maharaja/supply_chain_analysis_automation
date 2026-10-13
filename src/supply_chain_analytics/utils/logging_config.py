"""Standard-library structured logging with basic secret redaction."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re

from supply_chain_analytics.config.settings import Settings, get_settings


LOG_FORMAT = (
    "%(asctime)s severity=%(levelname)s component=%(name)s "
    "run_id=%(run_id)s message=%(message)s"
)

_URL_CREDENTIALS = re.compile(
    r"(postgres(?:ql)?(?:\+psycopg)?://)[^\s:@/]+:[^\s@/]+@"
)
_NAMED_SECRET = re.compile(
    r"(?i)(['\"]?(?:password|passwd|api[_-]?key|access[_-]?token|oauth[_-]?token|secret|database_url)['\"]?\s*[:=]\s*)"
    r"(['\"]?)[^'\"\s,;}\]]+(['\"]?)"
)


def _redact(value: str) -> str:
    value = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", value)
    return _NAMED_SECRET.sub(r"\1[REDACTED]", value)


class RedactingFormatter(logging.Formatter):
    """Redact the final event, including formatted exception tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return _redact(super().format(record))


class LoggingContextFilter(logging.Filter):
    """Supply a run ID and redact common credential formats defensively."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id"):
            record.run_id = "-"
        record.msg = _redact(record.getMessage())
        record.args = ()
        return True


def configure_logging(
    settings: Settings | None = None,
    *,
    log_filename: str = "application.log",
) -> logging.Logger:
    """Configure console and rotating local-file logging once."""
    configured_settings = settings or get_settings()
    log_folder = Path(configured_settings.log_folder)
    log_folder.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(configured_settings.log_level)
    formatter = RedactingFormatter(LOG_FORMAT)
    context_filter = LoggingContextFilter()

    for handler in list(root_logger.handlers):
        if getattr(handler, "_supply_chain_handler", False):
            root_logger.removeHandler(handler)
            handler.close()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(context_filter)
    console_handler._supply_chain_handler = True  # type: ignore[attr-defined]

    file_handler = RotatingFileHandler(
        log_folder / log_filename,
        maxBytes=5_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(context_filter)
    file_handler._supply_chain_handler = True  # type: ignore[attr-defined]

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)
    return root_logger

