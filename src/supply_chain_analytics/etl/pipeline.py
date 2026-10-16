"""M4 ETL orchestration from a registered immutable M3 archive."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import logging
from pathlib import Path
from time import perf_counter
from typing import Protocol
from uuid import UUID

import pandas as pd

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.checkpoint import accepted_digest, expected_evidence_digest, settings_digest, transformation_version
from supply_chain_analytics.etl.models import (
    Action,
    BatchStatus,
    DQEvent,
    ETLBatchError,
    ETLCheckpoint,
    ETLRecoveryError,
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

    def load_recovery_evidence(self, ingestion_run_id: UUID): ...


class _ReadOnlyReplayRepository:
    """Feed the established M4 evaluator without touching database state."""

    def __init__(self, etl_input: ETLInput) -> None:
        self.etl_input = replace(etl_input, status="RECEIVED")

    def load_input(self, ingestion_run_id: UUID) -> ETLInput:
        if ingestion_run_id != self.etl_input.ingestion_run_id:
            raise ETLRecoveryError("RUN_ID_MISMATCH", "M4 replay run identity changed")
        return self.etl_input

    def set_status(self, *args, **kwargs) -> None:
        pass

    def persist_result(self, result: ETLResult) -> None:
        pass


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
            result = self._with_checkpoint(result)
            self.repository.persist_result(result)
            self._log_result(etl_input, result)
            return result
        except ETLBatchError as exc:
            timings["total"] = perf_counter() - overall_started
            result = self._with_checkpoint(self._structural_rejection(ingestion_run_id, exc, timings))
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

    def reconstruct(self, ingestion_run_id: UUID) -> ETLResult:
        """Rebuild M4 output without writes and compare all durable evidence."""
        etl_input, checkpoint, run, persisted_dq, event_count, quarantine_count = self.repository.load_recovery_evidence(ingestion_run_id)
        if checkpoint is None:
            raise ETLRecoveryError("CHECKPOINT_MISSING", "M4 checkpoint is missing")
        if run["status"] != "TRANSFORMING" or checkpoint["batch_status"] != BatchStatus.READY_FOR_LOADING:
            raise ETLRecoveryError("RECOVERY_STATE_INVALID", "M4 run is not ready for loading")
        if checkpoint["transformation_version"] != transformation_version():
            raise ETLRecoveryError("TRANSFORMATION_CHANGED", "M4 transformation identity changed")
        if checkpoint["settings_sha256"] != settings_digest(self.settings.etl_max_quarantine_ratio):
            raise ETLRecoveryError("SETTINGS_CHANGED", "M4 settings identity changed")
        if persisted_dq != checkpoint["dq_sha256"] or event_count != checkpoint["dq_event_count"] or quarantine_count != checkpoint["quarantined_row_count"]:
            raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "Persisted M4 DQ evidence changed")
        keys = ("source_row_count", "accepted_row_count", "quarantined_row_count", "duplicate_row_count")
        if any(run[key] != checkpoint[key] for key in keys):
            raise ETLRecoveryError("RUN_COUNTS_MISMATCH", "M4 run counts differ from checkpoint")
        try:
            path = self._resolve_archive_path(etl_input.archived_path)
            self._verify_archive(path, etl_input)
            replay = ETLPipeline(self.settings, _ReadOnlyReplayRepository(etl_input))
            result = replay.run(ingestion_run_id)
            self._verify_archive(path, etl_input)
        except ETLRecoveryError:
            raise
        except Exception as exc:
            raise ETLRecoveryError("RECONSTRUCTION_FAILED", "M4 archive could not be reconstructed safely") from exc
        if result.batch_status != BatchStatus.READY_FOR_LOADING:
            raise ETLRecoveryError("RECONSTRUCTION_REJECTED", "Reconstructed M4 batch is not loadable")
        if result.checkpoint is None:
            raise ETLRecoveryError("CHECKPOINT_MISSING", "Reconstructed M4 checkpoint is missing")
        if result.checkpoint.transformation_version != checkpoint["transformation_version"]:
            raise ETLRecoveryError("TRANSFORMATION_CHANGED", "M4 transformation identity changed during reconstruction")
        if result.checkpoint.settings_sha256 != checkpoint["settings_sha256"]:
            raise ETLRecoveryError("SETTINGS_CHANGED", "M4 settings identity changed during reconstruction")
        if result.checkpoint.accepted_sha256 != checkpoint["accepted_sha256"]:
            raise ETLRecoveryError("ACCEPTED_DATA_MISMATCH", "Reconstructed accepted data changed")
        if result.checkpoint.dq_sha256 != checkpoint["dq_sha256"]:
            raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "Reconstructed DQ evidence changed")
        metrics = result.reconciliation
        if (metrics.source_rows, metrics.accepted_rows, metrics.quarantined_rows, metrics.removed_duplicate_rows) != tuple(checkpoint[key] for key in keys):
            raise ETLRecoveryError("RECONCILIATION_MISMATCH", "Reconstructed M4 counts changed")
        if run["warning_count"] != metrics.warning_count or run["error_count"] != metrics.error_count:
            raise ETLRecoveryError("RUN_COUNTS_MISMATCH", "M4 DQ counts changed")
        return result

    def _with_checkpoint(self, result: ETLResult) -> ETLResult:
        return replace(result, checkpoint=ETLCheckpoint(
            accepted_sha256=accepted_digest(result.accepted_dataframe),
            dq_sha256=expected_evidence_digest(result),
            transformation_version=transformation_version(),
            settings_sha256=settings_digest(self.settings.etl_max_quarantine_ratio),
        ))

    @staticmethod
    def _verify_archive(path: Path, etl_input: ETLInput) -> None:
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    size += len(chunk)
                    digest.update(chunk)
        except OSError as exc:
            raise ETLRecoveryError("ARCHIVE_UNAVAILABLE", "M4 archive is unavailable") from exc
        if size != etl_input.file_size_bytes or digest.hexdigest() != etl_input.checksum_sha256:
            raise ETLRecoveryError("ARCHIVE_INTEGRITY_MISMATCH", "M4 archive differs from registered source")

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
            accepted_dataframe=pd.DataFrame(columns=CANONICAL_COLUMNS).rename_axis("source_row_number"),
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

