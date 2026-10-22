"""PostgreSQL operational-evidence boundary for M4 ETL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterator
from uuid import UUID

from sqlalchemy import Engine, insert, select, text

from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.checkpoint import accepted_digest, evidence_digest, expected_evidence_digest
from supply_chain_analytics.etl.models import BatchStatus, ETLBatchError, ETLRecoveryError, ETLResult, ETLTechnicalError

if TYPE_CHECKING:
    from supply_chain_analytics.etl.batch_pipeline import BatchHandoff


_V1_CHECKPOINT_COLUMNS = (
    "ingestion_run_id", "accepted_sha256", "dq_sha256", "transformation_version",
    "settings_sha256", "batch_status", "source_row_count", "accepted_row_count",
    "quarantined_row_count", "duplicate_row_count", "dq_event_count", "created_at",
)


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

    @staticmethod
    def _v1_checkpoint_query(ingestion_run_id: UUID):
        """Select only columns present at the d4f82c9a17b3 v1 schema."""
        return select(*(tables.etl_checkpoints.c[name] for name in _V1_CHECKPOINT_COLUMNS)).where(
            tables.etl_checkpoints.c.ingestion_run_id == ingestion_run_id
        )

    @staticmethod
    def _require_batch_schema(connection) -> None:
        """Fail before v2 accesses columns or writes evidence on an old schema."""
        ready = connection.scalar(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'ops' AND table_name = 'etl_checkpoints' "
            "AND column_name = 'invalid_mask_order') "
            "AND EXISTS (SELECT 1 FROM pg_constraint "
            "WHERE conrelid = to_regclass('ops.etl_checkpoints') "
            "AND conname LIKE '%v2_mask_order') "
            "AND EXISTS (SELECT 1 FROM pg_indexes "
            "WHERE schemaname = 'ops' AND tablename = 'quarantined_records' "
            "AND indexname = 'ix_quarantined_records_run_quarantine_id') "
            "AND EXISTS (SELECT 1 FROM pg_indexes "
            "WHERE schemaname = 'ops' AND tablename = 'data_quality_events' "
            "AND indexname = 'ix_data_quality_events_run_event_id')"
        ))
        if not ready:
            raise ETLTechnicalError(
                "V2_SCHEMA_NOT_READY",
                "O3-A checkpoint schema is missing; apply reviewed migration 6b4e0f9d2a31 before v2 processing",
            )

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

    def begin_batch_validation(self, ingestion_run_id: UUID) -> str:
        """Claim a RECEIVED v2 run under its row lock without regressing its state."""
        with self.engine.begin() as connection:
            row = connection.execute(
                select(tables.ingestion_runs.c.status)
                .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
                .with_for_update()
            ).one_or_none()
            if row is None:
                raise ETLTechnicalError("RUN_NOT_FOUND", "M4 run does not exist")
            if row.status == "RECEIVED":
                connection.execute(
                    tables.ingestion_runs.update()
                    .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
                    .values(status="VALIDATING", started_at=datetime.now(timezone.utc))
                )
                return "VALIDATING"
            return row.status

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
                self._v1_checkpoint_query(result.ingestion_run_id)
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
                self._v1_checkpoint_query(ingestion_run_id)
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

    def persist_batch_result(self, result: BatchHandoff) -> None:
        """Commit v2 checkpoint and generated DQ in one run-locked transaction."""
        from supply_chain_analytics.etl.batch_checkpoint import (
            scratch_evidence_digest, stream_accepted_digest,
            transformation_version_v2, validate_mask_order,
        )

        checkpoint = result.checkpoint
        metrics = result.reconciliation
        order = validate_mask_order(checkpoint.invalid_mask_order)
        if (
            checkpoint.accepted_sha256 != stream_accepted_digest(result.iter_accepted_chunks())
            or checkpoint.dq_sha256 != scratch_evidence_digest(result.workspace)
            or checkpoint.transformation_version != transformation_version_v2(result.ingestion_run_id, order)
            or not metrics.is_balanced
        ):
            raise ETLTechnicalError("CHECKPOINT_INVALID", "Batch result differs from its checkpoint")
        values = {
            "ingestion_run_id": result.ingestion_run_id,
            "accepted_sha256": checkpoint.accepted_sha256,
            "dq_sha256": checkpoint.dq_sha256,
            "transformation_version": checkpoint.transformation_version,
            "settings_sha256": checkpoint.settings_sha256,
            "invalid_mask_order": list(order),
            "batch_status": result.batch_status.value,
            "source_row_count": metrics.source_rows,
            "accepted_row_count": metrics.accepted_rows,
            "quarantined_row_count": metrics.quarantined_rows,
            "duplicate_row_count": metrics.removed_duplicate_rows,
            "dq_event_count": checkpoint.dq_event_count,
        }
        try:
            with self.engine.begin() as connection:
                self._require_batch_schema(connection)
                run = connection.execute(
                    select(tables.ingestion_runs.c.status)
                    .where(tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id)
                    .with_for_update()
                ).one_or_none()
                if run is None:
                    raise ETLTechnicalError("RUN_NOT_FOUND", "M4 run does not exist")
                existing = connection.execute(
                    select(tables.etl_checkpoints).where(
                        tables.etl_checkpoints.c.ingestion_run_id == result.ingestion_run_id
                    )
                ).mappings().one_or_none()
                if existing is not None:
                    self._verify_batch_rows(connection, result, existing)
                    return
                if run.status not in {"RECEIVED", "VALIDATING", "TRANSFORMING"}:
                    raise ETLTechnicalError("RUN_STATE_INVALID", "M4 run cannot accept a checkpoint")
                if self._batch_evidence_exists(connection, result.ingestion_run_id):
                    raise ETLTechnicalError("PARTIAL_EVIDENCE", "DQ rows exist without a checkpoint")
                connection.execute(insert(tables.etl_checkpoints).values(**values))
                connection.execute(text(
                    "CREATE TEMP TABLE m4_quarantine_map (source_row_number bigint PRIMARY KEY, "
                    "quarantine_id bigint NOT NULL) ON COMMIT DROP"
                ))
                self._insert_batch_quarantines(connection, result)
                self._insert_batch_events(connection, result)
                fatal = next((event for event in result.iter_events() if event.severity.value == "FATAL"), None)
                connection.execute(
                    tables.ingestion_runs.update()
                    .where(tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id)
                    .values(
                        status="REJECTED" if result.batch_status == BatchStatus.REJECTED else "TRANSFORMING",
                        completed_at=datetime.now(timezone.utc) if result.batch_status == BatchStatus.REJECTED else None,
                        source_row_count=metrics.source_rows,
                        accepted_row_count=metrics.accepted_rows,
                        quarantined_row_count=metrics.quarantined_rows,
                        duplicate_row_count=metrics.removed_duplicate_rows,
                        warning_count=metrics.warning_count,
                        error_count=metrics.error_count,
                        failure_code=fatal.rule_code.value if fatal else None,
                        failure_message=fatal.message if fatal else None,
                    )
                )
                self._verify_batch_rows(connection, result, values)
        except (ETLTechnicalError, ETLRecoveryError):
            raise
        except Exception as exc:
            # Commit may have succeeded while its acknowledgement was lost. A fresh
            # snapshot establishes whether a retry is already complete.
            try:
                self.verify_batch_recovery(result)
                return
            except Exception:
                raise ETLTechnicalError(
                    "CHECKPOINT_COMMIT_UNKNOWN", "Checkpoint outcome is uncertain; retry requires durable-state inspection"
                ) from exc

    @staticmethod
    def _bounded_pages(records: Iterator[dict[str, object]]) -> Iterator[list[dict[str, object]]]:
        from supply_chain_analytics.etl.batch_checkpoint import (
            MAX_CANONICAL_RECORD_BYTES, _bounded_v2_json, _text_chars,
        )
        from supply_chain_analytics.etl.checkpoint import _scalar

        page: list[dict[str, object]] = []
        size = 0
        for record in records:
            payload = {key: value for key, value in record.items() if key != "ingestion_run_id"}
            if _text_chars(payload) > MAX_CANONICAL_RECORD_BYTES:
                raise ETLTechnicalError(
                    "CHECKPOINT_RECORD_TOO_LARGE", "V2 database record exceeds the safe insert limit"
                )
            length = len(_bounded_v2_json({key: _scalar(value) for key, value in payload.items()}))
            if page and (len(page) == 128 or size + length > 1024 * 1024):
                yield page
                page, size = [], 0
            page.append(record)
            size += length
            if size >= 1024 * 1024:
                yield page
                page, size = [], 0
        if page:
            yield page

    def _insert_batch_quarantines(self, connection, result: BatchHandoff) -> None:
        def records() -> Iterator[dict[str, object]]:
            for record in result.iter_quarantines():
                yield {
                    "ingestion_run_id": record.ingestion_run_id,
                    "source_row_number": record.source_row_number,
                    "record_type": record.record_type,
                    "business_key": record.business_key,
                    "raw_record": dict(record.raw_record),
                    "reason_code": record.reason_code.value,
                    "reason_message": record.reason_message,
                    "resolution_status": record.resolution_status,
                }

        for page in self._bounded_pages(records()):
            rows = connection.execute(
                insert(tables.quarantined_records).returning(
                    tables.quarantined_records.c.source_row_number,
                    tables.quarantined_records.c.quarantine_id,
                ),
                page,
            )
            mapping = rows.mappings().fetchmany(128)
            if len(mapping) != len(page):
                raise ETLTechnicalError("QUARANTINE_INSERT_MISMATCH", "Quarantine insert count differs")
            connection.execute(
                text("INSERT INTO pg_temp.m4_quarantine_map VALUES (:source_row_number, :quarantine_id)"),
                [dict(row) for row in mapping],
            )

    def _insert_batch_events(self, connection, result: BatchHandoff) -> None:
        def records() -> Iterator[dict[str, object]]:
            for event, quarantine_source in result.iter_event_evidence():
                quarantine_id = None
                if quarantine_source is not None:
                    quarantine_id = connection.scalar(
                        text("SELECT quarantine_id FROM pg_temp.m4_quarantine_map "
                             "WHERE source_row_number = :source_row_number"),
                        {"source_row_number": quarantine_source},
                    )
                    if quarantine_id is None or event.source_row_number != quarantine_source:
                        raise ETLTechnicalError("QUARANTINE_LINK_MISMATCH", "DQ quarantine link is missing")
                yield {
                    "ingestion_run_id": event.ingestion_run_id,
                    "quarantine_id": quarantine_id,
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

        for page in self._bounded_pages(records()):
            # Individual inserts keep event_id order identical to generation order.
            for record in page:
                connection.execute(insert(tables.data_quality_events).values(**record))

    @staticmethod
    def _batch_evidence_exists(connection, run_id: UUID) -> bool:
        for table in (tables.quarantined_records, tables.data_quality_events):
            if connection.execute(
                select(table.c.ingestion_run_id)
                .where(table.c.ingestion_run_id == run_id).limit(1)
            ).first() is not None:
                return True
        return False

    def load_batch_checkpoint(self, ingestion_run_id: UUID):
        """Read v2 header without loading run-wide DQ rows into Python."""
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            self._require_batch_schema(connection)
            joined = connection.execute(
                select(
                    tables.ingestion_runs, tables.ingestion_files.c.archived_path,
                    tables.ingestion_files.c.checksum_sha256, tables.ingestion_files.c.file_size_bytes,
                )
                .join(tables.ingestion_files, tables.ingestion_runs.c.file_id == tables.ingestion_files.c.file_id)
                .where(tables.ingestion_runs.c.ingestion_run_id == ingestion_run_id)
            ).mappings().one_or_none()
            if joined is None:
                raise ETLRecoveryError("RUN_NOT_FOUND", "M4 run or archived source is missing")
            checkpoint = connection.execute(
                select(tables.etl_checkpoints).where(
                    tables.etl_checkpoints.c.ingestion_run_id == ingestion_run_id
                )
            ).mappings().one_or_none()
            if checkpoint is None and self._batch_evidence_exists(connection, ingestion_run_id):
                raise ETLRecoveryError("PARTIAL_EVIDENCE", "DQ rows exist without a checkpoint")
            etl_input = ETLInput(
                ingestion_run_id, joined["file_id"], joined["status"],
                joined["archived_path"], joined["checksum_sha256"],
                joined["file_size_bytes"],
            )
            return etl_input, dict(checkpoint) if checkpoint else None, dict(joined)

    def verify_batch_recovery(self, result: BatchHandoff) -> None:
        """Compare every persisted v2 row against replay within one PG snapshot."""
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            self._require_batch_schema(connection)
            checkpoint = connection.execute(
                select(tables.etl_checkpoints).where(
                    tables.etl_checkpoints.c.ingestion_run_id == result.ingestion_run_id
                )
            ).mappings().one_or_none()
            if checkpoint is None:
                raise ETLRecoveryError("CHECKPOINT_MISSING", "M4 v2 checkpoint is missing")
            self._verify_batch_rows(connection, result, checkpoint)

    @staticmethod
    def _verify_batch_rows(connection, result: BatchHandoff, checkpoint) -> None:
        from supply_chain_analytics.etl.batch_checkpoint import (
            EVENT_FIELDS, QUARANTINE_FIELDS, canonical_record, event_record,
            quarantine_record,
        )

        m = result.reconciliation
        c = result.checkpoint
        expected = {
            "accepted_sha256": c.accepted_sha256,
            "dq_sha256": c.dq_sha256,
            "transformation_version": c.transformation_version,
            "settings_sha256": c.settings_sha256,
            "invalid_mask_order": list(c.invalid_mask_order),
            "batch_status": result.batch_status.value,
            "source_row_count": m.source_rows,
            "accepted_row_count": m.accepted_rows,
            "quarantined_row_count": m.quarantined_rows,
            "duplicate_row_count": m.removed_duplicate_rows,
            "dq_event_count": c.dq_event_count,
        }
        if any(checkpoint[key] != value for key, value in expected.items()):
            raise ETLRecoveryError("CHECKPOINT_MISMATCH", "Persisted v2 checkpoint metadata differs")
        run = connection.execute(
            select(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id
            )
        ).mappings().one_or_none()
        if run is None or any(run[key] != value for key, value in {
            "status": "REJECTED" if result.batch_status == BatchStatus.REJECTED else "TRANSFORMING",
            "source_row_count": m.source_rows,
            "accepted_row_count": m.accepted_rows,
            "quarantined_row_count": m.quarantined_rows,
            "duplicate_row_count": m.removed_duplicate_rows,
            "warning_count": m.warning_count,
            "error_count": m.error_count,
        }.items()):
            raise ETLRecoveryError("RUN_COUNTS_MISMATCH", "Persisted run counts differ")
        source = connection.execute(
            select(
                tables.ingestion_runs.c.file_id,
                tables.ingestion_files.c.archived_path,
                tables.ingestion_files.c.checksum_sha256,
                tables.ingestion_files.c.file_size_bytes,
            )
            .join(tables.ingestion_files, tables.ingestion_runs.c.file_id == tables.ingestion_files.c.file_id)
            .where(tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id)
        ).mappings().one_or_none()
        if source is None or any(source[key] != value for key, value in {
            "file_id": result.etl_input.file_id,
            "archived_path": result.etl_input.archived_path,
            "checksum_sha256": result.etl_input.checksum_sha256,
            "file_size_bytes": result.etl_input.file_size_bytes,
        }.items()):
            raise ETLRecoveryError("ARCHIVE_IDENTITY_MISMATCH", "Persisted archive identity differs")
        q = tables.quarantined_records
        last = 0
        count = 0
        expected_quarantines = iter(result.iter_quarantines())
        while True:
            row = connection.execute(
                select(q).where(q.c.ingestion_run_id == result.ingestion_run_id, q.c.quarantine_id > last)
                .order_by(q.c.quarantine_id).limit(1)
            ).mappings().one_or_none()
            if row is None:
                break
            item = next(expected_quarantines, None)
            db_record = {key: row[key] for key in QUARANTINE_FIELDS}
            if item is None or canonical_record(db_record, QUARANTINE_FIELDS) != canonical_record(
                quarantine_record(item), QUARANTINE_FIELDS
            ):
                raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "Quarantine evidence differs")
            last = row["quarantine_id"]
            count += 1
        if next(expected_quarantines, None) is not None or count != m.quarantined_rows:
            raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "Quarantine count differs")
        e = tables.data_quality_events
        last = 0
        count = 0
        expected_events = iter(result.iter_event_evidence())
        while True:
            row = connection.execute(
                select(
                    *(e.c[key] for key in EVENT_FIELDS if key != "quarantine_source_row"),
                    q.c.source_row_number.label("quarantine_source_row"),
                    q.c.ingestion_run_id.label("quarantine_run_id"),
                    e.c.quarantine_id,
                    e.c.event_id,
                )
                .select_from(e.outerjoin(q, e.c.quarantine_id == q.c.quarantine_id))
                .where(e.c.ingestion_run_id == result.ingestion_run_id, e.c.event_id > last)
                .order_by(e.c.event_id).limit(1)
            ).mappings().one_or_none()
            if row is None:
                break
            item = next(expected_events, None)
            db_record = {key: row[key] for key in EVENT_FIELDS}
            if (
                item is None
                or (row["quarantine_id"] is not None
                    and row["quarantine_source_row"] is None)
                or (row["quarantine_source_row"] is not None
                    and row["quarantine_run_id"] != result.ingestion_run_id)
                or canonical_record(db_record, EVENT_FIELDS) != canonical_record(
                    event_record(item[0], item[1]), EVENT_FIELDS
                )
            ):
                raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "Ordered DQ event differs")
            last = row["event_id"]
            count += 1
        if next(expected_events, None) is not None or count != c.dq_event_count:
            raise ETLRecoveryError("DQ_EVIDENCE_MISMATCH", "DQ event count differs")

