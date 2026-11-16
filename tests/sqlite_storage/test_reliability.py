"""Private SQLite-only reliability tests; all provider/network calls forbidden."""
from pathlib import Path
import json
import os
import select
import socket
import sqlite3
import subprocess
import sys

import pytest

from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, WorkerLease, WorkerOwnershipError, retry_locked
from supply_chain_analytics.sqlite_ops.backup import create_backup, restore_backup, _sha
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.models import ETLRecoveryError, ETLTechnicalError
from supply_chain_analytics.loading.models import LoadContractError
from tests.sqlite_storage.test_processing import context, register, state


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args,**kwargs):
        raise AssertionError('Reliability tests forbid PostgreSQL and network access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket,'connect',forbidden)
    monkeypatch.setattr(socket.socket,'connect_ex',forbidden)
    monkeypatch.setattr(socket,'create_connection',forbidden)


def registered(context):
    run=register(context)
    store,settings=context
    for path in settings.archive_folder.iterdir():
        path.chmod(0o600)
    return run


def target_context(context):
    store,settings=context
    parent=store.root.parent/'restored'
    parent.mkdir(mode=0o700)
    root=parent/'permanent'
    target=SQLiteOperationalStore(root/'restored.sqlite',root,parent/'scratch')
    return target,settings.model_copy(update={'etl_scratch_folder':target.scratch_root})


def test_wal_full_durability_ownership_and_completed_restart(context):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        result=worker.process(run)
        active=worker.store
        before=state(active)
        assert not result.replay
        with active.transaction() as db:
            assert db.execute('PRAGMA journal_mode').fetchone()[0]=='wal'
            assert db.execute('PRAGMA synchronous').fetchone()[0]==2
            assert db.execute('PRAGMA busy_timeout').fetchone()[0]==250
            assert db.execute('PRAGMA wal_autocheckpoint').fetchone()[0]==1000
        with pytest.raises(WorkerOwnershipError,match='Another'):
            with SQLiteWorker(store,settings):
                pytest.fail('Competing worker entered')
    with pytest.raises(storage.SQLiteStorageError,match='journal'):
        with store.transaction():
            pass  # Ordinary foundation opens still require explicit journal policy.
    with SQLiteWorker(store,settings) as restarted:
        outcomes=list(restarted.recover())
        assert len(outcomes)==1 and outcomes[0].disposition=='REPLAYED'
        assert state(restarted.store)==before
    with pytest.raises(WorkerOwnershipError):
        active.transaction().__enter__()


def test_validation_claim_recovery_and_ambiguous_evidence_refusal(context):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        worker.claim(run)
        with worker.store.transaction() as db:
            assert db.execute('SELECT status FROM ingestion_runs').fetchone()[0]=='VALIDATING'
        assert not worker.process(run).replay


def test_worker_loss_aborts_before_commit(context):
    store,settings=context
    registered(context)
    with SQLiteWorker(store,settings) as worker:
        before=state(worker.store)
        with pytest.raises(WorkerOwnershipError,match='lost'):
            with worker.store.transaction(write=True) as db:
                db.execute("UPDATE ingestion_runs SET status='FAILED'")
                payload=json.loads(worker.lease.path.read_text())
                payload['token']='changed'
                worker.lease.path.write_text(json.dumps(payload))
        # Use an ordinary explicitly WAL-aware reader after fencing failure.
        read=SQLiteOperationalStore(store.path,store.root,store.scratch_root,'WAL')
        assert state(read)==before


def test_retry_is_narrow_and_bounded(monkeypatch):
    calls=[]
    error=sqlite3.OperationalError('test contention')
    error.sqlite_errorcode=sqlite3.SQLITE_BUSY
    def blocked():
        calls.append(1)
        raise error
    monkeypatch.setattr('supply_chain_analytics.sqlite_ops.reliability.time.sleep',lambda delay: None)
    with pytest.raises(sqlite3.OperationalError):
        retry_locked(blocked)
    assert len(calls)==3
    calls.clear()
    error.sqlite_errorcode=sqlite3.SQLITE_CORRUPT
    with pytest.raises(sqlite3.OperationalError):
        retry_locked(blocked)
    assert len(calls)==1


def test_actual_writer_contention_cannot_change_run(context):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        before=state(worker.store)
        with worker.store.transaction(write=True):
            with pytest.raises(sqlite3.OperationalError) as error:
                worker.claim(run)
            assert error.value.sqlite_errorcode & 255 == sqlite3.SQLITE_BUSY
        assert state(worker.store)==before


def test_ai_pending_is_never_reissued_by_recovery(context):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        worker.process(run)
        with worker.store.transaction(write=True) as db:
            db.execute("UPDATE ingestion_runs SET status='AI_PENDING'")
        before=state(worker.store)
        outcome=list(worker.recover())[0]
        assert outcome.code=='AI_OUTCOME_UNRESOLVED'
        assert state(worker.store)==before
        # The OS lease holds no SQL transaction while other application work runs.
        with worker.store.transaction(write=True) as db:
            db.execute("UPDATE ingestion_runs SET failure_message='separate short transaction'")


def test_backup_open_wal_database_and_verified_new_target_restore(context):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        worker.process(run)
        before=state(worker.store)
        artifact=create_backup(worker,store.root.parent/'backups')
        assert artifact.archives_verified==artifact.checkpoints_verified==1
        assert state(worker.store)==before
        with worker.store.transaction(write=True) as db:
            db.execute("UPDATE ingestion_runs SET failure_message='after backup snapshot'")
        assert artifact.directory.stat().st_mode & 0o777==0o700
        target,target_settings=target_context(context)
        restore_backup(artifact.directory,target,target_settings)
        assert state(target)==before
        with pytest.raises(WorkerOwnershipError,match='existing'):
            restore_backup(artifact.directory,target,target_settings)
    with SQLiteWorker(target,target_settings) as restarted:
        assert restarted.process(run).replay
        assert state(restarted.store)==before


@pytest.mark.parametrize('damage',['bytes','schema','checkpoint','archive','business','missing_checkpoint'])
def test_bad_backup_or_recovery_input_refused_without_target_creation(context,damage):
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        worker.process(run)
        artifact=create_backup(worker,store.root.parent/'backups')
    path=artifact.directory/'database/snapshot.sqlite'
    if damage=='bytes':
        with path.open('r+b') as stream:
            stream.write(b'CORRUPT!')
    elif damage=='archive':
        (settings.archive_folder/f'{run}.csv').write_bytes(b'tampered')
    else:
        backup_store=SQLiteOperationalStore(path,path.parent,store.scratch_root)
        with backup_store.transaction(write=True) as db:
            if damage=='schema':
                db.execute('PRAGMA user_version=99')
            elif damage=='checkpoint':
                db.execute('UPDATE etl_checkpoints SET accepted_sha256=?',('0'*64,))
            elif damage=='missing_checkpoint':
                db.execute('DELETE FROM data_quality_events')
                db.execute('DELETE FROM quarantined_records')
                db.execute('DELETE FROM etl_checkpoints')
            else:
                db.execute('DELETE FROM shipments WHERE shipment_id=(SELECT min(shipment_id) FROM shipments)')
        # Even a matching byte checksum cannot bypass semantic restore checks.
        manifest_path=artifact.directory/'manifest.json'
        manifest=json.loads(manifest_path.read_text())
        manifest.update(database_sha256=_sha(path),size_bytes=path.stat().st_size)
        manifest_path.write_text(json.dumps(manifest))
    target,target_settings=target_context(context)
    expected={'bytes':WorkerOwnershipError,'schema':storage.SQLiteStorageError,
              'checkpoint':ETLRecoveryError,'archive':ETLRecoveryError,'business':LoadContractError,
              'missing_checkpoint':WorkerOwnershipError}
    with pytest.raises(expected[damage]):
        restore_backup(artifact.directory,target,target_settings)
    assert not target.path.exists()


CHILD=r'''
import socket,sqlite3,sys,json,os
from pathlib import Path
from uuid import UUID
import importlib.abc
class DriverBlocker(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'psycopg','psycopg_binary'}:
   raise AssertionError('Offline child prohibits PostgreSQL imports')
sys.meta_path.insert(0,DriverBlocker())
def forbidden(*a,**kw): raise AssertionError("offline child network")
socket.socket.connect=socket.socket.connect_ex=socket.create_connection=forbidden
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from supply_chain_analytics.sqlite_ops import processing
parent=Path(sys.argv[1]); action=sys.argv[2]; run=UUID(sys.argv[3])
store=SQLiteOperationalStore(parent/'permanent/business.sqlite',parent/'permanent',parent/'scratch')
settings=Settings(_env_file=None,DATABASE_URL=None,archive_folder=parent/'archive',
 input_folder=parent/'inbox',rejected_folder=parent/'rejected',log_folder=parent/'logs',
 etl_scratch_folder=parent/'scratch',etl_source_chunk_rows=5000,automatic_ai_generation=False)
if action=='m4':
 original=processing.SQLiteBusinessLoader.load
 def pause(self,handoff):
  print('READY',flush=True); sys.stdin.readline()
  return original(self,handoff)
 processing.SQLiteBusinessLoader.load=pause
elif action=='m5':
 original=processing._merge
 def pause(db,spec):
  original(db,spec)
  if spec.name=='orders':
   print('READY',flush=True);sys.stdin.readline()
 processing._merge=pause
with SQLiteWorker(store,settings) as worker:
 if action=='recover':
  results=list(worker.recover())
  print(json.dumps({'pid':os.getpid(),'results':[r.disposition for r in results]}),flush=True)
 else:
  result=worker.process(run)
  print(json.dumps({'pid':os.getpid(),'replay':result.replay}),flush=True)
'''


def child(context,run,action):
    store,settings=context
    environment={key:value for key,value in os.environ.items() if key.upper()!='DATABASE_URL' and not key.upper().startswith('PG')}
    environment.update(PYTHONDONTWRITEBYTECODE='1')
    return subprocess.Popen([sys.executable,'-B','-c',CHILD,str(store.root.parent),action,str(run)],
        text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment)


def ready(process):
    assert select.select([process.stdout],[],[],30)[0], 'Child did not reach guarded boundary'
    line=process.stdout.readline()
    assert line.strip()=='READY', (line,process.stderr.read() if process.poll() is not None else '')


@pytest.mark.skipif(sys.platform!='linux',reason='Linux subprocess pipe/kill integration')
@pytest.mark.parametrize('boundary',['m4','m5'])
def test_process_death_releases_ownership_and_recovers_without_duplicate_evidence(context,boundary):
    store,settings=context
    run=registered(context)
    process=child(context,run,boundary)
    try:
        ready(process)
        with pytest.raises(WorkerOwnershipError,match='Another'):
            with SQLiteWorker(store,settings):
                pass
        read=SQLiteOperationalStore(store.path,store.root,store.scratch_root,'WAL')
        before=state(read)
        assert before['etl_checkpoints'] and before['data_quality_events']
        assert not before['orders']
        process.kill()
        process.wait(timeout=10)
        recovery=child(context,run,'recover')
        stdout,stderr=recovery.communicate(timeout=45)
        assert recovery.returncode==0,stderr
        outcome=json.loads(stdout)
        assert outcome['pid']!=process.pid and outcome['results']==['READY_FOR_LOADING']
        after=state(read)
        assert after['orders']
        for table in ('etl_checkpoints','quarantined_records','data_quality_events'):
            assert after[table]==before[table]
        with SQLiteWorker(store,settings) as restarted:
            assert restarted.process(run).replay
    finally:
        if process.poll() is None:
            process.kill();process.wait(timeout=10)


@pytest.mark.skipif(sys.platform!='linux',reason='Linux subprocess pipe integration')
def test_reader_snapshot_sees_no_partial_m5_and_survives_commit(context):
    store,settings=context
    run=registered(context)
    process=child(context,run,'m5')
    try:
        ready(process)
        with pytest.raises(WorkerOwnershipError,match='Another'):
            with SQLiteWorker(store,settings):
                pass
        read=SQLiteOperationalStore(store.path,store.root,store.scratch_root,'WAL')
        with read.transaction() as snapshot:
            assert snapshot.execute('SELECT count(*) FROM orders').fetchone()[0]==0
            assert snapshot.execute('SELECT status FROM ingestion_runs').fetchone()[0]=='TRANSFORMING'
            process.stdin.write('COMMIT\n');process.stdin.flush()
            stdout,stderr=process.communicate(timeout=45)
            assert process.returncode==0,stderr
            assert snapshot.execute('SELECT count(*) FROM orders').fetchone()[0]==0
        with read.transaction() as snapshot:
            assert snapshot.execute('SELECT count(*) FROM orders').fetchone()[0]==12
            assert snapshot.execute('SELECT status FROM ingestion_runs').fetchone()[0]=='ANALYTICS_READY'
        before=state(read)
        recovery=child(context,run,'recover')
        try:
            stdout,stderr=recovery.communicate(timeout=45)
            assert recovery.returncode==0,stderr
            assert json.loads(stdout)['results']==['REPLAYED']
            assert state(read)==before
        finally:
            if recovery.poll() is None:
                recovery.kill();recovery.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill();process.wait(timeout=10)


def test_live_database_acl_checks_do_not_open_or_close_sqlite_lock_inodes(context,monkeypatch):
    store,settings=context
    registered(context)
    with SQLiteWorker(store,settings) as worker:
        original=os.open
        forbidden={store.path.name,*(store.path.name+suffix for suffix in ('-wal','-shm','-journal'))}
        def guarded(path,*args,**kwargs):
            if isinstance(path,(str,Path)) and Path(path).name in forbidden:
                pytest.fail('Python security check opened a SQLite-managed lock inode')
            return original(path,*args,**kwargs)
        monkeypatch.setattr(os,'open',guarded)
        with worker.store.transaction(write=True) as writer:
            writer.execute("UPDATE ingestion_runs SET failure_message='uncommitted'")
            worker.lease.assert_owned()
            with worker.store.transaction() as reader:
                assert reader.execute('SELECT failure_message FROM ingestion_runs').fetchone()[0] is None


def test_worker_binding_or_schema_mismatch_fails_closed(context):
    store,settings=context
    registered(context)
    with WorkerLease(store) as lease:
        path=lease.path
    before=state(store)
    metadata=json.loads(path.read_text())
    metadata['binding']=[0,0]
    path.write_text(json.dumps(metadata))
    with pytest.raises(WorkerOwnershipError,match='binding'):
        with SQLiteWorker(store,settings):
            pass
    assert state(store)==before


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_worker_rejects_incompatible_v1_and_v2_without_rewriting(context,version):
    store,settings=context
    run=registered(context)
    if version=='v1':
        ETLPipeline(settings,SQLiteETLRepository(store)).run(run)
    else:
        handoff=BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run)
        handoff.workspace.discard_owned()
        with store.transaction(write=True) as db:
            db.execute("UPDATE etl_checkpoints SET transformation_version=?",('m4-v2:'+('0'*64)+':'+('0'*64),))
    before=state(store)
    with SQLiteWorker(store,settings) as worker:
        outcomes=list(worker.recover())
        assert outcomes[0].disposition=='MANUAL_RECOVERY'
        assert outcomes[0].code==('CHECKPOINT_MISSING' if version=='v1' else 'TRANSFORMATION_CHANGED')
        assert state(worker.store)==before


