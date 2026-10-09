"""PostgreSQL persistence for M3 file and run registration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from supply_chain_analytics.database import tables


LOGGER = logging.getLogger(__name__)
T = TypeVar("T")


def _log_retry(state: RetryCallState) -> None:
    LOGGER.warning(
        "stage=database outcome=retry retry_attempt=%s",
        state.attempt_number,
        extra={"run_id": "-"},
    )


def _database_retry(function: Callable[..., T]) -> Callable[..., T]:
    return retry(
        retry=retry_if_exception_type((OperationalError, InterfaceError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.1, min=0.1, max=1),
        before_sleep=_log_retry,
        reraise=True,
    )(function)


@dataclass(frozen=True)
class FileRecord:
    file_id: UUID
    checksum_sha256: str
    original_filename: str
    archived_path: str
    file_size_bytes: int


@dataclass(frozen=True)
class RunRecord:
    ingestion_run_id: UUID
    file_id: UUID | None
    source_identifier: str | None
    original_filename: str
    status: str


def _file_record(row: Any) -> FileRecord:
    return FileRecord(
        file_id=row.file_id,
        checksum_sha256=row.checksum_sha256,
        original_filename=row.original_filename,
        archived_path=row.archived_path,
        file_size_bytes=row.file_size_bytes,
    )


def _run_record(row: Any) -> RunRecord:
    return RunRecord(
        ingestion_run_id=row.ingestion_run_id,
        file_id=row.file_id,
        source_identifier=row.source_identifier,
        original_filename=row.original_filename,
        status=row.status,
    )


class IngestionRepository:
    """Narrow repository that never writes analytics business tables."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @_database_retry
    def find_file_by_checksum(self, checksum_sha256: str) -> FileRecord | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(tables.ingestion_files).where(
                    tables.ingestion_files.c.checksum_sha256 == checksum_sha256
                )
            ).mappings().one_or_none()
        return _file_record(row) if row else None

    @_database_retry
    def find_run_by_source_identifier(
        self, source_identifier: str
    ) -> RunRecord | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(tables.ingestion_runs)
                .where(
                    tables.ingestion_runs.c.source_type == "folder",
                    tables.ingestion_runs.c.source_identifier == source_identifier,
                )
                .order_by(tables.ingestion_runs.c.received_at.desc())
                .limit(1)
            ).mappings().one_or_none()
        return _run_record(row) if row else None

    @_database_retry
    def create_run(
        self,
        *,
        run_id: UUID,
        source_identifier: str,
        original_filename: str,
        file_id: UUID | None = None,
        status: str = "RECEIVED",
    ) -> RunRecord:
        values = {
            "ingestion_run_id": run_id,
            "file_id": file_id,
            "source_type": "folder",
            "source_identifier": source_identifier,
            "original_filename": original_filename,
            "status": status,
        }
        with self.engine.begin() as connection:
            statement = (
                pg_insert(tables.ingestion_runs)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["ingestion_run_id"])
            )
            connection.execute(statement)
            row = connection.execute(
                select(tables.ingestion_runs).where(
                    tables.ingestion_runs.c.ingestion_run_id == run_id
                )
            ).mappings().one()
        return _run_record(row)

    @_database_retry
    def attach_canonical_file(
        self,
        *,
        run_id: UUID,
        file_id: UUID,
        checksum_sha256: str,
        original_filename: str,
        archived_path: str,
        file_size_bytes: int,
    ) -> tuple[FileRecord, bool]:
        with self.engine.begin() as connection:
            current_run = connection.execute(
                select(tables.ingestion_runs).where(
                    tables.ingestion_runs.c.ingestion_run_id == run_id
                )
            ).mappings().one()
            inserted_id = connection.scalar(
                pg_insert(tables.ingestion_files)
                .values(
                    file_id=file_id,
                    checksum_sha256=checksum_sha256,
                    original_filename=original_filename,
                    archived_path=archived_path,
                    file_size_bytes=file_size_bytes,
                    source_type="folder",
                )
                .on_conflict_do_nothing(index_elements=["checksum_sha256"])
                .returning(tables.ingestion_files.c.file_id)
            )
            row = connection.execute(
                select(tables.ingestion_files).where(
                    tables.ingestion_files.c.checksum_sha256 == checksum_sha256
                )
            ).mappings().one()
            # A retry after an ambiguous committed response must keep the original
            # receipt as RECEIVED rather than relabeling it as a duplicate.
            created = inserted_id is not None or (
                current_run.file_id == row.file_id
                and current_run.status == "RECEIVED"
            )
            connection.execute(
                tables.ingestion_runs.update()
                .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
                .values(
                    file_id=row.file_id,
                    status="RECEIVED" if created else "DUPLICATE",
                    completed_at=None if created else datetime.now(timezone.utc),
                    failure_code=None,
                    failure_message=None,
                )
            )
        return _file_record(row), created

    @_database_retry
    def update_run(
        self,
        run_id: UUID,
        *,
        status: str,
        file_id: UUID | None = None,
        failure_code: str | None = None,
        failure_message: str | None = None,
        terminal: bool = False,
    ) -> None:
        values: dict[str, Any] = {
            "status": status,
            "failure_code": failure_code,
            "failure_message": failure_message,
            "completed_at": datetime.now(timezone.utc) if terminal else None,
        }
        if file_id is not None:
            values["file_id"] = file_id
        with self.engine.begin() as connection:
            connection.execute(
                tables.ingestion_runs.update()
                .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
                .values(**values)
            )

    @_database_retry
    def list_unresolved_folder_runs(self) -> list[RunRecord]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(tables.ingestion_runs).where(
                    tables.ingestion_runs.c.source_type == "folder",
                    tables.ingestion_runs.c.completed_at.is_(None),
                )
            ).mappings().all()
        return [_run_record(row) for row in rows]
