"""Small, stable error vocabulary for file-level ingestion."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    UNSAFE_PATH = "UNSAFE_PATH"
    UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
    EMPTY_FILE = "EMPTY_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_UNSTABLE = "FILE_UNSTABLE"
    FILE_UNREADABLE = "FILE_UNREADABLE"
    FILE_CHANGED_DURING_HASH = "FILE_CHANGED_DURING_HASH"
    ARCHIVE_FAILURE = "ARCHIVE_FAILURE"
    ARCHIVE_INTEGRITY_FAILURE = "ARCHIVE_INTEGRITY_FAILURE"
    REJECTED_WRITE_FAILURE = "REJECTED_WRITE_FAILURE"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


class IngestionError(RuntimeError):
    """Base error with a machine-readable code and safe message."""

    def __init__(self, code: ErrorCode, safe_message: str) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


class RejectedFileError(IngestionError):
    """A deterministic file-level problem that must not be retried."""


class RetryableIngestionError(IngestionError):
    """A technical problem for which the source should remain recoverable."""