def test_backup_timeout_and_restore_directory_safety(context,monkeypatch):
    from supply_chain_analytics.sqlite_ops import backup
    store,settings=context
    run=registered(context)
    with SQLiteWorker(store,settings) as worker:
        worker.process(run)
        before=state(worker.store)
        original=backup._copy_snapshot
        def stopped(*args,**kwargs):
            raise TimeoutError('injected backup deadline')
        monkeypatch.setattr(backup,'_copy_snapshot',stopped)
        with pytest.raises(TimeoutError):
            create_backup(worker,store.root.parent/'failed-backups')
        assert state(worker.store)==before
        assert not list((store.root.parent/'failed-backups').glob('*/manifest.json'))
        monkeypatch.setattr(backup,'_copy_snapshot',original)
        artifact=create_backup(worker,store.root.parent/'backups')
        # A different filename inside a live DB directory is still unsafe.
        target=SQLiteOperationalStore(store.root/'other.sqlite',store.root,store.scratch_root)
        with pytest.raises(WorkerOwnershipError,match='empty database directory'):
            restore_backup(artifact.directory,target,settings)
        assert not target.path.exists()
        assert state(worker.store)==before


def test_backup_pending_m4_recovers_after_restore_without_duplicate_evidence(context):
    store,settings=context
    run=registered(context)
    prepared=BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run)
    prepared.workspace.discard_owned()
    with SQLiteWorker(store,settings) as worker:
        before=state(worker.store)
        artifact=create_backup(worker,store.root.parent/'backups')
    target,target_settings=target_context(context)
    restore_backup(artifact.directory,target,target_settings)
    assert state(target)==before
    with SQLiteWorker(target,target_settings) as worker:
        outcome=list(worker.recover())
        assert outcome[0].disposition=='READY_FOR_LOADING'
        after=state(worker.store)
        assert after['orders']
        for table in ('etl_checkpoints','data_quality_events','quarantined_records'):
            assert after[table]==before[table]


