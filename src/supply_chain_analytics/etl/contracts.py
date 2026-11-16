"""Backend-neutral M4 input and repository persistence contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from supply_chain_analytics.etl.batch_pipeline import BatchHandoff
    from supply_chain_analytics.etl.models import ETLResult


@dataclass(frozen=True)
class ETLInput:
    ingestion_run_id: UUID
    file_id: UUID
    status: str
    archived_path: str
    checksum_sha256: str
    file_size_bytes: int


class ETLRepositoryProtocol(Protocol):
    """Existing full-frame pipeline persistence boundary."""

    def load_input(self, ingestion_run_id: UUID) -> ETLInput: ...

    def set_status(
        self,
        ingestion_run_id: UUID,
        status: str,
        *,
        started: bool = False,
        terminal: bool = False,
        failure_code: str | None = None,
        failure_message: str | None = None,
    ) -> None: ...

    def persist_result(self, result: ETLResult) -> None: ...

    def load_recovery_evidence(self, ingestion_run_id: UUID): ...


class BatchETLRepositoryProtocol(Protocol):
    """Existing bounded pipeline persistence and reconstruction boundary."""

    def load_input(self, ingestion_run_id: UUID) -> ETLInput: ...

    def begin_batch_validation(self, ingestion_run_id: UUID) -> str: ...

    def load_batch_checkpoint(self, ingestion_run_id: UUID): ...

    def persist_batch_result(self, result: BatchHandoff) -> None: ...

    def verify_batch_recovery(self, result: BatchHandoff) -> None: ...
