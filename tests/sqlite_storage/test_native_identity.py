"""P0-D2-3: tiny native fixtures with real scratch/storage security guards.

Run via tests/run_p0_d2_3_offline.py with --basetemp beneath its private root.
No security function is replaced by these tests.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.etl import native_identity as native
from supply_chain_analytics.etl.batch_checkpoint import process_mask_order, settings_digest
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.checkpoint import _json, accepted_digest, expected_evidence_digest
from supply_chain_analytics.etl.contracts import ETLInput
from supply_chain_analytics.etl.models import ETLRecoveryError
from supply_chain_analytics.etl.pipeline import ETLPipeline, _ReadOnlyReplayRepository
from supply_chain_analytics.recovery import historical_v1
from supply_chain_analytics.sqlite_ops import etl, processing
from supply_chain_analytics.sqlite_ops.backup import create_backup, restore_backup
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor, SQLiteBusinessLoader
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from tests.sqlite_storage.test_processing import context, register, state
from tests.sqlite_storage.test_reliability import target_context

RUN = UUID('fe7c223d-18c1-4353-9adc-7de3b67eedc2')
ORDER = tuple(sorted(process_mask_order()))


def test_native_domain_envelope_and_exact_run_mask_bytes():
    identity = native.transformation_version_native(RUN, ORDER)
    assert identity == native.transformation_version_native(RUN, list(ORDER))
    tag, logic, run_mask = identity.split(':')
    assert tag == 'm4-v2' and len(logic) == len(run_mask) == 64
    digest = hashlib.sha256(b'sqlite-native-v1\n')
    root = Path(native.__file__).resolve().parents[1]
    for name in native.LOGIC_FILES:
        digest.update(name.encode('ascii') + b'\0')
        digest.update((root/name).read_bytes().replace(b'\r\n', b'\n'))
    digest.update(_json(native.runtime_inputs()))
    assert logic == digest.hexdigest()
    assert run_mask == hashlib.sha256(b'm4-mask-order-v2\n' + _json([str(RUN), ORDER])).hexdigest()
    assert logic != historical_v1.LOGIC_SHA256
    native.validate_native_identity(identity, RUN, ORDER)


@pytest.fixture
def identity_tree(tmp_path, monkeypatch):
    source = Path(native.__file__).resolve().parents[1]
    target = tmp_path/'source'
    for name in native.LOGIC_FILES:
        destination = target/name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/name, destination)
    monkeypatch.setattr(native, '__file__', str(target/'etl/native_identity.py'))
    return target


@pytest.mark.parametrize('name', native.LOGIC_FILES)
def test_each_native_source_mutation_is_detected(identity_tree, name):
    before = native.transformation_version_native(RUN, ORDER)
    path = identity_tree/name
    path.write_bytes(path.read_bytes()+b'\n# disposable mutation\n')
    with pytest.raises(ETLRecoveryError) as caught:
        native.validate_native_identity(before, RUN, ORDER)
    assert caught.value.code == 'TRANSFORMATION_CHANGED'


@pytest.mark.parametrize('key', tuple(native.runtime_inputs()))
def test_each_runtime_mutation_is_detected(monkeypatch, key):
    before = native.transformation_version_native(RUN, ORDER)
    changed = {**native.runtime_inputs(), key: 'different runtime'}
    monkeypatch.setattr(native, 'runtime_inputs', lambda: changed)
    with pytest.raises(ETLRecoveryError) as caught:
        native.validate_native_identity(before, RUN, ORDER)
    assert caught.value.code == 'TRANSFORMATION_CHANGED'


def test_postgresql_source_and_version_inputs_are_excluded(identity_tree, monkeypatch):
    before = native.transformation_version_native(RUN, ORDER)
    for name in ('etl/repository.py', 'database/tables.py', 'loading/repository.py',
                 'orchestration/worker.py', 'database/__init__.py'):
        assert name not in native.LOGIC_FILES
        path = identity_tree/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('unavailable PostgreSQL implementation\n')
    original = native.version
    def version(name):
        assert name.lower() not in {'sqlalchemy', 'psycopg', 'psycopg-binary', 'alembic'}
        return original(name)
    monkeypatch.setattr(native, 'version', version)
    assert native.transformation_version_native(RUN, ORDER) == before


def test_fresh_interpreters_need_no_postgresql_and_recorded_order_survives_hash_seeds():
    code = '''
import importlib.abc, os, socket, sqlite3, sys
class Blocker(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'sqlalchemy','psycopg','alembic'}:
   raise AssertionError('PostgreSQL package imported: '+fullname)
def forbidden(*a, **k): raise AssertionError('Identity must perform no I/O dispatch')
socket.socket.connect=socket.create_connection=sqlite3.connect=forbidden
sys.meta_path.insert(0,Blocker())
from uuid import UUID
from supply_chain_analytics.etl.native_identity import transformation_version_native
from supply_chain_analytics.etl.contracts import ETLInput
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor
print(transformation_version_native(UUID(%r), %r))
''' % (str(RUN), ORDER)
    import os
    expected = native.transformation_version_native(RUN, ORDER)
    for seed in ('11', '79'):
        result = subprocess.run([sys.executable, '-B', '-c', code], text=True,
                                capture_output=True, env={**os.environ, 'PYTHONHASHSEED':seed}, timeout=30)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected


@pytest.mark.parametrize('change', ['run', 'order'])
def test_valid_identity_rejects_wrong_run_or_mask_order(change):
    before = native.transformation_version_native(RUN, ORDER)
    run = uuid4() if change == 'run' else RUN
    order = ORDER if change == 'run' else (ORDER[1], ORDER[0], *ORDER[2:])
    with pytest.raises(ETLRecoveryError) as caught:
        native.validate_native_identity(before, run, order)
    assert caught.value.code == 'MASK_ORDER_CHANGED'


@pytest.mark.parametrize('identity', [None, '', 42, 'm4-v1:'+'0'*64,
    'm4-v3:'+'0'*64+':'+'0'*64, 'm4-v2:broken', 'm4-v2:'+'A'*64+':'+'0'*64,
    'm4-v2:'+'0'*64+':'+'0'*64, 'm4-v2:'+historical_v1.LOGIC_SHA256+':'+'0'*64])
def test_malformed_unknown_and_historical_identities_fail_closed(identity):
    with pytest.raises(ETLRecoveryError) as caught:
        native.validate_native_identity(identity, RUN, ORDER)
    assert caught.value.code == 'TRANSFORMATION_CHANGED'


@pytest.mark.parametrize('order', [None, [], ORDER[:-1], (*ORDER[:-1], ORDER[0]), 'not-an-order'])
def test_invalid_mask_metadata_fails_closed(order):
    identity = native.transformation_version_native(RUN, ORDER)
    with pytest.raises(ETLRecoveryError) as caught:
        native.validate_native_identity(identity, RUN, order)
    assert caught.value.code == 'MASK_ORDER_INVALID'


def test_native_creation_serialization_restart_loading_and_completed_replay(context):
    store, settings = context
    run = register(context)
    repo = SQLiteETLRepository(store)
    source = repo.load_input(run)
    assert type(source) is ETLInput
    legacy = ETLPipeline(settings, _ReadOnlyReplayRepository(source)).run(run)
    handoff = BatchETLPipeline(settings, repo).prepare(run)
    expected = handoff.checkpoint
    before = state(store)
    try:
        assert expected.transformation_version == native.transformation_version_native(run, expected.invalid_mask_order)
        assert expected.accepted_sha256 == accepted_digest(legacy.accepted_dataframe)
        assert expected.dq_sha256 == expected_evidence_digest(legacy)
        assert expected.settings_sha256 == settings_digest(settings.etl_max_quarantine_ratio)
        assert expected.dq_event_count > 0 and handoff.reconciliation.quarantined_rows == 1
    finally:
        handoff.workspace.discard_owned()
    replay = BatchETLPipeline(settings, SQLiteETLRepository(replace(store))).reconstruct(run)
    try:
        assert replay.checkpoint == expected and state(store) == before
    finally:
        replay.workspace.discard_owned()
    first = SQLiteBatchProcessor(replace(store), settings).process(run)
    assert first.checkpoint == expected and not first.replay
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET status='COMPLETED'")
    loaded = state(store)
    result = SQLiteBatchProcessor(replace(store), settings).process(run)
    assert result.replay and result.checkpoint == expected
    assert all(item.inserted == item.updated == 0 for item in result.tables)
    assert state(store) == loaded
    for name in ('etl_checkpoints','data_quality_events','quarantined_records'):
        assert loaded[name] == before[name]


@pytest.mark.parametrize('completed', [False, True])
@pytest.mark.parametrize('damage,code', [
    ('historical','TRANSFORMATION_CHANGED'), ('unknown','TRANSFORMATION_CHANGED'),
    ('malformed','TRANSFORMATION_CHANGED'), ('run','MASK_ORDER_CHANGED'),
    ('order','MASK_ORDER_CHANGED'), ('settings','SETTINGS_CHANGED'),
    ('mask','MASK_ORDER_INVALID'), ('accepted','CHECKPOINT_MISMATCH'),
    ('dq','DQ_EVIDENCE_MISMATCH'),
])
def test_checkpoint_tampering_rejected_without_rewriting(context, completed, damage, code):
    store, settings = context
    run = register(context)
    handoff = BatchETLPipeline(settings, SQLiteETLRepository(store)).prepare(run)
    handoff.workspace.discard_owned()
    if completed:
        SQLiteBatchProcessor(store, settings).process(run)
        with store.transaction(write=True) as db:
            db.execute("UPDATE ingestion_runs SET status='COMPLETED'")
    with store.transaction(write=True) as db:
        identity = handoff.checkpoint.transformation_version
        if damage in {'historical','unknown','malformed','run'}:
            changed = {
                'historical':identity.replace(identity.split(':')[1],historical_v1.LOGIC_SHA256),
                'unknown':identity.replace(identity.split(':')[1],'0'*64),
                'malformed':'m4-v2:broken', 'run':identity[:-64]+'0'*64,
            }[damage]
            db.execute('PRAGMA ignore_check_constraints=ON')  # Corrupt disposable test data only.
            db.execute('UPDATE etl_checkpoints SET transformation_version=?',(changed,))
        elif damage in {'order','mask'}:
            db.execute('PRAGMA ignore_check_constraints=ON')
            order = list(handoff.checkpoint.invalid_mask_order)
            order = [order[1],order[0],*order[2:]] if damage == 'order' else []
            db.execute('UPDATE etl_checkpoints SET invalid_mask_order=?',(json.dumps(order),))
        elif damage == 'settings':
            db.execute('UPDATE etl_checkpoints SET settings_sha256=?',('0'*64,))
        elif damage == 'accepted':
            db.execute('UPDATE etl_checkpoints SET accepted_sha256=?',('0'*64,))
        else:
            db.execute("UPDATE data_quality_events SET message='tampered' WHERE event_id=(SELECT min(event_id) FROM data_quality_events)")
    before = state(store)
    with pytest.raises(ETLRecoveryError) as caught:
        SQLiteBatchProcessor(store, settings).process(run)
    assert caught.value.code == code
    assert state(store) == before


def test_loader_rechecks_run_and_settings_before_writes(context):
    store, settings = context
    run = register(context)
    handoff = BatchETLPipeline(settings, SQLiteETLRepository(store)).prepare(run)
    before = state(store)
    try:
        with pytest.raises(ETLRecoveryError) as caught:
            SQLiteBusinessLoader(store,settings).load(replace(handoff,ingestion_run_id=uuid4()))
        assert caught.value.code == 'MASK_ORDER_CHANGED'
        with pytest.raises(ETLRecoveryError) as caught:
            SQLiteBusinessLoader(store,settings.model_copy(update={'etl_max_quarantine_ratio':.2})).load(handoff)
        assert caught.value.code == 'SETTINGS_CHANGED'
        assert state(store) == before
    finally:
        handoff.workspace.discard_owned()


def test_native_m4_transaction_rollback_and_retry(context, monkeypatch):
    store, settings = context
    run = register(context)
    repo = SQLiteETLRepository(store)
    repo.begin_batch_validation(run)
    before = state(store)
    original = etl.insert
    def fail(db, table, values):
        result = original(db, table, values)
        if table == 'data_quality_events':
            raise RuntimeError('Injected after evidence insert')
        return result
    with monkeypatch.context() as patch:
        patch.setattr(etl,'insert',fail)
        with pytest.raises(RuntimeError, match='Injected'):
            SQLiteBatchProcessor(store,settings).process(run)
    assert state(store) == before
    assert not before['etl_checkpoints'] and not before['data_quality_events']
    assert not SQLiteBatchProcessor(store,settings).process(run).replay


def test_native_m5_transaction_rollback_retains_m4_and_recovers(context, monkeypatch):
    store, settings = context
    run = register(context)
    handoff = BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run)
    handoff.workspace.discard_owned()
    before = state(store)
    original = processing._merge
    def fail(db,spec):
        original(db,spec)
        if spec.name == 'orders':
            raise RuntimeError('Injected after business merge')
    with monkeypatch.context() as patch:
        patch.setattr(processing,'_merge',fail)
        with pytest.raises(RuntimeError, match='Injected'):
            SQLiteBatchProcessor(store,settings).process(run)
    assert state(store) == before
    assert not SQLiteBatchProcessor(store,settings).process(run).replay
    after = state(store)
    for name in ('etl_checkpoints','data_quality_events','quarantined_records'):
        assert after[name] == before[name]


@pytest.mark.parametrize('completed', [False, True])
def test_native_checkpoint_backup_restore_and_recovery(context, completed):
    store, settings = context
    run = register(context)
    for path in settings.archive_folder.iterdir():
        path.chmod(0o600)
    handoff = BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run)
    handoff.workspace.discard_owned()
    with SQLiteWorker(store,settings) as worker:
        if completed:
            worker.process(run)
            with worker.store.transaction(write=True) as db:
                db.execute("UPDATE ingestion_runs SET status='COMPLETED'")
        before = state(worker.store)
        artifact = create_backup(worker,store.root.parent/'backups')
        assert artifact.archives_verified == artifact.checkpoints_verified == 1
        assert state(worker.store) == before
    target, target_settings = target_context(context)
    restore_backup(artifact.directory,target,target_settings)
    assert state(target) == before
    with SQLiteWorker(target,target_settings) as restarted:
        result = restarted.process(run)
        assert result.replay is completed
        after = state(restarted.store)
        for name in ('etl_checkpoints','data_quality_events','quarantined_records'):
            assert after[name] == before[name]


def test_evidence_mismatch_closes_scratch_iterator_before_cleanup(context, monkeypatch):
    from contextlib import contextmanager
    store, settings = context
    run = register(context)
    repository = SQLiteETLRepository(store)
    handoff = BatchETLPipeline(settings,repository).prepare(run)
    with store.transaction(write=True) as db:
        db.execute("UPDATE data_quality_events SET message='tampered' WHERE event_id=(SELECT min(event_id) FROM data_quality_events)")
    active = []
    original = handoff.workspace.dq_session
    @contextmanager
    def track(**kwargs):
        with original(**kwargs) as db:
            active.append(db)
            try:
                yield db
            finally:
                active.remove(db)
    monkeypatch.setattr(handoff.workspace,'dq_session',track)
    try:
        with pytest.raises(ETLRecoveryError, match='Ordered persisted DQ evidence'):
            repository.verify_batch_recovery(handoff)
        assert not active
    finally:
        handoff.workspace.discard_owned()


def test_native_identity_normalizes_windows_checkout_line_endings(identity_tree):
    before = native.transformation_version_native(RUN,ORDER)
    for name in native.LOGIC_FILES:
        path = identity_tree/name
        path.write_bytes(path.read_bytes().replace(b'\r\n',b'\n').replace(b'\n',b'\r\n'))
    assert native.transformation_version_native(RUN,ORDER) == before