@pytest.mark.parametrize('unsafe',['permissions','symlink','hardlink','unknown_entry'])
def test_wal_file_security_is_not_weakened(context,unsafe):
    store,settings=context
    registered(context)
    with SQLiteWorker(store,settings) as worker:
        path=store.path
        if unsafe=='permissions':
            path.chmod(0o644)
        elif unsafe=='hardlink':
            os.link(path,store.root.parent/'alias.sqlite')
        elif unsafe=='unknown_entry':
            (store.root/'foreign.txt').write_text('foreign')
        else:
            sidecar=Path(str(path)+'-journal')
            sidecar.symlink_to(store.root.parent/'outside')
        with pytest.raises((storage.SQLiteStorageError, ETLTechnicalError)):
            with worker.store.transaction():
                pass


def test_inherited_lease_cannot_release_parent_lock(context,monkeypatch):
    from supply_chain_analytics.sqlite_ops import reliability
    store,settings=context
    with WorkerLease(store) as lease:
        calls=[]
        with monkeypatch.context() as patch:
            patch.setattr(reliability.os,'getpid',lambda: lease.pid+1)
            patch.setattr(reliability,'_kernel_lock',lambda *args,**kwargs: calls.append(kwargs))
            with pytest.raises(WorkerOwnershipError,match='inherited'):
                lease.assert_owned()
            lease.__exit__(None,None,None)
        assert not calls
