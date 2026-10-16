"""Controlled M4 ETL result and data-quality contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping
from uuid import UUID

import pandas as pd


class ReasonCode(StrEnum):
    MISSING_CRITICAL_FIELD = "MISSING_CRITICAL_FIELD"
    KPI_FIELD_MISSING = "KPI_FIELD_MISSING"
    INVALID_TYPE = "INVALID_TYPE"
    INVALID_RANGE = "INVALID_RANGE"
    BUSINESS_RULE_VIOLATION = "BUSINESS_RULE_VIOLATION"
    EXACT_DUPLICATE = "EXACT_DUPLICATE"
    DUPLICATE_BUSINESS_KEY = "DUPLICATE_BUSINESS_KEY"
    CONFLICTING_BUSINESS_KEY = "CONFLICTING_BUSINESS_KEY"
    DERIVED_VALUE_MISMATCH = "DERIVED_VALUE_MISMATCH"
    OUTLIER_FLAG = "OUTLIER_FLAG"
    SAFE_CORRECTION = "SAFE_CORRECTION"
    DELAY_REASON_INCONSISTENT = "DELAY_REASON_INCONSISTENT"
    BATCH_SCHEMA_REJECTED = "BATCH_SCHEMA_REJECTED"
    QUARANTINE_RATIO_EXCEEDED = "QUARANTINE_RATIO_EXCEEDED"
    RECONCILIATION_FAILURE = "RECONCILIATION_FAILURE"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    FATAL = "FATAL"


class Action(StrEnum):
    ACCEPT = "ACCEPT"
    CORRECT = "CORRECT"
    FLAG = "FLAG"
    EXCLUDE_KPI = "EXCLUDE_KPI"
    REMOVE_DUPLICATE = "REMOVE_DUPLICATE"
    QUARANTINE = "QUARANTINE"
    REJECT_BATCH = "REJECT_BATCH"


class BatchStatus(StrEnum):
    READY_FOR_LOADING = "READY_FOR_LOADING"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class DQEvent:
    ingestion_run_id: UUID
    source_row_number: int | None
    record_type: str
    business_key: str | None
    field_name: str | None
    rule_code: ReasonCode
    issue_type: str
    severity: Severity
    action: Action
    before_value: Any = None
    after_value: Any = None
    message: str | None = None


@dataclass(frozen=True)
class QuarantineRecord:
    ingestion_run_id: UUID
    source_row_number: int
    record_type: str
    business_key: str | None
    raw_record: Mapping[str, Any]
    reason_code: ReasonCode
    reason_message: str
    resolution_status: str = "UNRESOLVED"


@dataclass(frozen=True)
class Reconciliation:
    source_rows: int
    accepted_rows: int
    quarantined_rows: int
    removed_duplicate_rows: int
    accepted_source_rows: frozenset[int] = field(repr=False)
    quarantined_source_rows: frozenset[int] = field(repr=False)
    removed_duplicate_source_rows: frozenset[int] = field(repr=False)
    warning_count: int = 0
    error_count: int = 0
    correction_count: int = 0
    outlier_flag_count: int = 0

    @property
    def is_balanced(self) -> bool:
        count_balanced = self.source_rows == (
            self.accepted_rows + self.quarantined_rows + self.removed_duplicate_rows
        )
        pairwise_disjoint = not (
            self.accepted_source_rows & self.quarantined_source_rows
            or self.accepted_source_rows & self.removed_duplicate_source_rows
            or self.quarantined_source_rows & self.removed_duplicate_source_rows
        )
        union = (
            self.accepted_source_rows
            | self.quarantined_source_rows
            | self.removed_duplicate_source_rows
        )
        expected = frozenset(range(2, self.source_rows + 2))
        return count_balanced and pairwise_disjoint and union == expected


@dataclass(frozen=True)
class ETLCheckpoint:
    accepted_sha256: str
    dq_sha256: str
    transformation_version: str
    settings_sha256: str


@dataclass(frozen=True)
class ETLResult:
    ingestion_run_id: UUID
    accepted_dataframe: pd.DataFrame
    quarantined_records: tuple[QuarantineRecord, ...]
    dq_events: tuple[DQEvent, ...]
    reconciliation: Reconciliation
    stage_timings_seconds: Mapping[str, float]
    batch_status: BatchStatus
    checkpoint: ETLCheckpoint | None = None


class ETLBatchError(RuntimeError):
    """Fatal deterministic batch failure with a stable safe code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class ETLTechnicalError(RuntimeError):
    """Unexpected filesystem, database, or runtime ETL failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class ETLRecoveryError(RuntimeError):
    """Read-only replay failed a durable safety check."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message

