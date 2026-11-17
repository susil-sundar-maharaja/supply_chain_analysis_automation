"""Transporter quotation intake: ``data/quotes/inbox`` -> archive/rejected -> quote tables.

Two stages, like shipments (DESIGN 4.1 P1, seam R1):

1. Receipt reuses the shipment file-safety lifecycle unchanged through
   ``SQLiteIngestionService`` with a quote-folder settings view and the quote
   repository: stable file, size limit, SHA-256, no traversal or links, ``~$``/temp
   noise ignored, content-addressed archive without overwrite, rejected + reason,
   duplicate bytes -> ``DUPLICATE``. Only ``_validate_file`` differs (``.xlsx`` only).
2. Apply reads the archived bytes (size and SHA-256 re-verified, no TOCTOU), reads
   the workbook and writes in one transaction. A whole-file reject writes a rejected
   copy + reason first, then marks the run ``REJECTED`` (idempotent on restart).
   ``SQLITE_BUSY`` leaves the run ``RECEIVED`` with a failure code, so the next sweep
   retries it; any other apply failure is deterministic and ends the run ``FAILED``
   (never re-picked). Re-dropping bytes whose earlier runs all ended ``FAILED`` or by a
   policy-limit reject creates a fresh run. Quotes never touch shipment records.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.ingestion.contracts import FileRecord
from supply_chain_analytics.ingestion.errors import (
    ErrorCode, IngestionError, RejectedFileError, RetryableIngestionError,
)
from supply_chain_analytics.ingestion.service import FileObservation, IngestionResult, sanitize_filename
from supply_chain_analytics.sqlite_ops.intake import SQLiteIngestionService
from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError

from .repository import ApplyOutcome, QuoteRepository
from .workbook import WorkbookRejected, read_quote_workbook

LOGGER = logging.getLogger(__name__)
MAX_WORKBOOK_ENTRIES = 1000
DATABASE_BUSY = "DATABASE_BUSY"
APPLY_FAILED = "APPLY_FAILED"


def quote_settings_view(settings: Settings) -> Settings:
    """The shipment intake settings with the quote folders and size limit swapped in."""
    return settings.model_copy(update=dict(
        input_folder=settings.quote_input_folder,
        archive_folder=settings.quote_archive_folder,
        rejected_folder=settings.quote_rejected_folder,
        max_input_file_size_bytes=settings.quote_max_file_size_bytes,
    ))


@dataclass(frozen=True)
class QuoteIntakeResult:
    receipt: IngestionResult
    outcome: ApplyOutcome | None = None

    @property
    def status(self) -> str:
        return self.outcome.status if self.outcome is not None else self.receipt.status


def _busy(error: sqlite3.OperationalError) -> bool:
    code = (getattr(error, "sqlite_errorcode", 0) or 0) & 0xFF
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class QuoteIntakeService(SQLiteIngestionService):
    def __init__(self, settings: Settings, repository: QuoteRepository, *,
                 today: Callable[[], dt.date] | None = None, **kwargs) -> None:
        super().__init__(quote_settings_view(settings), repository, **kwargs)
        self.quote_settings = settings
        self.quote_repository = repository
        self.today = today or dt.date.today  # local business date (G8)

    def _validate_file(self, path: Path, observation: FileObservation) -> None:
        if path.suffix.casefold() != ".xlsx":
            raise RejectedFileError(ErrorCode.UNSUPPORTED_FILE_TYPE,
                                    "Only .xlsx quotation workbooks are accepted")
        if observation.size == 0:
            raise RejectedFileError(ErrorCode.EMPTY_FILE, "Zero-byte files are rejected")
        if observation.size > self.quote_settings.quote_max_file_size_bytes:
            raise RejectedFileError(ErrorCode.FILE_TOO_LARGE, "File exceeds QUOTE_MAX_FILE_SIZE_BYTES")

    def process(self, candidate: Path) -> IngestionResult:
        receipt = super().process(candidate)
        if (receipt.status == "DUPLICATE" and receipt.run_id is not None
                and self.quote_repository.reopen_duplicate_if_retryable(receipt.run_id)):
            return dataclasses.replace(receipt, status="RECEIVED", ready_for_future_etl=True)
        return receipt

    def process_and_apply(self, candidate: Path) -> QuoteIntakeResult:
        """Receive one inbox file; apply it when it is newly received."""
        receipt = self.process(candidate)
        if receipt.status == "RECEIVED" and receipt.run_id is not None:
            return QuoteIntakeResult(receipt, self.apply(receipt.run_id))
        return QuoteIntakeResult(receipt)

    def apply_pending(self, *, limit: int = 1000) -> list[ApplyOutcome]:
        """Apply every received but unapplied run (restart / BUSY recovery), oldest first."""
        return [self.apply(run_id) for run_id in self.quote_repository.pending_runs(limit=limit)]

    def apply(self, run_id: UUID) -> ApplyOutcome:
        status, record = self.quote_repository.archived_file(run_id)
        if status != "RECEIVED" or record is None:
            return ApplyOutcome(run_id, status or "UNKNOWN")
        try:
            data = self._read_archived(record)
        except IngestionError as error:
            return self._fail(run_id, record, str(error.code), error.safe_message)
        except ETLTechnicalError:
            return self._fail(run_id, record, str(ErrorCode.ARCHIVE_INTEGRITY_FAILURE),
                              "Quotation archive failed its safety check")
        except OSError:
            return self._fail(run_id, record, str(ErrorCode.ARCHIVE_FAILURE),
                              "Quotation archive could not be read")
        try:
            workbook = read_quote_workbook(
                data, max_file_bytes=self.quote_settings.quote_max_file_size_bytes,
                max_uncompressed_bytes=self.quote_settings.quote_max_uncompressed_bytes,
                max_entries=MAX_WORKBOOK_ENTRIES, max_data_rows=self.quote_settings.quote_max_data_rows)
        except WorkbookRejected as rejected:
            return self._reject_whole_file(run_id, record, data, rejected)
        try:
            outcome = self.quote_repository.apply(run_id, workbook, today=self.today())
        except sqlite3.OperationalError as error:
            if not _busy(error):
                return self._fail(run_id, record, APPLY_FAILED, "Quotation apply failed")
            return self._retry_later(run_id, record, DATABASE_BUSY, "Database was busy; the quotation will be retried")
        except WorkerOwnershipError:
            raise  # lost worker ownership must stop the caller, never be retried here
        except Exception:
            return self._fail(run_id, record, APPLY_FAILED, "Quotation apply failed")
        self._log(run_id, record, outcome.status, None)
        return outcome

    # --- helpers ------------------------------------------------------------------

    def _read_archived(self, record: FileRecord) -> bytes:
        path = self._archive_path(record.archived_path)
        spool._acl(self.settings.archive_folder)
        spool._safe_component(path)
        spool._acl(path)
        size = path.stat().st_size
        if size != record.file_size_bytes or size > self.quote_settings.quote_max_file_size_bytes:
            raise RetryableIngestionError(ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                                          "Quotation archive size does not match registered metadata")
        with path.open("rb") as source:
            data = source.read(self.quote_settings.quote_max_file_size_bytes + 1)
        if len(data) != record.file_size_bytes or hashlib.sha256(data).hexdigest() != record.checksum_sha256:
            raise RetryableIngestionError(ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                                          "Quotation archive checksum does not match registered metadata")
        return data

    def _reject_whole_file(self, run_id: UUID, record: FileRecord, data: bytes,
                           rejected: WorkbookRejected) -> ApplyOutcome:
        try:
            self._write_rejected_copy(run_id, record, data, rejected)
        except (OSError, IngestionError):
            return self._fail(run_id, record, str(ErrorCode.REJECTED_WRITE_FAILURE),
                              "Unable to retain the rejected quotation copy")
        outcome = self.quote_repository.reject(run_id, rejected.code, rejected.message)
        self._log(run_id, record, outcome.status, rejected.code)
        return outcome

    def _write_rejected_copy(self, run_id: UUID, record: FileRecord, data: bytes,
                             rejected: WorkbookRejected) -> None:
        """Copy archived bytes (the archive stays) plus a reason sidecar; safe to repeat."""
        folder = self.settings.rejected_folder
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f"{run_id.hex}__{sanitize_filename(record.original_filename)}"
        if destination.exists():
            if hashlib.sha256(destination.read_bytes()).hexdigest() != record.checksum_sha256:
                raise RetryableIngestionError(ErrorCode.REJECTED_WRITE_FAILURE,
                                              "A different rejected copy already exists")
        else:
            self._atomic_write(destination, data)
        reason = {
            "intake_run_id": str(run_id),
            "original_filename": record.original_filename,
            "reason_code": rejected.code,
            "reason_message": rejected.message,
            "checksum_sha256": record.checksum_sha256,
            "file_size_bytes": record.file_size_bytes,
            "archived_path": record.archived_path,
            "timestamp": self.now().isoformat(),
        }
        self._atomic_write(destination.with_name(destination.name + ".reason.json"),
                           json.dumps(reason, sort_keys=True).encode("utf-8"))

    @staticmethod
    def _atomic_write(destination: Path, data: bytes) -> None:
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _fail(self, run_id: UUID, record: FileRecord, code: str, message: str) -> ApplyOutcome:
        """Deterministic failure: the run ends FAILED so the sweep never re-picks it."""
        try:
            self.quote_repository.mark_failed(run_id, code, message)
        except WorkerOwnershipError:
            raise
        except Exception:
            LOGGER.error("stage=quote_apply source=quote outcome=failure_not_recorded failure_code=%s",
                         code, extra={"run_id": str(run_id)})
            self._log(run_id, record, "RECEIVED", code)
            return ApplyOutcome(run_id, "RECEIVED", failure_code=code)
        self._log(run_id, record, "FAILED", code)
        return ApplyOutcome(run_id, "FAILED", failure_code=code)

    def _retry_later(self, run_id: UUID, record: FileRecord, code: str, message: str) -> ApplyOutcome:
        try:
            self.quote_repository.record_failure(run_id, code, message)
        except WorkerOwnershipError:
            raise
        except Exception:
            LOGGER.error("stage=quote_apply source=quote outcome=failure_not_recorded failure_code=%s",
                         code, extra={"run_id": str(run_id)})
        self._log(run_id, record, "RECEIVED", code)
        return ApplyOutcome(run_id, "RECEIVED", failure_code=code)

    @staticmethod
    def _log(run_id: UUID, record: FileRecord, outcome: str, code: str | None) -> None:
        log = LOGGER.warning if code else LOGGER.info
        log("stage=quote_apply source=quote filename=%s checksum_prefix=%s outcome=%s failure_code=%s",
            sanitize_filename(record.original_filename), record.checksum_sha256[:12], outcome, code or "-",
            extra={"run_id": str(run_id)})
