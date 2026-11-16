"""SQLite M4 operational evidence, supporting existing v1 and v2 handoffs.

No ETL rule or loading implementation lives here. Checkpoint, DQ, quarantine,
counts and status are persisted in one immediate transaction.
"""
from __future__ import annotations

from typing import TYPE_CHECKING
from contextlib import ExitStack
from itertools import zip_longest
import json
from uuid import UUID

from supply_chain_analytics.etl.models import BatchStatus, ETLTechnicalError, ETLRecoveryError, ETLBatchError, ETLResult
from supply_chain_analytics.etl.contracts import ETLInput
from supply_chain_analytics.etl.native_identity import transformation_version_native, validate_native_identity
from supply_chain_analytics.etl.checkpoint import accepted_digest, expected_evidence_digest, _scalar
from supply_chain_analytics.etl.batch_checkpoint import (
    EVENT_FIELDS, QUARANTINE_FIELDS, event_record, quarantine_record, canonical_record,
    stream_accepted_digest, scratch_evidence_digest, validate_mask_order,
    hash_ordered_evidence, combine_evidence_hashes,
)
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, insert, update_run, now, json_text

if TYPE_CHECKING:
    from supply_chain_analytics.etl.batch_pipeline import BatchHandoff


class SQLiteETLRepository:
    # This development checkout is isolated from the installed production path.
    transformation_identity = staticmethod(transformation_version_native)

    def __init__(self, store: SQLiteOperationalStore) -> None:
        self.store = store

    @staticmethod
    def _header(db, run_id):
        row = db.execute('SELECT r.*,f.archived_path,f.checksum_sha256,f.file_size_bytes FROM ingestion_runs r JOIN ingestion_files f ON f.file_id=r.file_id WHERE r.ingestion_run_id=?', (str(run_id),)).fetchone()
        if row is None:
            raise ETLRecoveryError('RUN_NOT_FOUND', 'M4 run or registered archive is missing')
        joined = dict(row)
        joined['ingestion_run_id'] = UUID(joined['ingestion_run_id'])
        joined['file_id'] = UUID(joined['file_id'])
        checkpoint = db.execute('SELECT * FROM etl_checkpoints WHERE ingestion_run_id=?', (str(run_id),)).fetchone()
        checkpoint = dict(checkpoint) if checkpoint else None
        if checkpoint:
            checkpoint['ingestion_run_id'] = UUID(checkpoint['ingestion_run_id'])
            checkpoint['invalid_mask_order'] = json.loads(checkpoint['invalid_mask_order']) if checkpoint['invalid_mask_order'] else None
        source = ETLInput(run_id, joined['file_id'], joined['status'], joined['archived_path'], joined['checksum_sha256'], joined['file_size_bytes'])
        return source, checkpoint, joined

    def load_input(self, ingestion_run_id: UUID) -> ETLInput:
        try:
            with self.store.transaction() as db:
                return self._header(db, ingestion_run_id)[0]
        except ETLRecoveryError as exc:
            raise ETLBatchError('INGESTION_RUN_NOT_READY', 'Run has no canonical archived file') from exc

    def set_status(self, ingestion_run_id: UUID, status: str, *, started: bool = False, terminal: bool = False, failure_code: str | None = None, failure_message: str | None = None) -> None:
        values = dict(status=status, completed_at=now() if terminal else None,
                      failure_code=failure_code, failure_message=failure_message)
        if started:
            values['started_at'] = now()
        with self.store.transaction(write=True) as db:
            update_run(db, ingestion_run_id, values)

    def begin_batch_validation(self, ingestion_run_id: UUID) -> str:
        with self.store.transaction(write=True) as db:
            row = db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?', (str(ingestion_run_id),)).fetchone()
            if row is None:
                raise ETLTechnicalError('RUN_NOT_FOUND', 'M4 run does not exist')
            if row['status'] == 'RECEIVED':
                update_run(db, ingestion_run_id, dict(status='VALIDATING', started_at=now()))
                return 'VALIDATING'
            return row['status']

    @staticmethod
    def _has_evidence(db, run_id):
        return any(db.execute(f'SELECT 1 FROM {name} WHERE ingestion_run_id=? LIMIT 1', (str(run_id),)).fetchone()
                   for name in ('quarantined_records', 'data_quality_events'))

    @staticmethod
    def _records(db, run_id, kind):
        if kind == 'event':
            cursor = db.execute('SELECT e.*,q.source_row_number AS quarantine_source_row,q.ingestion_run_id AS linked_run FROM data_quality_events e LEFT JOIN quarantined_records q ON q.quarantine_id=e.quarantine_id WHERE e.ingestion_run_id=? ORDER BY e.event_id', (str(run_id),))
            fields = EVENT_FIELDS
        else:
            cursor = db.execute('SELECT * FROM quarantined_records WHERE ingestion_run_id=? ORDER BY quarantine_id', (str(run_id),))
            fields = QUARANTINE_FIELDS
        for row in cursor:
            if kind == 'event' and row['quarantine_id'] is not None and row['linked_run'] != str(run_id):
                raise ETLRecoveryError('DQ_EVIDENCE_MISMATCH', 'Quarantine link crosses run identity')
            record = {key: row[key] for key in fields}
            for key in ('raw_record', 'before_value', 'after_value'):
                if key in record and record[key] is not None:
                    record[key] = json.loads(record[key])
            yield record

    @staticmethod
    def _evidence_hash(db, run_id):
        # SQLite sorts canonical BLOBs on disk (S5-A temp_store=FILE), retaining
        # duplicate records and the exact native v1/v2 canonical hash algorithm.
        hashes = []
        for kind, fields in (('event', EVENT_FIELDS), ('quarantine', QUARANTINE_FIELDS)):
            def encode(*values):
                record = dict(zip(fields, values, strict=True))
                for key in ('raw_record', 'before_value', 'after_value'):
                    if key in record and record[key] is not None:
                        record[key] = json.loads(record[key])
                return canonical_record(record, fields)
            db.create_function('sca_evidence_bytes', len(fields), encode, deterministic=True)
            if kind == 'event':
                columns = ','.join('q.source_row_number' if key == 'quarantine_source_row' else 'e.' + key for key in fields)
                source = 'data_quality_events e LEFT JOIN quarantined_records q ON q.quarantine_id=e.quarantine_id'
                where = 'e.ingestion_run_id'
            else:
                columns, source, where = ','.join(fields), 'quarantined_records', 'ingestion_run_id'
            cursor = db.execute(f'SELECT sca_evidence_bytes({columns}) AS payload FROM {source} WHERE {where}=? ORDER BY payload', (str(run_id),))
            prefix = b'm4-events-v1\n' if kind == 'event' else b'm4-quarantines-v1\n'
            hashes.append(hash_ordered_evidence((row[0] for row in cursor), prefix))
        return combine_evidence_hashes(*hashes)

    def load_recovery_evidence(self, ingestion_run_id: UUID) -> tuple:
        with self.store.transaction() as db:
            source, checkpoint, joined = self._header(db, ingestion_run_id)
            digest = self._evidence_hash(db, ingestion_run_id)
            # Validate links independently of their canonical hash.
            events = sum(1 for _ in self._records(db, ingestion_run_id, 'event'))
            quarantines = db.execute('SELECT count(*) FROM quarantined_records WHERE ingestion_run_id=?', (str(ingestion_run_id),)).fetchone()[0]
            return source, checkpoint, joined, digest, events, quarantines

    def load_batch_checkpoint(self, ingestion_run_id: UUID) -> tuple:
        with self.store.transaction() as db:
            header = self._header(db, ingestion_run_id)
            if header[1] is None and self._has_evidence(db, ingestion_run_id):
                raise ETLRecoveryError('PARTIAL_EVIDENCE', 'DQ exists without a completed checkpoint')
            return header

    @staticmethod
    def _values(result, *, batch):
        c, m = result.checkpoint, result.reconciliation
        if c is None:
            raise ETLTechnicalError('CHECKPOINT_REQUIRED', 'M4 result lacks a checkpoint')
        return dict(ingestion_run_id=str(result.ingestion_run_id), accepted_sha256=c.accepted_sha256,
                    dq_sha256=c.dq_sha256, transformation_version=c.transformation_version,
                    settings_sha256=c.settings_sha256,
                    invalid_mask_order=list(c.invalid_mask_order) if batch else None,
                    batch_status=result.batch_status.value, source_row_count=m.source_rows,
                    accepted_row_count=m.accepted_rows, quarantined_row_count=m.quarantined_rows,
                    duplicate_row_count=m.removed_duplicate_rows,
                    dq_event_count=c.dq_event_count if batch else len(result.dq_events))

    @staticmethod
    def _event_inputs(result, batch):
        if batch:
            yield from result.iter_event_evidence()
        else:
            quarantined = {row.source_row_number for row in result.quarantined_records}
            for item in result.dq_events:
                yield item, item.source_row_number if item.source_row_number in quarantined else None

    @staticmethod
    def _quarantine_inputs(result, batch):
        return result.iter_quarantines() if batch else iter(result.quarantined_records)

    def _verify(self, db, result, *, batch, allow_loaded=False):
        source, checkpoint, run = self._header(db, result.ingestion_run_id)
        if checkpoint is None:
            raise ETLRecoveryError('CHECKPOINT_MISSING', 'M4 checkpoint is missing')
        if batch:
            validate_native_identity(checkpoint['transformation_version'], result.ingestion_run_id,
                                     checkpoint['invalid_mask_order'])
            validate_native_identity(result.checkpoint.transformation_version, result.ingestion_run_id,
                                     result.checkpoint.invalid_mask_order)
        expected = self._values(result, batch=batch)
        expected['ingestion_run_id'] = result.ingestion_run_id
        if any(checkpoint[key] != value for key, value in expected.items()):
            raise ETLRecoveryError('CHECKPOINT_MISMATCH', 'Persisted checkpoint differs')
        if batch and source != type(source)(result.etl_input.ingestion_run_id, result.etl_input.file_id,
              source.status, result.etl_input.archived_path, result.etl_input.checksum_sha256, result.etl_input.file_size_bytes):
            raise ETLRecoveryError('ARCHIVE_IDENTITY_MISMATCH', 'Registered archive differs')
        m = result.reconciliation
        expected_counts = dict(source_row_count=m.source_rows, accepted_row_count=m.accepted_rows,
            quarantined_row_count=m.quarantined_rows, duplicate_row_count=m.removed_duplicate_rows,
            warning_count=m.warning_count, error_count=m.error_count)
        expected_status = 'REJECTED' if result.batch_status == BatchStatus.REJECTED else 'TRANSFORMING'
        valid_state = run['status'] == expected_status or (allow_loaded and
            expected_status == 'TRANSFORMING' and run['status'] in {'ANALYTICS_READY','AI_PENDING','COMPLETED'})
        if not valid_state or any(run[key] != value for key, value in expected_counts.items()):
            raise ETLRecoveryError('RUN_COUNTS_MISMATCH', 'Persisted run counts/state differ')
        for kind, fields in (('quarantine', QUARANTINE_FIELDS), ('event', EVENT_FIELDS)):
            # Close suspended scratch sessions before error cleanup can discard
            # their workspace. Tracebacks may otherwise retain these generators.
            generated = self._quarantine_inputs(result, batch) if kind == 'quarantine' else self._event_inputs(result, batch)
            stored_records = self._records(db, result.ingestion_run_id, kind)
            with ExitStack() as stack:
                for records in (generated, stored_records):
                    close = getattr(records, 'close', None)
                    if close is not None:
                        stack.callback(close)
                for stored, item in zip_longest(stored_records, generated):
                    wanted = quarantine_record(item) if kind == 'quarantine' and item is not None else (event_record(*item) if item is not None else None)
                    if stored is None or wanted is None or canonical_record(stored, fields) != canonical_record(wanted, fields):
                        raise ETLRecoveryError('DQ_EVIDENCE_MISMATCH', 'Ordered persisted DQ evidence differs')
        if self._evidence_hash(db, result.ingestion_run_id) != result.checkpoint.dq_sha256:
            raise ETLRecoveryError('DQ_EVIDENCE_MISMATCH', 'Persisted DQ fingerprint differs')

    def verify_batch_recovery(self, result: BatchHandoff, *, allow_loaded: bool = False) -> None:
        with self.store.transaction() as db:
            self._verify(db, result, batch=True, allow_loaded=allow_loaded)

    def persist_result(self, result: ETLResult) -> None:
        self._persist(result, batch=False)

    def persist_batch_result(self, result: BatchHandoff) -> None:
        self._persist(result, batch=True)

    def _persist(self, result, *, batch):
        values = self._values(result, batch=batch)
        c, m = result.checkpoint, result.reconciliation
        accepted = stream_accepted_digest(result.iter_accepted_chunks()) if batch else accepted_digest(result.accepted_dataframe)
        dq = scratch_evidence_digest(result.workspace) if batch else expected_evidence_digest(result)
        if ((batch or result.batch_status != BatchStatus.REJECTED) and not m.is_balanced) or accepted != c.accepted_sha256 or dq != c.dq_sha256:
            raise ETLTechnicalError('CHECKPOINT_INVALID', 'M4 handoff differs from its checkpoint')
        if batch and c.transformation_version != self.transformation_identity(result.ingestion_run_id, validate_mask_order(c.invalid_mask_order)):
            raise ETLTechnicalError('CHECKPOINT_INVALID', 'V2 transformation identity differs')
        with self.store.transaction(write=True) as db:
            _, existing, run = self._header(db, result.ingestion_run_id)
            if existing:
                self._verify(db, result, batch=batch)
                return
            if run['status'] not in {'RECEIVED', 'VALIDATING', 'TRANSFORMING'}:
                raise ETLTechnicalError('RUN_STATE_INVALID', 'M4 run cannot accept a checkpoint')
            if self._has_evidence(db, result.ingestion_run_id):
                raise ETLTechnicalError('PARTIAL_EVIDENCE', 'DQ exists without a checkpoint')
            saved_values = dict(values)
            if batch:
                saved_values['invalid_mask_order'] = json_text(saved_values['invalid_mask_order'])
            insert(db, 'etl_checkpoints', saved_values)
            # Source-to-generated-ID linkage stays disk-backed and transaction-owned.
            db.execute('CREATE TEMP TABLE quarantine_links(source_row INTEGER PRIMARY KEY, quarantine_id INTEGER NOT NULL)')
            for q in self._quarantine_inputs(result, batch):
                if q.ingestion_run_id != result.ingestion_run_id:
                    raise ETLTechnicalError('RUN_ID_MISMATCH', 'Quarantine run lineage differs')
                record = {**quarantine_record(q), 'ingestion_run_id': str(q.ingestion_run_id)}
                record['raw_record'] = json_text(_scalar(record['raw_record']))
                cursor = insert(db, 'quarantined_records', record)
                db.execute('INSERT INTO quarantine_links VALUES (?,?)', (q.source_row_number, cursor.lastrowid))
            fatal = None
            for e, quarantine_source in self._event_inputs(result, batch):
                if e.ingestion_run_id != result.ingestion_run_id:
                    raise ETLTechnicalError('RUN_ID_MISMATCH', 'DQ run lineage differs')
                record = event_record(e, quarantine_source)
                record.pop('quarantine_source_row')
                linked = db.execute('SELECT quarantine_id FROM quarantine_links WHERE source_row=?', (quarantine_source,)).fetchone() if quarantine_source is not None else None
                if quarantine_source is not None and (linked is None or e.source_row_number != quarantine_source):
                    raise ETLTechnicalError('QUARANTINE_LINK_MISMATCH', 'DQ quarantine link is missing')
                record.update(ingestion_run_id=str(e.ingestion_run_id), quarantine_id=linked[0] if linked else None)
                for field in ('before_value', 'after_value'):
                    record[field] = json_text(_scalar(record[field])) if record[field] is not None else None
                insert(db, 'data_quality_events', record)
                if fatal is None and e.severity.value == 'FATAL':
                    fatal = e
            update_run(db, result.ingestion_run_id, dict(status='REJECTED' if result.batch_status == BatchStatus.REJECTED else 'TRANSFORMING',
                completed_at=now() if result.batch_status == BatchStatus.REJECTED else None,
                source_row_count=m.source_rows, accepted_row_count=m.accepted_rows,
                quarantined_row_count=m.quarantined_rows, duplicate_row_count=m.removed_duplicate_rows,
                warning_count=m.warning_count, error_count=m.error_count,
                failure_code=fatal.rule_code.value if fatal else None, failure_message=fatal.message if fatal else None))
            self._verify(db, result, batch=batch)
