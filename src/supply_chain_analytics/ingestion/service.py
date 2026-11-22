"""Reusable M3 file-intake lifecycle; no CSV business parsing occurs here."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat as stat_module
import time
from typing import Protocol
import unicodedata
from uuid import UUID, uuid4

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ingestion.errors import (
    ErrorCode,
    IngestionError,
    RejectedFileError,
    RetryableIngestionError,
)
from supply_chain_analytics.ingestion.contracts import FileRecord, RunRecord


LOGGER = logging.getLogger(__name__)
TEMPORARY_SUFFIXES = {".tmp", ".part", ".partial", ".crdownload", ".download"}
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class Repository(Protocol):
    def find_file_by_checksum(self, checksum_sha256: str) -> FileRecord | None: ...

    def find_run_by_source_identifier(
        self, source_identifier: str
    ) -> RunRecord | None: ...

    def create_run(
        self,
        *,
        run_id: UUID,
        source_identifier: str,
        original_filename: str,
        file_id: UUID | None = None,
        status: str = "RECEIVED",
    ) -> RunRecord: ...

    def attach_canonical_file(
        self,
        *,
        run_id: UUID,
        file_id: UUID,
        checksum_sha256: str,
        original_filename: str,
        archived_path: str,
        file_size_bytes: int,
    ) -> tuple[FileRecord, bool]: ...

    def update_run(
        self,
        run_id: UUID,
        *,
        status: str,
        file_id: UUID | None = None,
        failure_code: str | None = None,
        failure_message: str | None = None,
        terminal: bool = False,
    ) -> None: ...

    def list_unresolved_folder_runs(self) -> list[RunRecord]: ...


@dataclass(frozen=True)
class FileObservation:
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class IngestionResult:
    status: str
    run_id: UUID | None = None
    file_id: UUID | None = None
    checksum_sha256: str | None = None
    archived_path: str | None = None
    ready_for_future_etl: bool = False


def sanitize_filename(filename: str, *, max_length: int = 100) -> str:
    """Return a bounded Windows-compatible leaf name."""
    leaf = Path(filename).name
    normalized = unicodedata.normalize("NFKC", leaf)
    cleaned = _INVALID_FILENAME.sub("_", normalized).strip(" .")
    if not cleaned:
        cleaned = "unnamed"
    path = Path(cleaned)
    stem = path.stem.strip(" .") or "unnamed"
    suffix = path.suffix.lower()
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"
    available = max(1, max_length - len(suffix))
    return f"{stem[:available]}{suffix}"


class IngestionService:
    """Detect-independent service shared by folder M3 and future source adapters."""

    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        *,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        stat_reader: Callable[[Path], os.stat_result] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.sleeper = sleeper
        self.clock = clock
        self.stat_reader = stat_reader or (lambda path: path.stat())
        self.now = now or (lambda: datetime.now(timezone.utc))

    def ensure_directories(self) -> None:
        self.settings.input_folder.mkdir(parents=True, exist_ok=True)
        self.settings.archive_folder.mkdir(parents=True, exist_ok=True)
        self.settings.rejected_folder.mkdir(parents=True, exist_ok=True)

    def recovery_candidates(self) -> Iterable[Path]:
        """Return inbox paths associated with unfinished folder runs."""
        for run in self.repository.list_unresolved_folder_runs():
            candidate = self.settings.input_folder / Path(run.original_filename).name
            if candidate.exists():
                yield candidate

    def process(self, candidate: Path) -> IngestionResult:
        path = Path(candidate)
        if self._is_temporary_noise(path):
            return IngestionResult(status="IGNORED")

        try:
            safe_path = self._safe_inbox_path(path)
        except RejectedFileError as exc:
            return self._reject(path, exc, observed_size=None, move_source=False)

        if not safe_path.exists():
            return IngestionResult(status="IGNORED")

        deadline = self.clock() + self.settings.file_stability_timeout_seconds
        try:
            observation, checksum = self._stabilize_and_hash(safe_path, deadline)
            self._validate_file(safe_path, observation)
        except RejectedFileError as exc:
            observed_size = self._best_effort_size(safe_path)
            return self._reject(safe_path, exc, observed_size=observed_size)

        source_identifier = self._source_identifier(safe_path, observation, checksum)
        existing_run = self.repository.find_run_by_source_identifier(source_identifier)
        if existing_run is not None:
            return self._resume_existing_receipt(
                safe_path, observation, checksum, existing_run
            )

        existing_file = self.repository.find_file_by_checksum(checksum)
        run_id = uuid4()
        run = self.repository.create_run(
            run_id=run_id,
            source_identifier=source_identifier,
            original_filename=safe_path.name,
            file_id=existing_file.file_id if existing_file else None,
        )
        try:
            if existing_file is not None:
                self._verify_or_repair_existing_archive(
                    safe_path, existing_file, checksum, observation.size
                )
                self.repository.update_run(
                    run.ingestion_run_id,
                    status="DUPLICATE",
                    file_id=existing_file.file_id,
                    terminal=True,
                )
                self._remove_inbox_copy(safe_path, run.ingestion_run_id)
                self._log_result("DUPLICATE", run.ingestion_run_id, safe_path, checksum)
                return IngestionResult(
                    status="DUPLICATE",
                    run_id=run.ingestion_run_id,
                    file_id=existing_file.file_id,
                    checksum_sha256=checksum,
                    archived_path=existing_file.archived_path,
                )

            archive_path, archive_identity = self._archive_new(
                safe_path, checksum, observation.size
            )
            file_record, created = self.repository.attach_canonical_file(
                run_id=run.ingestion_run_id,
                file_id=uuid4(),
                checksum_sha256=checksum,
                original_filename=safe_path.name,
                archived_path=archive_identity,
                file_size_bytes=observation.size,
            )
            if not created:
                self._verify_archive_file(
                    self._archive_path(file_record.archived_path), file_record
                )
                if archive_path != self._archive_path(file_record.archived_path):
                    archive_path.unlink(missing_ok=True)
            self._remove_inbox_copy(safe_path, run.ingestion_run_id)
            status = "RECEIVED" if created else "DUPLICATE"
            self._log_result(status, run.ingestion_run_id, safe_path, checksum)
            return IngestionResult(
                status=status,
                run_id=run.ingestion_run_id,
                file_id=file_record.file_id,
                checksum_sha256=checksum,
                archived_path=file_record.archived_path,
                ready_for_future_etl=created,
            )
        except Exception as exc:
            self._mark_failed(run.ingestion_run_id, exc)
            if isinstance(exc, IngestionError):
                raise
            raise RetryableIngestionError(
                ErrorCode.UNEXPECTED_ERROR, "Technical ingestion failure; source retained"
            ) from exc

    def _safe_inbox_path(self, path: Path) -> Path:
        inbox = self.settings.input_folder.resolve()
        resolved = path.resolve(strict=False)
        if resolved.parent != inbox:
            raise RejectedFileError(
                ErrorCode.UNSAFE_PATH, "Candidate is outside the configured inbox root"
            )
        if path.is_symlink():
            raise RejectedFileError(
                ErrorCode.UNSAFE_PATH, "Symbolic links are not accepted"
            )
        try:
            attributes = getattr(self.stat_reader(path), "st_file_attributes", 0) or 0
            reparse_flag = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            if attributes & reparse_flag:
                raise RejectedFileError(
                    ErrorCode.UNSAFE_PATH, "Reparse-point files are not accepted"
                )
        except FileNotFoundError:
            return resolved
        return resolved

    @staticmethod
    def _is_temporary_noise(path: Path) -> bool:
        lowered = path.name.casefold()
        return lowered.startswith(("~$", ".")) or any(
            lowered.endswith(suffix) for suffix in TEMPORARY_SUFFIXES
        )

    def _observe(self, path: Path) -> FileObservation:
        result = self.stat_reader(path)
        if not stat_module.S_ISREG(result.st_mode):
            raise RejectedFileError(
                ErrorCode.UNSAFE_PATH, "Candidate is not a regular file"
            )
        return FileObservation(size=result.st_size, mtime_ns=result.st_mtime_ns)

    def _stabilize_and_hash(
        self, path: Path, deadline: float
    ) -> tuple[FileObservation, str]:
        last: FileObservation | None = None
        identical = 0
        last_error: OSError | None = None
        while self.clock() <= deadline:
            try:
                current = self._observe(path)
                if current == last:
                    identical += 1
                else:
                    last = current
                    identical = 1
                if identical >= self.settings.file_stability_required_checks:
                    checksum, post = self._hash_with_post_stat(path)
                    if post == current:
                        return current, checksum
                    last = post
                    identical = 1
            except RejectedFileError:
                raise
            except OSError as exc:
                last_error = exc
                identical = 0
                last = None
            if self.clock() >= deadline:
                break
            self.sleeper(self.settings.file_stability_interval_seconds)
        if last_error is not None:
            raise RejectedFileError(
                ErrorCode.FILE_UNREADABLE,
                "File remained unreadable until the stability timeout",
            ) from last_error
        raise RejectedFileError(
            ErrorCode.FILE_UNSTABLE,
            "File did not become stable before the configured timeout",
        )

    def _hash_with_post_stat(self, path: Path) -> tuple[str, FileObservation]:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest(), self._observe(path)

    def _validate_file(self, path: Path, observation: FileObservation) -> None:
        if path.suffix.casefold() != ".csv":
            raise RejectedFileError(
                ErrorCode.UNSUPPORTED_FILE_TYPE, "Only CSV files are accepted"
            )
        if observation.size == 0:
            raise RejectedFileError(ErrorCode.EMPTY_FILE, "Zero-byte files are rejected")
        if observation.size > self.settings.max_input_file_size_bytes:
            raise RejectedFileError(
                ErrorCode.FILE_TOO_LARGE,
                "File exceeds MAX_INPUT_FILE_SIZE_BYTES",
            )

    @staticmethod
    def _source_identifier(
        path: Path, observation: FileObservation, checksum: str
    ) -> str:
        return (
            f"folder:{path.name.casefold()}:{observation.size}:"
            f"{observation.mtime_ns}:{checksum}"
        )

    def _resume_existing_receipt(
        self,
        path: Path,
        observation: FileObservation,
        checksum: str,
        run: RunRecord,
    ) -> IngestionResult:
        if run.file_id is not None:
            file_record = self.repository.find_file_by_checksum(checksum)
            if file_record is None:
                raise RetryableIngestionError(
                    ErrorCode.DATABASE_UNAVAILABLE,
                    "Run references a missing canonical file record",
                )
            self._verify_or_repair_existing_archive(
                path, file_record, checksum, observation.size
            )
            self._remove_inbox_copy(path, run.ingestion_run_id)
            return IngestionResult(
                status=run.status,
                run_id=run.ingestion_run_id,
                file_id=file_record.file_id,
                checksum_sha256=checksum,
                archived_path=file_record.archived_path,
                ready_for_future_etl=run.status == "RECEIVED",
            )

        archive_path, archive_identity = self._archive_new(
            path, checksum, observation.size
        )
        file_record, created = self.repository.attach_canonical_file(
            run_id=run.ingestion_run_id,
            file_id=uuid4(),
            checksum_sha256=checksum,
            original_filename=path.name,
            archived_path=archive_identity,
            file_size_bytes=observation.size,
        )
        if not created and archive_path != self._archive_path(file_record.archived_path):
            archive_path.unlink(missing_ok=True)
        self._remove_inbox_copy(path, run.ingestion_run_id)
        return IngestionResult(
            status="RECEIVED" if created else "DUPLICATE",
            run_id=run.ingestion_run_id,
            file_id=file_record.file_id,
            checksum_sha256=checksum,
            archived_path=file_record.archived_path,
            ready_for_future_etl=created,
        )

    def _archive_new(
        self, source: Path, checksum: str, expected_size: int
    ) -> tuple[Path, str]:
        received = self.now()
        relative = Path(f"{received.year:04d}") / f"{received.month:02d}"
        basename = sanitize_filename(source.name)
        final = self.settings.archive_folder / relative / f"{checksum}__{basename}"
        identity = (Path("archive") / relative / final.name).as_posix()
        self._copy_to_canonical_archive(source, final, checksum, expected_size)
        return final, identity

    def _archive_output(self, path: Path):
        """Open a new archive temporary file; backend may require private ACLs."""
        return path.open("xb")

    def _copy_to_canonical_archive(
        self, source: Path, final: Path, checksum: str, expected_size: int
    ) -> None:
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists():
            self._verify_path(final, checksum, expected_size)
            return
        temporary = final.parent / f".{final.name}.{uuid4().hex}.tmp"
        try:
            digest = hashlib.sha256()
            size = 0
            with source.open("rb") as input_file, self._archive_output(temporary) as output_file:
                while chunk := input_file.read(1024 * 1024):
                    output_file.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                output_file.flush()
                os.fsync(output_file.fileno())
            if size != expected_size or digest.hexdigest() != checksum:
                raise RetryableIngestionError(
                    ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                    "Archive copy failed checksum or size verification",
                )
            if final.exists():
                self._verify_path(final, checksum, expected_size)
            else:
                os.replace(temporary, final)
            self._verify_path(final, checksum, expected_size)
        except IngestionError:
            raise
        except OSError as exc:
            raise RetryableIngestionError(
                ErrorCode.ARCHIVE_FAILURE, "Unable to create the canonical archive"
            ) from exc
        finally:
            temporary.unlink(missing_ok=True)

    def _verify_or_repair_existing_archive(
        self,
        source: Path,
        record: FileRecord,
        checksum: str,
        expected_size: int,
    ) -> None:
        final = self._archive_path(record.archived_path)
        if final.exists():
            self._verify_archive_file(final, record)
            return
        self._copy_to_canonical_archive(source, final, checksum, expected_size)

    def _archive_path(self, identity: str) -> Path:
        parts = Path(identity).parts
        relative_parts = parts[1:] if parts and parts[0].casefold() == "archive" else parts
        candidate = (self.settings.archive_folder / Path(*relative_parts)).resolve()
        archive_root = self.settings.archive_folder.resolve()
        if candidate != archive_root and not candidate.is_relative_to(archive_root):
            raise RetryableIngestionError(
                ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                "Stored archive identity resolves outside the archive root",
            )
        return candidate

    def _verify_archive_file(self, path: Path, record: FileRecord) -> None:
        self._verify_path(path, record.checksum_sha256, record.file_size_bytes)

    @staticmethod
    def _verify_path(path: Path, checksum: str, expected_size: int) -> None:
        if path.stat().st_size != expected_size:
            raise RetryableIngestionError(
                ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                "Canonical archive size does not match registered metadata",
            )
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != checksum:
            raise RetryableIngestionError(
                ErrorCode.ARCHIVE_INTEGRITY_FAILURE,
                "Canonical archive checksum does not match registered metadata",
            )

    def _reject(
        self,
        path: Path,
        error: RejectedFileError,
        *,
        observed_size: int | None,
        move_source: bool = True,
    ) -> IngestionResult:
        safe_name = sanitize_filename(path.name)
        source_identifier = (
            f"folder-rejected:{safe_name.casefold()}:{observed_size}:"
            f"{self._best_effort_mtime(path)}:{error.code}"
        )
        existing = self.repository.find_run_by_source_identifier(source_identifier)
        run = existing or self.repository.create_run(
            run_id=uuid4(),
            source_identifier=source_identifier,
            original_filename=safe_name,
        )
        try:
            if move_source and path.exists():
                self._move_to_rejected(
                    path,
                    run.ingestion_run_id,
                    safe_name,
                    error,
                    observed_size,
                )
            self.repository.update_run(
                run.ingestion_run_id,
                status="REJECTED",
                failure_code=error.code,
                failure_message=error.safe_message,
                terminal=True,
            )
        except Exception as exc:
            self._mark_failed(run.ingestion_run_id, exc)
            raise RetryableIngestionError(
                ErrorCode.REJECTED_WRITE_FAILURE,
                "Unable to retain rejected file and reason metadata",
            ) from exc
        self._log_result("REJECTED", run.ingestion_run_id, path, None, error.code)
        return IngestionResult(status="REJECTED", run_id=run.ingestion_run_id)

    def _move_to_rejected(
        self,
        source: Path,
        run_id: UUID,
        safe_name: str,
        error: RejectedFileError,
        observed_size: int | None,
    ) -> None:
        self.settings.rejected_folder.mkdir(parents=True, exist_ok=True)
        destination = self.settings.rejected_folder / f"{uuid4().hex}__{safe_name}"
        temporary = destination.with_name(f".{destination.name}.tmp")
        try:
            with source.open("rb") as input_file, temporary.open("xb") as output_file:
                shutil.copyfileobj(input_file, output_file, length=1024 * 1024)
                output_file.flush()
                os.fsync(output_file.fileno())
            os.replace(temporary, destination)
            source.unlink()
        finally:
            temporary.unlink(missing_ok=True)
        reason = {
            "ingestion_run_id": str(run_id),
            "original_filename": safe_name,
            "reason_code": str(error.code),
            "reason_message": error.safe_message,
            "observed_size": observed_size,
            "timestamp": self.now().isoformat(),
        }
        sidecar = destination.with_name(f"{destination.name}.reason.json")
        temporary_sidecar = sidecar.with_name(f".{sidecar.name}.tmp")
        try:
            with temporary_sidecar.open("x", encoding="utf-8") as output:
                json.dump(reason, output, sort_keys=True)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_sidecar, sidecar)
        finally:
            temporary_sidecar.unlink(missing_ok=True)

    @staticmethod
    def _remove_inbox_copy(path: Path, run_id: UUID) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning(
                "stage=inbox_cleanup source=folder filename=%s outcome=deferred",
                path.name,
                extra={"run_id": str(run_id)},
            )

    def _mark_failed(self, run_id: UUID, error: Exception) -> None:
        if isinstance(error, IngestionError):
            code = error.code
            message = error.safe_message
        else:
            code = ErrorCode.UNEXPECTED_ERROR
            message = "Unexpected technical ingestion failure"
        try:
            self.repository.update_run(
                run_id,
                status="FAILED",
                failure_code=code,
                failure_message=message,
                terminal=True,
            )
        except Exception:
            LOGGER.error(
                "stage=database source=folder outcome=failed failure_code=%s",
                code,
                extra={"run_id": str(run_id)},
            )

    @staticmethod
    def _best_effort_size(path: Path) -> int | None:
        try:
            return path.stat().st_size
        except OSError:
            return None

    @staticmethod
    def _best_effort_mtime(path: Path) -> int | None:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return None

    @staticmethod
    def _log_result(
        outcome: str,
        run_id: UUID,
        path: Path,
        checksum: str | None,
        code: ErrorCode | None = None,
    ) -> None:
        LOGGER.info(
            "stage=receipt source=folder filename=%s checksum_prefix=%s "
            "outcome=%s failure_code=%s",
            sanitize_filename(path.name),
            checksum[:12] if checksum else "-",
            outcome,
            code or "-",
            extra={"run_id": str(run_id)},
        )
