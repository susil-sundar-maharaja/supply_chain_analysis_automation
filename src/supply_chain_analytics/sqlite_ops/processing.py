"""Bounded SQLite M4/M5 processing for the explicitly selected SQLite application.

M4 commits through SQLiteETLRepository before business loading begins. M5 reuses
S2's reviewed mapping/staging/merge algorithms on the permanent S5-A connection,
with its operational run transition in the same transaction. No prototype_runs
record or full-frame legacy ETL handoff is constructed.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline, BatchHandoff
from supply_chain_analytics.etl.batch_checkpoint import (
    BatchCheckpoint, settings_digest,
    validate_mask_order, stream_accepted_digest, scratch_evidence_digest,
)
from supply_chain_analytics.etl.native_identity import validate_native_identity
from supply_chain_analytics.etl.batch_quality import BatchReconciliation
from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.spool import validate_v2_csv_record_bytes, _safe_component
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.loading.models import LoadContractError
from supply_chain_analytics.sqlite_poc_loader import (
    SQLitePOCLoader, PrototypeSource, PrototypeLoadResult, PrototypeTableResult,
    _create_stage, _stage_chunks, _deduplicate_and_validate, _classify,
    _merge, _reconcile, _drop_stage, _one,
)
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, update_run

LOADED_STATES = frozenset({'ANALYTICS_READY', 'AI_PENDING', 'COMPLETED'})


@dataclass(frozen=True)
class SQLiteProcessingResult:
    ingestion_run_id: UUID
    batch_status: BatchStatus
    checkpoint: BatchCheckpoint
    reconciliation: BatchReconciliation
    tables: tuple[PrototypeTableResult, ...]
    replay: bool


class _TrackedPipeline(BatchETLPipeline):
    """Track a successfully built workspace even if M4 persistence then fails."""
    owned_handoff: BatchHandoff | None = None

    def _build(self, *args, **kwargs):
        self.owned_handoff = super()._build(*args, **kwargs)
        return self.owned_handoff


class SQLiteBusinessLoader:
    """Atomic permanent M5 adapter around the validated POC business algorithms."""
    def __init__(self, store: SQLiteOperationalStore, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self.repository = SQLiteETLRepository(store)
        # Reuse POC mapping/completeness checks, archive checks and scalar codecs.
        # Its prototype-specific load() is intentionally not used on this schema.
        self.contract = SQLitePOCLoader(store.path, settings.archive_folder, store.scratch_root,
            source_chunk_rows=settings.etl_source_chunk_rows,
            max_quarantine_ratio=settings.etl_max_quarantine_ratio)

    def load(self, handoff: BatchHandoff) -> PrototypeLoadResult:
        if handoff.batch_status != BatchStatus.READY_FOR_LOADING or not handoff.reconciliation.is_balanced:
            raise LoadContractError('ETL_RESULT_NOT_READY', 'M5 requires a balanced loadable M4 handoff')
        validate_native_identity(handoff.checkpoint.transformation_version, handoff.ingestion_run_id,
                                 handoff.checkpoint.invalid_mask_order)
        if handoff.checkpoint.settings_sha256 != settings_digest(self.settings.etl_max_quarantine_ratio):
            raise ETLRecoveryError('SETTINGS_CHANGED', 'M5 settings identity differs')
        source = PrototypeSource(handoff.etl_input.archived_path, handoff.etl_input.checksum_sha256,
                                 handoff.etl_input.file_size_bytes)
        # Application intake persists an archive/ prefix; use the M4 resolver
        # shared with restart rather than the prototype-relative path contract.
        archive = ETLPipeline(self.settings, self.repository)._resolve_archive_path(source.archive_identity)
        _safe_component(archive)
        self.contract._verify_archive(archive, source)
        if (stream_accepted_digest(handoff.iter_accepted_chunks()) != handoff.checkpoint.accepted_sha256 or
                scratch_evidence_digest(handoff.workspace) != handoff.checkpoint.dq_sha256):
            raise ETLRecoveryError('CHECKPOINT_MISMATCH', 'M5 input differs from its M4 checkpoint')
        with self.store.transaction(write=True) as db:
            # Checks exact native checkpoint, registered archive, ordered persisted
            # DQ and counts within the SAME snapshot and write lock as the merge.
            self.repository._verify(db, handoff, batch=True, allow_loaded=True)
            status = db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?',
                                (str(handoff.ingestion_run_id),)).fetchone()[0]
            replay = status in LOADED_STATES
            self.contract._verify_archive(archive, source)
            _create_stage(db)
            db.execute('PRAGMA temp.cache_size=-2048')
            if db.execute('PRAGMA temp_store').fetchone()[0] != 1:
                raise LoadContractError('TEMP_STORE_UNSAFE', 'M5 requires file-backed temporary storage')
            db.execute('PRAGMA mmap_size=0')
            accepted = _stage_chunks(db, handoff.iter_accepted_chunks(), str(handoff.ingestion_run_id))
            if accepted != handoff.reconciliation.accepted_rows:
                raise LoadContractError('LOAD_RECONCILIATION_FAILED', 'Staged accepted row count differs')
            uniques = _deduplicate_and_validate(db, accepted)
            classifications = {spec.name: _classify(db, spec) for spec in DATABASE_SPECS}
            before = {spec.name: _one(db, f'SELECT count(*) FROM {spec.name}') for spec in DATABASE_SPECS}
            results = tuple(PrototypeTableResult(spec.name, accepted, uniques[spec.name],
                            *classifications[spec.name]) for spec in DATABASE_SPECS)
            if replay and any(result.inserted or result.updated for result in results):
                raise LoadContractError('REPLAY_RECORD_MISSING', 'Completed run no longer matches business records')
            if not replay:
                update_run(db, handoff.ingestion_run_id, dict(status='LOADING'))
            for spec, result in zip(DATABASE_SPECS, results, strict=True):
                if not replay:
                    _merge(db, spec)
                _reconcile(db, spec, result, before[spec.name])
            if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise LoadContractError('FOREIGN_KEY_REFERENCE_MISSING', 'Persisted foreign keys failed')
            self.contract._verify_archive(archive, source)
            _drop_stage(db)
            if not replay:
                update_run(db, handoff.ingestion_run_id, dict(status='ANALYTICS_READY',
                    completed_at=None, failure_code=None, failure_message=None))
        return PrototypeLoadResult(handoff.ingestion_run_id, handoff.checkpoint,
                                   handoff.reconciliation, results, replay)


class SQLiteBatchProcessor:
    """Process a registered archived CSV, including SQLite automation handoffs.

    Source chunks have the existing configurable 5,000-row ceiling. The existing
    pipeline retains its conservative 128-row internal maximum and 64-KiB logical
    CSV-record preflight. Run-sized working data and all global rules stay on disk.
    """
    def __init__(self, store: SQLiteOperationalStore, settings: Settings) -> None:
        if type(settings.etl_source_chunk_rows) is not int or not 0 < settings.etl_source_chunk_rows <= 5000:
            raise ValueError('Source chunk size must be between 1 and 5000')
        if settings.etl_scratch_folder != store.scratch_root:
            raise ValueError('Processing scratch must match the permanent-store isolation boundary')
        _safe_component(settings.archive_folder)
        self.store, self.settings = store, settings
        self.repository = SQLiteETLRepository(store)
        self.loader = SQLiteBusinessLoader(store, settings)

    def _completed_replay(self, pipeline: _TrackedPipeline, run_id: UUID, header: tuple) -> BatchHandoff:
        source, checkpoint, run = header
        if checkpoint is None or checkpoint['batch_status'] != BatchStatus.READY_FOR_LOADING.value:
            raise ETLRecoveryError('CHECKPOINT_MISSING', 'Completed run has no loadable M4 checkpoint')
        try:
            order = validate_mask_order(checkpoint['invalid_mask_order'])
        except (TypeError, ValueError) as exc:
            raise ETLRecoveryError('MASK_ORDER_INVALID', 'Persisted mask order is invalid') from exc
        validate_native_identity(checkpoint['transformation_version'], run_id, order)
        if checkpoint['settings_sha256'] != settings_digest(self.settings.etl_max_quarantine_ratio):
            raise ETLRecoveryError('SETTINGS_CHANGED', 'Completed run settings identity differs')
        legacy = ETLPipeline(self.settings, self.repository)
        archive = legacy._resolve_archive_path(source.archived_path)
        _safe_component(archive)
        legacy._verify_archive(archive, source)
        validate_v2_csv_record_bytes(archive, max_record_bytes=pipeline.max_record_bytes)
        # This explicitly verifies a COMPLETED M4 outcome; no DB status is changed
        # or falsified to force the TRANSFORMING-only native recovery API to run.
        handoff = pipeline._build(source, archive, order)
        self.repository.verify_batch_recovery(handoff, allow_loaded=True)
        legacy._verify_archive(archive, source)
        return handoff

    def process(self, run_id: UUID) -> SQLiteProcessingResult:
        pipeline = _TrackedPipeline(self.settings, self.repository)
        try:
            header = self.repository.load_batch_checkpoint(run_id)
            loaded = header[2]['status'] in LOADED_STATES
            handoff = self._completed_replay(pipeline, run_id, header) if loaded else pipeline.prepare(run_id)
            if handoff.batch_status == BatchStatus.REJECTED:
                return SQLiteProcessingResult(run_id, handoff.batch_status, handoff.checkpoint,
                                               handoff.reconciliation, (), False)
            result = self.loader.load(handoff)
            return SQLiteProcessingResult(run_id, handoff.batch_status, handoff.checkpoint,
                                           handoff.reconciliation, result.tables, result.replay)
        finally:
            # Delete only this invocation's verified owned scratch, never the
            # permanent DB, archived CSV or unrelated/stale run directories.
            if pipeline.owned_handoff is not None and not pipeline.owned_handoff.workspace._closed:
                pipeline.owned_handoff.workspace.discard_owned()
            # A native reconstruction error may already have closed its workspace.
            # Retain that artifact: cleanup requires reopening and re-verification.
