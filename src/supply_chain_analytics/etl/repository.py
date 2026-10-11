"""PostgreSQL operational-evidence boundary for M4 ETL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import Engine, insert, select

from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.models import BatchStatus, ETLBatchError, ETLResult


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
        quarantine_ids: dict[int, int] = {}
        with self.engine.begin() as connection:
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
            metrics = result.reconciliation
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

