"""Immutable public contracts and controlled errors for M5 loading."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


class LoadError(RuntimeError):
    """Base error with a stable safe failure code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class LoadContractError(LoadError):
    """The M4 handoff or relational representation violates the M5 contract."""


class LoadConflictError(LoadError):
    """Existing authoritative data conflicts with the accepted M4 input."""


class LoadTechnicalError(LoadError):
    """A database or unexpected technical failure prevented loading."""


@dataclass(frozen=True)
class TableLoadResult:
    table_name: str
    candidate_rows: int
    unique_rows: int
    inserted: int
    updated: int
    existing: int
    conflicts: int

    @property
    def is_reconciled(self) -> bool:
        return self.conflicts == 0 and self.unique_rows == (
            self.inserted + self.updated + self.existing
        )


@dataclass(frozen=True)
class LoadTimings:
    mapping: float = 0.0
    staging: float = 0.0
    conflict_validation: float = 0.0
    merge: float = 0.0
    reconciliation: float = 0.0


@dataclass(frozen=True)
class LoadResult:
    ingestion_run_id: UUID
    status: str
    source_accepted_rows: int
    table_results: tuple[TableLoadResult, ...]
    inserted_total: int
    updated_total: int
    existing_total: int
    elapsed_seconds: float
    reconciliation_passed: bool
    already_loaded: bool
    timings: LoadTimings = LoadTimings()
