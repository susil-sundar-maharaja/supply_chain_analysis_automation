"""PostgreSQL operational-evidence boundary for M4 ETL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import Engine, insert, select

from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.checkpoint import accepted_digest, evidence_digest, expected_evidence_digest
from supply_chain_analytics.etl.models import BatchStatus, ETLBatchError, ETLRecoveryError, ETLResult, ETLTechnicalError


@dataclass(frozen=True)
class ETLInput:
    ingestion_run_id: UUID
    file_id: UUID
    status: str
    archived_path: str
    checksum_sha256: str
    file_size_bytes: int


class ETLRepository:
    """Reads M3 handoff metadata and writes only ``ops`` M4 evidence."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def load_input(self, ingestion_run_id: UUID) -> ETLInput:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(
                    tables.ingestion_runs.c.ingestion_run_id,
                    tables.ingestion_runs.c.file_id,
                    tables.ingestion_runs.c.status,
                    tables.ingestion_files.c.archived_path,
                    tables.ingestion_files.c.checksum_sha256,
                    tables.ingestion_files.c.file_size_bytes,
                )
                .join(
                    tables.ingestion_files,
                    tables.ingestion_runs.c.file_id == tables.ingestion_files.c.file_id,
                )
                .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
            ).mappings().one_or_none()
        if row is None or row.file_id is None:
            raise ETLBatchError(
                "INGESTION_RUN_NOT_READY",
                "Ingestion run does not reference an archived canonical file",
            )
        return ETLInput(
            ingestion_run_id=row.ingestion_run_id,
            file_id=row.file_id,
            status=row.status,
            archived_path=row.archived_path,
            checksum_sha256=row.checksum_sha256,
            file_size_bytes=row.file_size_bytes,
        )

    def set_status(
        self,
        ingestion_run_id: UUID,
        status: str,
        *,
        started: bool = False,
        terminal: bool = False,
        failure_code: str | None = None,
        failure_message: str | None = None,
    ) -> None:
        values: dict[str, object] = {
            "status": status,
            "failure_code": failure_code,
            "failure_message": failure_message,
            "completed_at": datetime.now(timezone.utc) if terminal else None,
        }
        if started:
            values["started_at"] = datetime.now(timezone.utc)
        with self.engine.begin() as connection:
            connection.execute(
                tables.ingestion_runs.update()
                .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
                .values(**values)
            )

    def persist_result(self, result: ETLResult) -> None:
        """Persist quarantine, DQ events, counts, and final M4 handoff atomically."""
        checkpoint = result.checkpoint
        if checkpoint is None:
            raise ETLTechnicalError("CHECKPOINT_REQUIRED", "M4 result lacks a checkpoint")
        if checkpoint.accepted_sha256 != accepted_digest(result.accepted_dataframe) or checkpoint.dq_sha256 != expected_evidence_digest(result):
            raise ETLTechnicalError("CHECKPOINT_INVALID", "M4 result differs from its checkpoint")
        metrics = result.reconciliation
        checkpoint_values = {
            "ingestion_run_id": result.ingestion_run_id,
            "accepted_sha256": checkpoint.accepted_sha256,
            "dq_sha256": checkpoint.dq_sha256,
            "transformation_version": checkpoint.transformation_version,
            "settings_sha256": checkpoint.settings_sha256,
            "batch_status": result.batch_status.value,
            "source_row_count": metrics.source_rows,
            "accepted_row_count": metrics.accepted_rows,
            "quarantined_row_count": metrics.quarantined_rows,
            "duplicate_row_count": metrics.removed_duplicate_rows,
            "dq_event_count": len(result.dq_events),
        }
        quarantine_ids: dict[int, int] = {}
        with self.engine.begin() as connection:
            run = connection.execute(
                select(tables.ingestion_runs.c.status)
                .where(tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id)
                .with_for_update()
            ).one_or_none()
            if run is None:
                raise ETLTechnicalError("RUN_NOT_FOUND", "M4 run does not exist")
            existing = connection.execute(
                select(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == result.ingestion_run_id)
            ).mappings().one_or_none()
            if existing is not None:
                if all(existing[key] == value for key, value in checkpoint_values.items()):
                    return
                raise ETLTechnicalError("CHECKPOINT_CONFLICT", "M4 checkpoint already exists with different evidence")
            if run.status not in {"RECEIVED", "VALIDATING", "TRANSFORMING"}:
                raise ETLTechnicalError("RUN_STATE_INVALID", "M4 run cannot accept a new checkpoint")
            connection.execute(insert(tables.etl_checkpoints).values(**checkpoint_values))
            for record in result.quarantined_records:
                quarantine_id = connection.scalar(
                    insert(tables.quarantined_records)
                    .values(
                        ingestion_run_id=record.ingestion_run_id,
                        source_row_number=record.source_row_number,
                        record_type=record.record_type,
                        business_key=record.business_key,
                        raw_record=dict(record.raw_record),
                        reason_code=record.reason_code.value,
                        reason_message=record.reason_message,
                        resolution_status=record.resolution_status,
                    )
                    .returning(tables.quarantined_records.c.quarantine_id)
                )
                quarantine_ids[record.source_row_number] = int(quarantine_id)

            if result.dq_events:
                connection.execute(
                    insert(tables.data_quality_events),
                    [
                        {
                            "ingestion_run_id": event.ingestion_run_id,
                            "quarantine_id": quarantine_ids.get(event.source_row_number),
                            "source_row_number": event.source_row_number,
                            "record_type": event.record_type,
                            "business_key": event.business_key,
                            "field_name": event.field_name,
                            "rule_code": event.rule_code.value,
                            "issue_type": event.issue_type,
                            "severity": event.severity.value,
                            "action": event.action.value,
                            "before_value": event.before_value,
                            "after_value": event.after_value,
                            "message": event.message,
                        }
                        for event in result.dq_events
                    ],
                )

            rejected = result.batch_status == BatchStatus.REJECTED
            fatal_event = next(
                (event for event in result.dq_events if event.severity.value == "FATAL"),
                None,
            )
            connection.execute(
                tables.ingestion_runs.update()
                .where(
                    tables.ingestion_runs.c.ingestion_run_id
                    == result.ingestion_run_id
                )
                .values(
                    status="REJECTED" if rejected else "TRANSFORMING",
                    completed_at=datetime.now(timezone.utc) if rejected else None,
                    source_row_count=metrics.source_rows,
                    accepted_row_count=metrics.accepted_rows,
                    quarantined_row_count=metrics.quarantined_rows,
                    duplicate_row_count=metrics.removed_duplicate_rows,
                    warning_count=metrics.warning_count,
                    error_count=metrics.error_count,
                    failure_code=(fatal_event.rule_code.value if fatal_event else None),
                    failure_message=(fatal_event.message if fatal_event else None),
                )
            )

    def load_recovery_evidence(self, ingestion_run_id: UUID):
        """Read one consistent database snapshot; never insert or update DQ."""
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            joined = connection.execute(
                select(tables.ingestion_runs, tables.ingestion_files.c.archived_path,
                       tables.ingestion_files.c.checksum_sha256, tables.ingestion_files.c.file_size_bytes)
                .join(tables.ingestion_files, tables.ingestion_runs.c.file_id == tables.ingestion_files.c.file_id)
                .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
            ).mappings().one_or_none()
            if joined is None:
                raise ETLRecoveryError("RUN_NOT_FOUND", "M4 run or archived source is missing")
            etl_input = ETLInput(
                ingestion_run_id=ingestion_run_id,
                file_id=joined["file_id"],
                status=joined["status"],
                archived_path=joined["archived_path"],
                checksum_sha256=joined["checksum_sha256"],
                file_size_bytes=joined["file_size_bytes"],
            )
            checkpoint = connection.execute(
                select(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == ingestion_run_id)
            ).mappings().one_or_none()
            quarantines = connection.execute(
                select(tables.quarantined_records).where(tables.quarantined_records.c.ingestion_run_id == ingestion_run_id)
            ).mappings().all()
            events = connection.execute(
                select(tables.data_quality_events).where(tables.data_quality_events.c.ingestion_run_id == ingestion_run_id)
            ).mappings().all()
        quarantine_rows = {row["quarantine_id"]: row["source_row_number"] for row in quarantines}
        event_records = [
            {
                **{key: row[key] for key in ("source_row_number", "record_type", "business_key", "field_name", "rule_code", "issue_type", "severity", "action", "before_value", "after_value", "message")},
                "quarantine_source_row": quarantine_rows.get(row["quarantine_id"], -1) if row["quarantine_id"] is not None else None,
            }
            for row in events
        ]
        quarantine_records = [
            {key: row[key] for key in ("source_row_number", "record_type", "business_key", "raw_record", "reason_code", "reason_message", "resolution_status")}
            for row in quarantines
        ]
        return etl_input, checkpoint, joined, evidence_digest(event_records, quarantine_records), len(events), len(quarantines)

