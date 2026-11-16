"""Database-neutral file and run records shared by ingestion adapters."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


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


# Apply after dataclass creation so annotation processing uses this neutral module.
# Both legacy re-exports point to these exact classes, preserving existing pickles.
FileRecord.__module__ = "supply_chain_analytics.ingestion.repository"
RunRecord.__module__ = "supply_chain_analytics.ingestion.repository"
