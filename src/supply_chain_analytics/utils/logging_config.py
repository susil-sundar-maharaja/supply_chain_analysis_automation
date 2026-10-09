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


class LoggingContextFilter(logging.Filter):
    """Supply a run ID and redact common credential formats defensively."""

    _url_credentials = re.compile(r"(postgres(?:ql)?(?:\+psycopg)?://)[^\s:@/]+:[^\s@/]+@")
    _named_secret = re.compile(
        r"(?i)\b(password|passwd|api[_-]?key|access[_-]?token|oauth[_-]?token|secret)\s*[:=]\s*([^\s,;]+)"
    )

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id"):
            record.run_id = "-"
        message = record.getMessage()
        message = self._url_credentials.sub(r"\1***:***@", message)
        message = self._named_secret.sub(r"\1=***", message)
        record.msg = message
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
    formatter = logging.Formatter(LOG_FORMAT)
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

