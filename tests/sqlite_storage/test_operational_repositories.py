"""S5-B integration on private disposable SQLite databases and tiny CSVs only."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import socket
import sqlite3
from uuid import uuid4

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database.sqlite_storage import initialize_database
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.models import ETLRecoveryError, ETLTechnicalError, BatchStatus
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, OperationalConflict
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
from supply_chain_analytics.ai.models import (
    GenerationRequestIdentity, ClaimDisposition, GenerationStatus, SafeErrorCode,
    GenerationContractError, ValidatedInsight, InsightFinding, TokenUsage,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.sqlite_fixture_rows import make_snapshot
from tests.sqlite_fixture_rows import fixture_bytes


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('SQLite-only test attempted network/PostgreSQL access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def store(tmp_path):
    tmp_path.chmod(0o700)
    root, scratch = tmp_path / 'permanent', tmp_path / 'scratch'
    path = root / 'application.sqlite'
    initialize_database(path, root=root, scratch_root=scratch)
    return SQLiteOperationalStore(path, root, scratch)


def registered(store):
    repo = SQLiteIngestionRepository(store)
    run_id, file_id = uuid4(), uuid4()
    repo.create_run(run_id=run_id, source_identifier=f'fixture:{run_id}', original_filename='small.csv')
    payload = fixture_bytes()
    metadata = dict(run_id=run_id, file_id=file_id, checksum_sha256=hashlib.sha256(payload).hexdigest(),
                    original_filename='small.csv', archived_path='small.csv', file_size_bytes=len(payload))
    repo.attach_canonical_file(**metadata)
    archive = store.root.parent / 'archive'
    archive.mkdir(mode=0o700, exist_ok=True)
    (archive / 'small.csv').write_bytes(payload)
    settings = Settings(_env_file=None, DATABASE_URL=None, archive_folder=archive,
                        input_folder=store.root.parent / 'inbox', rejected_folder=store.root.parent / 'rejected',
                        log_folder=store.root.parent / 'logs', etl_scratch_folder=store.scratch_root,
                        etl_source_chunk_rows=2, etl_max_quarantine_ratio=.1, automatic_ai_generation=False)
    return repo, metadata, settings


def contents(store):
    with store.transaction() as db:
        return {table: tuple(tuple(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY 1'))
                for table in ('ingestion_files','ingestion_runs','etl_checkpoints','quarantined_records','data_quality_events','ai_insight_generations')}


def test_ingestion_retries_content_duplicates_and_reopening(store):
    repo, metadata, settings = registered(store)
    first, created = repo.attach_canonical_file(**metadata)
    assert created and first.file_id == metadata['file_id']
    before = contents(store)
    same = repo.create_run(run_id=metadata['run_id'], source_identifier=f"fixture:{metadata['run_id']}", original_filename='small.csv')
    assert same.status == 'RECEIVED'
    assert contents(store) == before
    reopened = SQLiteIngestionRepository(replace(store))
    assert reopened.find_file_by_checksum(metadata['checksum_sha256']) == first
    second = uuid4()
    reopened.create_run(run_id=second, source_identifier='second-event', original_filename='copy.csv')
    canonical, created = reopened.attach_canonical_file(**{**metadata,'run_id':second,'file_id':uuid4(),'original_filename':'copy.csv'})
    assert not created and canonical == first
    assert reopened.find_run_by_source_identifier('second-event').status == 'DUPLICATE'
    assert [r.ingestion_run_id for r in reopened.list_unresolved_folder_runs()] == [metadata['run_id']]
    duplicate_retry = reopened.create_run(run_id=uuid4(), source_identifier='second-event', original_filename='copy.csv')
    assert duplicate_retry.ingestion_run_id == second


@pytest.mark.parametrize('field,value', [('checksum_sha256','bad'), ('file_size_bytes',-1), ('archived_path','../escape.csv')])
def test_invalid_registration_rolls_back_without_file_or_run_changes(store, field, value):
    repo, metadata, _ = registered(store)
    new_id = uuid4()
    repo.create_run(run_id=new_id, source_identifier='invalid', original_filename='small.csv')
    before = contents(store)
    with pytest.raises((sqlite3.IntegrityError, OperationalConflict)):
        repo.attach_canonical_file(**{**metadata,'run_id':new_id,'file_id':uuid4(), field:value})
    assert contents(store) == before


def test_identity_conflicts_and_no_status_regression(store):
    repo, metadata, _ = registered(store)
    repo.update_run(metadata['run_id'], status='ANALYTICS_READY')
    before = contents(store)
    assert repo.attach_canonical_file(**metadata)[1]
    assert contents(store) == before
    with pytest.raises(OperationalConflict):
        repo.create_run(run_id=metadata['run_id'], source_identifier='different', original_filename='small.csv')
    with pytest.raises(OperationalConflict):
        repo.attach_canonical_file(**{**metadata, 'checksum_sha256':'d'*64, 'file_id':uuid4()})
    assert contents(store) == before


@pytest.mark.parametrize('version', ['v1','v2'])
def test_real_m4_atomic_evidence_replay_and_reconstruction(store, version):
    _, metadata, settings = registered(store)
    repo = SQLiteETLRepository(store)
    pipeline = ETLPipeline(settings, repo) if version == 'v1' else BatchETLPipeline(settings, repo)
    result = pipeline.run(metadata['run_id']) if version == 'v1' else pipeline.prepare(metadata['run_id'])
    try:
        assert result.batch_status == BatchStatus.READY_FOR_LOADING
        assert (result.reconciliation.accepted_rows, result.reconciliation.quarantined_rows,
                result.reconciliation.removed_duplicate_rows) == (12,1,2)
        before = contents(store)
        if version == 'v1':
            repo.persist_result(result)
        else:
            repo.persist_batch_result(result)
            repo.verify_batch_recovery(result)
        assert contents(store) == before
        fresh_repo = SQLiteETLRepository(replace(store))
        fresh_pipeline = ETLPipeline(settings, fresh_repo) if version == 'v1' else BatchETLPipeline(settings, fresh_repo)
        recovered = fresh_pipeline.reconstruct(metadata['run_id'])
        try:
            assert recovered.checkpoint == result.checkpoint
            assert contents(store) == before
        finally:
            if version == 'v2':
                recovered.workspace.discard_owned()
        with store.transaction() as db:
            event_ids = [row[0] for row in db.execute('SELECT event_id FROM data_quality_events ORDER BY event_id')]
            assert len(event_ids) == len(set(event_ids)) > 0
            assert db.execute('SELECT count(*) FROM quarantined_records').fetchone()[0] == 1
            assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    finally:
        if version == 'v2':
            result.workspace.discard_owned()


def legacy_result(store):
    _, metadata, settings = registered(store)
    # Generate through the existing evaluator without a database write.
    from supply_chain_analytics.etl.pipeline import _ReadOnlyReplayRepository
    repo = SQLiteETLRepository(store)
    source = repo.load_input(metadata['run_id'])
    return ETLPipeline(settings, _ReadOnlyReplayRepository(source)).run(metadata['run_id'])


@pytest.mark.parametrize('version',['v1','v2'])
def test_mid_evidence_failure_rolls_back_checkpoint_counts_and_all_rows(store, monkeypatch, version):
    from supply_chain_analytics.sqlite_ops import etl
    repo = SQLiteETLRepository(store)
    if version == 'v1':
        result = legacy_result(store)
    else:
        from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
        _, metadata, settings = registered(store)
        result = BatchETLPipeline(settings,repo)._build(repo.load_input(metadata['run_id']), settings.archive_folder/'small.csv',process_mask_order())
    persist = repo.persist_result if version == 'v1' else repo.persist_batch_result
    before = contents(store)
    actual = etl.insert
    def failed(db, table, values):
        if table == 'data_quality_events':
            raise RuntimeError('injected database write failure')
        return actual(db, table, values)
    monkeypatch.setattr(etl,'insert',failed)
    with pytest.raises(RuntimeError, match='injected'):
        persist(result)
    assert contents(store) == before
    monkeypatch.setattr(etl,'insert',actual)
    persist(result)
    assert len(contents(store)['etl_checkpoints']) == 1
    if version == 'v2':
        result.workspace.discard_owned()


@pytest.mark.parametrize('tamper', ['event','checkpoint','run','archive','cross_run_link'])
def test_recovery_refuses_tampered_durable_state(store, tamper):
    result = legacy_result(store)
    repo = SQLiteETLRepository(store)
    repo.persist_result(result)
    with store.transaction(write=True) as db:
        if tamper == 'event':
            db.execute("UPDATE data_quality_events SET message='tampered' WHERE event_id=(SELECT min(event_id) FROM data_quality_events)")
        elif tamper == 'checkpoint':
            db.execute('UPDATE etl_checkpoints SET accepted_sha256=?', ('0'*64,))
        elif tamper == 'run':
            db.execute('UPDATE ingestion_runs SET accepted_row_count=0')
        elif tamper == 'archive':
            db.execute("UPDATE ingestion_files SET archived_path='different.csv'")
        else:
            other = uuid4()
            db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','x','RECEIVED')", (str(other),))
            db.execute('UPDATE quarantined_records SET ingestion_run_id=?', (str(other),))
    before = contents(store)
    with pytest.raises(ETLRecoveryError):
        if tamper == 'archive':
            # v1 compares its immutable archive at reconstruct time; metadata-only
            # verification must also fail when the registered file is unavailable.
            settings = Settings(_env_file=None, DATABASE_URL=None, archive_folder=store.root.parent/'archive')
            ETLPipeline(settings,repo).reconstruct(result.ingestion_run_id)
        else:
            repo.persist_result(result)
    assert contents(store) == before


def ai_ready(store):
    _, metadata, _ = registered(store)
    SQLiteIngestionRepository(store).update_run(metadata['run_id'],status='ANALYTICS_READY')
    snapshot = make_snapshot(metadata['run_id'])
    identity = GenerationRequestIdentity.for_snapshot(snapshot, model_id='test', prompt_version='p1', schema_version='s1')
    return snapshot, identity


def test_ai_claim_success_reuse_history_and_reopen(store):
    snapshot, identity = ai_ready(store)
    repo = SQLiteAIInsightRepository(store)
    instant = datetime(2026,10,28,tzinfo=timezone.utc)
    claim = repo.claim(snapshot,identity,now=instant)
    assert claim.disposition == ClaimDisposition.CREATED
    assert repo.claim(snapshot,identity,now=instant).disposition == ClaimDisposition.REUSED_PENDING
    output = ValidatedInsight(InsightFinding('Summary','Observed KPI',('kpi:otif_pct',)))
    saved = repo.mark_succeeded(claim.record.generation_id,output,TokenUsage(2,3,5),now=instant+timedelta(seconds=1))
    assert saved.status == GenerationStatus.SUCCEEDED and saved.token_usage.total_tokens == 5
    assert saved.validated_output == output
    fresh = SQLiteAIInsightRepository(replace(store))
    assert fresh.get(saved.generation_id) == saved
    assert fresh.history(identity.run_id) == (saved,)
    assert fresh.claim(snapshot,identity,now=instant+timedelta(seconds=2)).disposition == ClaimDisposition.REUSED_SUCCESS
    assert fresh.automatic_attempt(identity.run_id) == saved


def test_ai_failure_expiry_automatic_ambiguity_and_late_write_rejection(store):
    snapshot, identity = ai_ready(store)
    repo = SQLiteAIInsightRepository(store)
    instant = datetime(2026,10,28,tzinfo=timezone.utc)
    first = repo.claim(snapshot,identity,now=instant).record
    assert repo.claim(snapshot,identity,now=instant+timedelta(seconds=121),automatic=True).record.generation_id == first.generation_id
    with pytest.raises(GenerationContractError):
        repo.mark_failed(first.generation_id,SafeErrorCode.TIMEOUT,now=instant+timedelta(seconds=121))
    second = repo.claim(snapshot,identity,now=instant+timedelta(seconds=121)).record
    assert second.generation_no == 2
    assert repo.get(first.generation_id).safe_error_code == SafeErrorCode.LEASE_EXPIRED
    failed = repo.mark_failed(second.generation_id,SafeErrorCode.RATE_LIMIT,now=instant+timedelta(seconds=122))
    assert failed.status == GenerationStatus.FAILED
    assert repo.claim(snapshot,identity,now=instant+timedelta(seconds=123),automatic=True).disposition == ClaimDisposition.REUSED_FAILURE
    with pytest.raises(GenerationContractError):
        repo.mark_failed(second.generation_id,SafeErrorCode.TIMEOUT,now=instant+timedelta(seconds=124))


def test_ai_invalid_output_rolls_back_and_wrong_identity_is_rejected(store):
    snapshot, identity = ai_ready(store)
    repo = SQLiteAIInsightRepository(store)
    instant = datetime(2026,10,28,tzinfo=timezone.utc)
    first = repo.claim(snapshot,identity,now=instant).record
    before = contents(store)
    bad = ValidatedInsight(InsightFinding('Summary','Wrong',('missing-evidence',)))
    with pytest.raises((GenerationContractError, ValueError)):
        repo.mark_succeeded(first.generation_id,bad,now=instant+timedelta(seconds=1))
    assert contents(store) == before
    with pytest.raises(GenerationContractError):
        repo.claim(snapshot,replace(identity,evidence_hash='0'*64),now=instant)
    assert contents(store) == before


def test_ai_variant_limit_and_run_readiness(store):
    snapshot, identity = ai_ready(store)
    repo = SQLiteAIInsightRepository(store)
    instant = datetime(2026,10,28,tzinfo=timezone.utc)
    for number in range(6):
        filtered = make_snapshot(identity.run_id, AnalyticsFilters(customer_ids=(f'C{number}',)))
        request = GenerationRequestIdentity.for_snapshot(filtered,model_id='test',prompt_version='p1',schema_version='s1')
        disposition = repo.claim(filtered,request,now=instant).disposition
        assert disposition == (ClaimDisposition.CREATED if number < 5 else ClaimDisposition.FILTER_LIMIT_REACHED)
    SQLiteIngestionRepository(store).update_run(identity.run_id,status='RECEIVED')
    with pytest.raises(GenerationContractError, match='analytics-ready'):
        repo.claim(snapshot,identity,now=instant)


@pytest.mark.parametrize('version',['v1','v2'])
def test_real_batch_rejection_retains_evidence_and_reason(store, version):
    repo, metadata, settings = registered(store)
    etl = SQLiteETLRepository(store)
    strict = settings.model_copy(update={'etl_max_quarantine_ratio':0.0})
    pipeline = ETLPipeline(strict,etl) if version == 'v1' else BatchETLPipeline(strict,etl)
    result = pipeline.run(metadata['run_id']) if version == 'v1' else pipeline.prepare(metadata['run_id'])
    try:
        assert result.batch_status == BatchStatus.REJECTED
        row = repo.get_run(metadata['run_id'])
        assert row.status == 'REJECTED'
        with store.transaction() as db:
            assert db.execute('SELECT completed_at FROM ingestion_runs').fetchone()[0] is not None
            assert db.execute("SELECT count(*) FROM data_quality_events WHERE rule_code='QUARANTINE_RATIO_EXCEEDED'").fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM quarantined_records').fetchone()[0] == 1
        before = contents(store)
        if version == 'v1':
            etl.persist_result(result)
        else:
            etl.persist_batch_result(result)
        assert contents(store) == before
    finally:
        if version == 'v2':
            result.workspace.discard_owned()


@pytest.mark.parametrize('tamper',['ordered_events','settings','accepted','mask','archive','run_counts'])
def test_v2_reconstruction_rejects_tampering_without_writes(store, tamper):
    _, metadata, settings = registered(store)
    repo = SQLiteETLRepository(store)
    result = BatchETLPipeline(settings,repo).prepare(metadata['run_id'])
    result.workspace.discard_owned()
    with store.transaction(write=True) as db:
        if tamper == 'ordered_events':
            db.execute('UPDATE data_quality_events SET event_id=1000000 WHERE event_id=(SELECT min(event_id) FROM data_quality_events)')
        elif tamper == 'settings':
            db.execute('UPDATE etl_checkpoints SET settings_sha256=?', ('0'*64,))
        elif tamper == 'accepted':
            db.execute('UPDATE etl_checkpoints SET accepted_sha256=?', ('0'*64,))
        elif tamper == 'mask':
            row = db.execute('SELECT invalid_mask_order FROM etl_checkpoints').fetchone()
            db.execute('UPDATE etl_checkpoints SET invalid_mask_order=?', (json.dumps(list(reversed(json.loads(row[0])))),))
        elif tamper == 'archive':
            db.execute('UPDATE ingestion_files SET checksum_sha256=?', ('0'*64,))
        else:
            db.execute('UPDATE ingestion_runs SET warning_count=0')
    before = contents(store)
    with pytest.raises(ETLRecoveryError):
        BatchETLPipeline(settings,SQLiteETLRepository(replace(store))).reconstruct(metadata['run_id'])
    assert contents(store) == before


def test_partial_evidence_is_rejected_without_overwrite(store):
    result = legacy_result(store)
    repo = SQLiteETLRepository(store)
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO data_quality_events(ingestion_run_id,record_type,rule_code,issue_type,severity,action) VALUES (?,'order','RULE','missing','WARNING','FLAG')", (str(result.ingestion_run_id),))
    before = contents(store)
    with pytest.raises(ETLRecoveryError,match='without'):
        repo.load_batch_checkpoint(result.ingestion_run_id)
    with pytest.raises(ETLTechnicalError,match='without'):
        repo.persist_result(result)
    assert contents(store) == before


def test_idempotent_retry_after_commit_acknowledgement_loss(store, monkeypatch):
    from contextlib import contextmanager
    result = legacy_result(store)
    repo = SQLiteETLRepository(store)
    original = SQLiteOperationalStore.transaction
    lost = False
    @contextmanager
    def acknowledgement_lost(self, *, write=False):
        nonlocal lost
        with original(self,write=write) as db:
            yield db
        if write and not lost:
            lost = True
            raise sqlite3.OperationalError('simulated lost commit acknowledgement')
    monkeypatch.setattr(SQLiteOperationalStore,'transaction',acknowledgement_lost)
    with pytest.raises(sqlite3.OperationalError,match='acknowledgement'):
        repo.persist_result(result)
    before = contents(store)
    repo.persist_result(result)
    assert contents(store) == before
    assert len(before['etl_checkpoints']) == 1


def test_cross_run_handoff_is_rejected_atomically(store):
    result = legacy_result(store)
    q = replace(result.quarantined_records[0], ingestion_run_id=uuid4())
    changed = replace(result,quarantined_records=(q,))
    # Run IDs deliberately are not part of the DQ byte digest, so the repository
    # must enforce lineage separately instead of relying only on fingerprints.
    before = contents(store)
    with pytest.raises(ETLTechnicalError,match='lineage'):
        SQLiteETLRepository(store).persist_result(changed)
    assert contents(store) == before
