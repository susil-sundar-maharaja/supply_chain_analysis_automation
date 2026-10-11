"""M4 ETL orchestration from a registered immutable M3 archive."""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
from time import perf_counter
from typing import Protocol
from uuid import UUID

import pandas as pd

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import (
    Action,
    BatchStatus,
    DQEvent,
    ETLBatchError,
    ETLResult,
    ETLTechnicalError,
    ReasonCode,
    Reconciliation,
    Severity,
)
from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.repository import ETLInput
from supply_chain_analytics.etl.schemas import (
    CANONICAL_COLUMNS,
    normalize_and_coerce,
    read_raw_csv,
    validate_typed_dataframe,
)


LOGGER = logging.getLogger(__name__)


class Repository(Protocol):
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


def _empty_reconciliation() -> Reconciliation:
    return Reconciliation(
        source_rows=0,
        accepted_rows=0,
        quarantined_rows=0,
        removed_duplicate_rows=0,
        accepted_source_rows=frozenset(),
        quarantined_source_rows=frozenset(),
        removed_duplicate_source_rows=frozenset(),
    )


class ETLPipeline:
    """Validate one ``RECEIVED`` ingestion run and return its M4 handoff."""

    def __init__(self, settings: Settings, repository: Repository) -> None:
        self.settings = settings
        self.repository = repository

    def run(self, ingestion_run_id: UUID) -> ETLResult:
        overall_started = perf_counter()
        etl_input = self.repository.load_input(ingestion_run_id)
        if etl_input.status != "RECEIVED":
            raise ETLBatchError(
                "INGESTION_RUN_NOT_RECEIVED",
                f"M4 requires RECEIVED status; found {etl_input.status}",
            )
        timings: dict[str, float] = {}
        try:
            archive_path = self._resolve_archive_path(etl_input.archived_path)
            self.repository.set_status(ingestion_run_id, "VALIDATING", started=True)
            started = perf_counter()
            raw = read_raw_csv(archive_path)
            timings["csv_read"] = perf_counter() - started

            started = perf_counter()
            coerced = normalize_and_coerce(raw)
            validate_typed_dataframe(coerced.dataframe)
            timings["schema_and_type_coercion"] = perf_counter() - started

            self.repository.set_status(ingestion_run_id, "TRANSFORMING")
            outcome = evaluate_quality(
                ingestion_run_id,
                raw,
                coerced.dataframe,
                coerced.invalid_type_masks,
            )
            timings.update(outcome.stage_timings_seconds)

            events = list(outcome.dq_events)
            reconciliation = outcome.reconciliation
            rejected = False
            if not reconciliation.is_balanced:
                rejected = True
                events.append(
                    self._batch_event(
                        ingestion_run_id,
                        ReasonCode.RECONCILIATION_FAILURE,
                        "Source-row reconciliation did not balance",
                    )
                )
                reconciliation = replace(
                    reconciliation, error_count=reconciliation.error_count + 1
                )
            else:
                exact_duplicate_rows = sum(
                    event.rule_code == ReasonCode.EXACT_DUPLICATE
                    for event in events
                )
                eligible_rows = reconciliation.source_rows - exact_duplicate_rows
                ratio = (
                    reconciliation.quarantined_rows / eligible_rows
                    if eligible_rows
                    else 0.0
                )
                if ratio > self.settings.etl_max_quarantine_ratio:
                    rejected = True
                    events.append(
                        self._batch_event(
                            ingestion_run_id,
                            ReasonCode.QUARANTINE_RATIO_EXCEEDED,
                            "Quarantine ratio exceeded configured maximum",
                        )
                    )
                    reconciliation = replace(
                        reconciliation, error_count=reconciliation.error_count + 1
                    )

            timings["total"] = perf_counter() - overall_started
            result = ETLResult(
                ingestion_run_id=ingestion_run_id,
                accepted_dataframe=outcome.accepted_dataframe,
                quarantined_records=outcome.quarantined_records,
                dq_events=tuple(events),
                reconciliation=reconciliation,
                stage_timings_seconds=timings,
                batch_status=(
                    BatchStatus.REJECTED
                    if rejected
                    else BatchStatus.READY_FOR_LOADING
                ),
            )
            self.repository.persist_result(result)
            self._log_result(etl_input, result)
            return result
        except ETLBatchError as exc:
            timings["total"] = perf_counter() - overall_started
            result = self._structural_rejection(ingestion_run_id, exc, timings)
            self.repository.persist_result(result)
            self._log_result(etl_input, result)
            return result
        except Exception as exc:
            try:
                self.repository.set_status(
                    ingestion_run_id,
                    "FAILED",
                    terminal=True,
                    failure_code="ETL_TECHNICAL_FAILURE",
                    failure_message="Unexpected technical ETL failure",
                )
            except Exception:
                LOGGER.exception(
                    "stage=etl_status outcome=failed failure_code=STATUS_PERSIST_FAILED",
                    extra={"run_id": str(ingestion_run_id)},
                )
            if isinstance(exc, ETLTechnicalError):
                raise
            raise ETLTechnicalError(
                "ETL_TECHNICAL_FAILURE", "Unexpected technical ETL failure"
            ) from exc

    def _resolve_archive_path(self, stored_identity: str) -> Path:
        identity = Path(stored_identity)
        if identity.is_absolute():
            raise ETLTechnicalError(
                "ARCHIVE_PATH_INVALID", "Stored archive identity must be relative"
            )
        parts = identity.parts
        relative = parts[1:] if parts and parts[0].casefold() == "archive" else parts
        root = self.settings.archive_folder.resolve()
        try:
            candidate = (root / Path(*relative)).resolve(strict=True)
        except OSError as exc:
            raise ETLTechnicalError(
                "ARCHIVE_UNAVAILABLE", "Archived CSV is unavailable"
            ) from exc
        if candidate == root or not candidate.is_relative_to(root):
            raise ETLTechnicalError(
                "ARCHIVE_PATH_INVALID", "Stored archive identity escapes archive root"
            )
        if not candidate.is_file():
            raise ETLTechnicalError(
                "ARCHIVE_UNAVAILABLE", "Archived CSV is not a regular file"
            )
        return candidate

    @staticmethod
    def _batch_event(
        ingestion_run_id: UUID, code: ReasonCode, message: str
    ) -> DQEvent:
        return DQEvent(
            ingestion_run_id=ingestion_run_id,
            source_row_number=None,
            record_type="batch",
            business_key=None,
            field_name=None,
            rule_code=code,
            issue_type=code.value,
            severity=Severity.FATAL,
            action=Action.REJECT_BATCH,
            message=message,
        )

    def _structural_rejection(
        self,
        ingestion_run_id: UUID,
        error: ETLBatchError,
        timings: dict[str, float],
    ) -> ETLResult:
        event = self._batch_event(
            ingestion_run_id,
            ReasonCode.BATCH_SCHEMA_REJECTED,
            f"{error.code}: {error.safe_message}",
        )
        reconciliation = replace(_empty_reconciliation(), error_count=1)
        return ETLResult(
            ingestion_run_id=ingestion_run_id,
            accepted_dataframe=pd.DataFrame(columns=CANONICAL_COLUMNS),
            quarantined_records=(),
            dq_events=(event,),
            reconciliation=reconciliation,
            stage_timings_seconds=timings,
            batch_status=BatchStatus.REJECTED,
        )

    @staticmethod
    def _log_result(etl_input: ETLInput, result: ETLResult) -> None:
        metrics = result.reconciliation
        for stage, elapsed in result.stage_timings_seconds.items():
            LOGGER.info(
                "stage=etl_timing etl_stage=%s elapsed_seconds=%.6f",
                stage,
                elapsed,
                extra={"run_id": str(result.ingestion_run_id)},
            )
        LOGGER.info(
            "stage=etl outcome=%s archive_checksum=%s source=%s accepted=%s "
            "quarantined=%s duplicates=%s corrections=%s warnings=%s outliers=%s "
            "elapsed_seconds=%.6f",
            result.batch_status.value,
            etl_input.checksum_sha256[:12],
            metrics.source_rows,
            metrics.accepted_rows,
            metrics.quarantined_rows,
            metrics.removed_duplicate_rows,
            metrics.correction_count,
            metrics.warning_count,
            metrics.outlier_flag_count,
            result.stage_timings_seconds.get("total", 0.0),
            extra={"run_id": str(result.ingestion_run_id)},
        )

