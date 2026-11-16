"""Compatibility shim for retired PostgreSQL loading repository."""

from __future__ import annotations

from dataclasses import dataclass

from supply_chain_analytics.loading.contracts import (
    DATABASE_SPECS,
    FK_REQUIREMENTS,
    SPEC_BY_NAME,
    DatabaseTableSpec,
    _spec,
)
from supply_chain_analytics.loading.models import TableLoadResult

__all__ = [
    "DatabaseTableSpec",
    "DATABASE_SPECS",
    "SPEC_BY_NAME",
    "FK_REQUIREMENTS",
    "_spec",
    "RepositoryLoadOutcome",
    "LoadingRepository",
]


@dataclass(frozen=True)
class RepositoryLoadOutcome:
    table_results: tuple[TableLoadResult, ...]
    staging_seconds: float
    conflict_validation_seconds: float
    merge_seconds: float
    reconciliation_seconds: float


class LoadingRepository:
    """Retired PostgreSQL loading repository compatibility shim."""

    def __init__(self, *args, **kwargs) -> None:
        raise RuntimeError("PostgreSQL loading repository is retired; SQLite is authoritative.")
