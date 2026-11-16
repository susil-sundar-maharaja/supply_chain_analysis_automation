"""Compatibility shim for retired PostgreSQL ingestion repository."""

from __future__ import annotations

from typing import Any
from supply_chain_analytics.ingestion.contracts import FileRecord, RunRecord

__all__ = ["FileRecord", "RunRecord", "IngestionRepository", "_file_record", "_run_record"]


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
    """Retired PostgreSQL repository compatibility shim."""

    def __init__(self, *args, **kwargs) -> None:
        raise RuntimeError("PostgreSQL ingestion repository is retired; SQLite is authoritative.")
