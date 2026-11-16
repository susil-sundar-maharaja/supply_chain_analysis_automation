"""D3-3 safeguards: interrupted backup/restore, verifier fail-closed, leftover scratch.

Process-death cases kill a bounded disposable subprocess at a deterministic
READY boundary inside the real create_backup/restore_backup code path; ordinary
exceptions are never presented as process-kill evidence.
"""
from dataclasses import replace
import os
from pathlib import Path
import select
import subprocess
import sys
from uuid import uuid4

import pytest

from supply_chain_analytics.sqlite_ops import backup as b
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from tests.sqlite_storage.test_historical_recovery_v1 import (
    context, frozen, historical_origin, historical_python, offline,
)
from tests.sqlite_storage.test_historical_selected_v1 import append_run, ids
from tests.sqlite_storage.test_mixed_backup import all_state, artifact, configured, target_for


DEV = Path(__file__).resolve().parents[2]


CHILD_BACKUP = r'''
import socket,sys,json
from pathlib import Path
import importlib.abc
class DriverBlocker(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'psycopg','psycopg_binary'}:
   raise AssertionError('Offline child prohibits PostgreSQL imports')
sys.meta_path.insert(0,DriverBlocker())
def forbidden(*a,**kw): raise AssertionError('offline child network')
socket.socket.connect=socket.socket.connect_ex=socket.create_connection=forbidden
parent=Path(sys.argv[1]); archive=Path(sys.argv[2]); frozen=Path(sys.argv[3])
python=Path(sys.argv[4]); dev_root=Path(sys.argv[5]); backup_root=Path(sys.argv[6])
import supply_chain_analytics
assert Path(supply_chain_analytics.__file__).resolve().is_relative_to(dev_root), 'Child imported outside dev copy'
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from supply_chain_analytics.sqlite_ops import backup as b
store=SQLiteOperationalStore(parent/'permanent/business.sqlite',parent/'permanent',parent/'scratch')
settings=Settings(_env_file=None,DATABASE_URL=None,application_backend='sqlite',
 archive_folder=archive,etl_scratch_folder=store.scratch_root,etl_source_chunk_rows=5000,
 etl_max_quarantine_ratio=.1,automatic_ai_generation=False)
historical=b.HistoricalAudit(frozen,python)
original=b.audit_recovery
def pause(*args,**kwargs):
 # Kill boundary: snapshot copied and audited, manifest.json not yet written.
 result=original(*args,**kwargs)
 print('READY',flush=True); sys.stdin.readline()
 return result
b.audit_recovery=pause
with SQLiteWorker(store,settings) as worker:
 b.create_backup(worker,backup_root,historical=historical)
'''

CHILD_RESTORE = r'''
import socket,sys,json
from pathlib import Path
import importlib.abc
class DriverBlocker(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'psycopg','psycopg_binary'}:
   raise AssertionError('Offline child prohibits PostgreSQL imports')
sys.meta_path.insert(0,DriverBlocker())
def forbidden(*a,**kw): raise AssertionError('offline child network')
socket.socket.connect=socket.socket.connect_ex=socket.create_connection=forbidden
parent=Path(sys.argv[1]); archive=Path(sys.argv[2]); frozen=Path(sys.argv[3])
python=Path(sys.argv[4]); dev_root=Path(sys.argv[5]); artifact_dir=Path(sys.argv[6]); target_parent=Path(sys.argv[7])
import supply_chain_analytics
assert Path(supply_chain_analytics.__file__).resolve().is_relative_to(dev_root), 'Child imported outside dev copy'
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops import backup as b
store=SQLiteOperationalStore(parent/'permanent/business.sqlite',parent/'permanent',parent/'scratch')
settings=Settings(_env_file=None,DATABASE_URL=None,application_backend='sqlite',
 archive_folder=archive,etl_scratch_folder=store.scratch_root,etl_source_chunk_rows=5000,
 etl_max_quarantine_ratio=.1,automatic_ai_generation=False)
historical=b.HistoricalAudit(frozen,python)
target=SQLiteOperationalStore(target_parent/'db/result.sqlite',target_parent/'db',target_parent/'scratch')
ts=settings.model_copy(update={'etl_scratch_folder':target.scratch_root})
original=b._copy_snapshot
def pause(*args,**kwargs):
 # Kill boundary: WorkerLease held and target file exclusively created,
 # before any snapshot byte reaches the destination.
 print('READY',flush=True); sys.stdin.readline()
 return original(*args,**kwargs)
b._copy_snapshot=pause
b.restore_backup(artifact_dir,target,ts,historical=historical)
'''


def child(configured, script, extra):
    store, settings, historical = configured
    environment = {key: value for key, value in os.environ.items()
                   if key.upper() != 'DATABASE_URL' and not key.upper().startswith('PG')}
    environment.update(
        PYTHONDONTWRITEBYTECODE='1',
        PYTHONPATH=os.pathsep.join((str(DEV / 'src'), str(DEV))),
    )
    argv = [sys.executable, '-B', '-c', script, str(store.root.parent),
            str(settings.archive_folder), str(historical.source_root),
            str(historical.python_executable), str(DEV), *map(str, extra)]
    return subprocess.Popen(argv, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=environment, cwd=str(DEV))


def ready(process):
    assert select.select([process.stdout], [], [], 90)[0], 'Child did not reach guarded boundary'
    line = process.stdout.readline()
    assert line.strip() == 'READY', (line, process.stderr.read() if process.poll() is not None else '')


def kill(process):
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux subprocess pipe/kill integration')
def test_interrupted_backup_leaves_unrestorable_orphan_and_new_backup_succeeds(configured):
    store, settings, historical = configured
    before = all_state(store)
    backup_root = store.root.parent/'backups'
    process = child(configured, CHILD_BACKUP, [backup_root])
    try:
        ready(process)
        kill(process)
    finally:
        kill(process)
    entries = list(backup_root.iterdir())
    assert len(entries) == 1 and entries[0].is_dir()
    orphan = entries[0]
    # No accepted manifest exists, so the directory is never a valid backup.
    assert not (orphan/'manifest.json').exists()
    assert not (orphan/'manifest.pending').exists()
    assert (orphan/'database/snapshot.sqlite').is_file()
    target, ts = target_for(store, settings)
    with pytest.raises(Exception):
        b.restore_backup(orphan, target, ts, historical=historical)
    assert not target.path.exists()
    # Operator-safe retry: a new backup operation, never reuse of the orphan.
    art = artifact(configured)
    assert art.directory != orphan and (art.directory/'manifest.json').is_file()
    retry_target, retry_ts = target_for(store, settings)
    b.restore_backup(art.directory, retry_target, retry_ts, historical=historical)
    assert all_state(retry_target) == before
    # The orphan stays for operator review; automation never deletes it.
    assert orphan.exists() and not (orphan/'manifest.json').exists()


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux subprocess pipe/kill integration')
def test_interrupted_restore_refuses_target_until_operator_cleanup_then_retry_succeeds(configured):
    store, settings, historical = configured
    before = all_state(store)
    art = artifact(configured)
    target, ts = target_for(store, settings)
    process = child(configured, CHILD_RESTORE, [art.directory, target.root.parent])
    try:
        ready(process)
        kill(process)
    finally:
        kill(process)
    # The interrupted restore left an incomplete destination file behind.
    assert target.path.is_file() and target.path.stat().st_size == 0
    with pytest.raises(Exception, match='existing'):
        b.restore_backup(art.directory, target, ts, historical=historical)
    assert target.path.is_file()
    # Operator-controlled cleanup: remove only the incomplete database files.
    for entry in tuple(target.root.iterdir()):
        assert entry.name.startswith(target.path.name)
        entry.unlink()
    assert list(target.root.iterdir()) == []
    b.restore_backup(art.directory, target, ts, historical=historical)
    assert all_state(target) == before


def test_missing_historical_verifier_fails_closed_without_partial_restore(
        configured, context, frozen):
    store, settings, historical = configured
    native_run = append_run(context, frozen, native=True)
    assert native_run in ids(context[0])
    before = all_state(store)
    art = artifact(configured)
    assert art.checkpoints_verified == 2
    target, ts = target_for(store, settings)
    with pytest.raises(Exception, match='Historical verifier configuration required'):
        b.restore_backup(art.directory, target, ts, historical=None)
    # No partial or accepted restore destination exists after the failure.
    assert not target.path.exists()
    assert not target.root.exists() or not list(target.root.iterdir())
    # The verified artifact itself stays intact and restorable with the
    # correctly configured historical verifier.
    retry_target, retry_ts = target_for(store, settings)
    b.restore_backup(art.directory, retry_target, retry_ts, historical=historical)
    assert all_state(retry_target) == before == all_state(replace(store, journal_mode='WAL'))


def test_leftover_historical_audit_scratch_cannot_alter_subsequent_ingestion_or_checkpoints(
        configured, context, frozen):
    store, settings, historical = configured
    leftover = store.scratch_root/('historical-audit-'+str(uuid4()))
    leftover.mkdir(mode=0o700)
    payload = leftover/'partial-copy.sqlite'
    payload.write_bytes(b'leftover bytes from an interrupted historical audit')
    payload.chmod(0o600)
    # Subsequent real ingestion and checkpointing through the native path.
    run = append_run(context, frozen, native=True)
    assert run in ids(context[0])
    art = artifact(configured)
    assert art.checkpoints_verified == 2
    target, ts = target_for(store, settings)
    b.restore_backup(art.directory, target, ts, historical=historical)
    with target.transaction() as db:
        assert run in {row[0] for row in db.execute(
            'SELECT ingestion_run_id FROM etl_checkpoints')}
    # The leftover directory was never adopted, rewritten or removed.
    assert leftover.is_dir() and payload.read_bytes() == \
        b'leftover bytes from an interrupted historical audit'
