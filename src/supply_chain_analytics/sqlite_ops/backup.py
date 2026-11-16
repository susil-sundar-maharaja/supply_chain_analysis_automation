"""Consistent SQLite backup/restore with schema, archive and checkpoint audit.

Artifacts contain a standalone SQLite backup plus a small checksum manifest.
Raw archives remain immutable external recovery inputs, not CSV-to-JSON copies.
Restores exclusively create a NEW database and never replace a running/existing DB.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import sqlite3
import time
from uuid import UUID, uuid4

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.database.sqlite_schema import APPLICATION_ID, REVISION
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.native_identity import validate_native_identity
from supply_chain_analytics.recovery import historical_v1
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.processing import (
    SQLiteBatchProcessor, SQLiteBusinessLoader, _TrackedPipeline, LOADED_STATES,
)
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, WorkerLease, require


@dataclass(frozen=True)
class BackupArtifact:
    directory: Path
    database_sha256: str
    archives_verified: int
    checkpoints_verified: int


def _sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for data in iter(lambda: stream.read(1024*1024), b''):
            digest.update(data)
    return digest.hexdigest()


def _exclusive_file(path):
    spool._safe_component(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os,'O_NOFOLLOW',0), 0o600)
    binding = (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
    os.close(fd)
    try:
        spool._acl(path)
    except BaseException:
        _remove_target(path, binding)
        raise
    return binding


def _binding(path):
    info = path.stat(follow_symlinks=False)
    return info.st_dev, info.st_ino


def _remove_target(path, binding):
    # Never remove a replacement or follow a link. Roots are private and leased.
    spool._safe_component(path)
    require(_binding(path) == binding, 'Incomplete target ownership changed')
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = path.with_name(path.name+suffix)
        if sidecar.exists():
            spool._safe_component(sidecar)
            spool._acl(sidecar)
            sidecar.unlink()
    path.unlink()


def _fsync(path):
    with path.open('rb') as stream:
        os.fsync(stream.fileno())
    if os.name == 'posix':
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _copy_snapshot(source, target, *, timeout):
    require(0 < timeout <= 120, 'Invalid backup time bound')
    deadline = time.monotonic() + timeout
    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError('SQLite backup exceeded its time bound')
    destination = sqlite3.connect(target.as_uri()+'?mode=rw',uri=True,isolation_level=None,timeout=.25)
    try:
        # The backup API includes committed WAL frames and a consistent snapshot.
        source.backup(destination, pages=128, progress=progress, sleep=.01)
    finally:
        destination.close()


def _standalone(store):
    db = storage._open(store.path,store.root,store.scratch_root,journal_mode=None,busy_timeout_ms=250)
    try:
        storage._validate(db)
        require(db.execute('PRAGMA journal_mode=DELETE').fetchone()[0]=='delete', 'Backup could not become standalone')
        storage._configure(db,read_only=False,journal_mode='DELETE',busy_timeout_ms=250)
        require(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','Backup integrity failed')
        storage._validate(db)
    finally:
        db.close()
    storage._paths(store.path,store.root,store.scratch_root)
    _fsync(store.path)


@dataclass(frozen=True)
class _ReadOnlySnapshot(SQLiteOperationalStore):
    @contextmanager
    def transaction(self, *, write=False):
        db = storage.open_database(self.path,root=self.root,scratch_root=self.scratch_root,
            read_only=True,journal_mode=self.journal_mode,busy_timeout_ms=250)
        db.row_factory=sqlite3.Row
        try:
            if write:
                # Allow TEMP staging for business verification only. The main
                # database remains protected by the actual mode=ro SQLite URI.
                db.execute('PRAGMA query_only=OFF')
            db.execute('BEGIN')
            yield db
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        finally:
            db.close()


@dataclass(frozen=True)
class HistoricalAudit:
    """Explicit protected historical source/runtime; no environment discovery."""
    source_root: Path
    python_executable: Path


def _historical_batch(snapshot, settings, historical, selected, archives):
    require(historical is not None, 'Historical verifier configuration required')
    expected = sorted(selected)
    spool._prepare_root(snapshot.scratch_root)
    response = historical_v1.audit_selected_runs(
        historical.source_root, snapshot.path, settings.archive_folder,
        snapshot.scratch_root/('historical-audit-'+str(uuid4())),
        selected_run_ids=expected, quarantine_ratio=settings.etl_max_quarantine_ratio,
        python_executable=historical.python_executable)
    require(type(response) is dict and response.get('verified_run_ids') == expected and
            response.get('selected_run_audit') is True and
            response.get('full_recovery_audit') is False and
            response.get('profile') == historical_v1.profile()['format'] and
            response.get('archives_verified') == archives,
            'Historical audit inventory differs')
    return len(expected)


def audit_recovery(store: SQLiteOperationalStore, settings: Settings, *,
                   historical: HistoricalAudit | None = None) -> tuple[int, int]:
    """Read-only audit of every archive, checkpoint and completed business load.

    SQLite cursors stream inventory. Only one bounded M4 workspace exists at a
    time; no list of all source rows, archives or runs is constructed.
    """
    snapshot=_ReadOnlySnapshot(store.path,store.root,store.scratch_root,store.journal_mode,250)
    repository=SQLiteETLRepository(snapshot)
    checker=ETLPipeline(settings,repository)
    archives=checkpoints=0
    # All validators (including the subprocess) must see this exact standalone
    # file. Separate read transactions require protected, quiescent inputs.
    before = _sha(snapshot.path)
    with snapshot.transaction() as db:
        require(db.execute('PRAGMA journal_mode').fetchone()[0] == 'delete',
                'Recovery audit requires a standalone snapshot')
        require(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','Database integrity failed')
        require(db.execute('PRAGMA foreign_key_check').fetchone() is None, 'Foreign keys failed')
        inventory_count = db.execute('SELECT count(*) FROM etl_checkpoints').fetchone()[0]
        previous = ''
        selected = []
        for row in db.execute('SELECT archived_path,checksum_sha256,file_size_bytes FROM ingestion_files ORDER BY file_id'):
            path=checker._resolve_archive_path(row['archived_path'])
            spool._acl(settings.archive_folder)
            spool._safe_component(path)
            spool._acl(path)
            from types import SimpleNamespace
            checker._verify_archive(path,SimpleNamespace(checksum_sha256=row['checksum_sha256'],file_size_bytes=row['file_size_bytes']))
            archives+=1
        for row in db.execute('SELECT ingestion_run_id FROM etl_checkpoints ORDER BY ingestion_run_id'):
            run_id=UUID(row[0])
            require(str(run_id) == row[0] and row[0] > previous,
                    'Malformed or duplicate checkpoint run ID')
            previous = row[0]
            header=repository.load_batch_checkpoint(run_id)
            require(header[1] is not None, 'Checkpoint missing')
            identity = header[1]['transformation_version']
            require(isinstance(identity, str) and
                    re.fullmatch(r'm4-v2:[0-9a-f]{64}:[0-9a-f]{64}', identity) is not None,
                    'Backup contains incompatible or malformed checkpoint')
            # A stored digest selects a verifier; only that verifier can prove it.
            if identity.split(':')[1] == historical_v1.LOGIC_SHA256:
                selected.append(row[0])
                if len(selected) == historical_v1.MAX_SELECTED_RUNS:
                    checkpoints += _historical_batch(snapshot, settings, historical, selected, archives)
                    selected.clear()
                continue
            validate_native_identity(identity, run_id, header[1]['invalid_mask_order'])
            pipeline=_TrackedPipeline(settings,repository)
            try:
                if header[2]['status'] in LOADED_STATES:
                    processor=SQLiteBatchProcessor(snapshot,settings)
                    handoff=processor._completed_replay(pipeline,run_id,header)
                    # Read-only URI + TEMP staging catches valid-looking but
                    # missing/conflicting business records as well as bad hashes.
                    result=SQLiteBusinessLoader(snapshot,settings).load(handoff)
                    require(result.replay,'Backup verification attempted a new business load')
                else:
                    pipeline.reconstruct(run_id)
                checkpoints+=1
            finally:
                if pipeline.owned_handoff is not None and not pipeline.owned_handoff.workspace._closed:
                    pipeline.owned_handoff.workspace.discard_owned()
        if selected:
            checkpoints += _historical_batch(snapshot, settings, historical, selected, archives)
        require(checkpoints == inventory_count, 'Checkpoint audit inventory differs')
        require(db.execute("SELECT 1 FROM ingestion_runs r LEFT JOIN etl_checkpoints c ON c.ingestion_run_id=r.ingestion_run_id WHERE r.status IN ('TRANSFORMING','ANALYTICS_READY','AI_PENDING','COMPLETED') AND c.ingestion_run_id IS NULL LIMIT 1").fetchone() is None,
                'Backup run is missing its durable M4 checkpoint')
        # Partial evidence without a durable checkpoint is never a valid backup.
        for table in ('data_quality_events','quarantined_records'):
            require(db.execute(f'SELECT 1 FROM {table} e LEFT JOIN etl_checkpoints c ON c.ingestion_run_id=e.ingestion_run_id WHERE c.ingestion_run_id IS NULL LIMIT 1').fetchone() is None,
                    'Backup contains partial M4 evidence')
    require(_sha(snapshot.path) == before, 'Snapshot changed during recovery audit')
    return archives,checkpoints


def create_backup(worker: SQLiteWorker, backup_root: Path, *, timeout: float = 30,
                  historical: HistoricalAudit | None = None) -> BackupArtifact:
    worker.lease.assert_owned()
    backup_root=Path(backup_root)
    for boundary in (worker.store.root,worker.store.scratch_root,worker.settings.archive_folder):
        require(not backup_root.resolve().is_relative_to(boundary.resolve()) and
                not boundary.resolve().is_relative_to(backup_root.resolve()),'Backup root must be separate')
    root=spool._prepare_root(backup_root)
    directory=root/str(uuid4())
    directory.mkdir(mode=0o700)
    binding = _binding(directory)
    try:
        spool._acl(directory,secure=True)
        database_root=directory/'database'
        database_root.mkdir(mode=0o700)
        spool._acl(database_root,secure=True)
        target=database_root/'snapshot.sqlite'
        _exclusive_file(target)
        source=storage.open_database(worker.store.path,root=worker.store.root,scratch_root=worker.store.scratch_root,
            read_only=True,journal_mode='WAL',busy_timeout_ms=250)
        try:
            _copy_snapshot(source,target,timeout=timeout)
        finally:
            source.close()
        backup_store=SQLiteOperationalStore(target,database_root,worker.store.scratch_root)
        _standalone(backup_store)
        archives,checkpoints=audit_recovery(backup_store,worker.settings,historical=historical)
        worker.lease.assert_owned()
        checksum=_sha(target)
        manifest=dict(format=1,application_id=APPLICATION_ID,revision=REVISION,
            database_sha256=checksum,size_bytes=target.stat().st_size,
            archives_verified=archives,checkpoints_verified=checkpoints)
        pending=directory/'manifest.pending'
        fd=os.open(pending,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as stream:
            json.dump(manifest,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending,directory/'manifest.json')
        _fsync(directory/'manifest.json')
        return BackupArtifact(directory,checksum,archives,checkpoints)
    except BaseException:
        spool._safe_component(directory)
        require(_binding(directory) == binding, 'Incomplete backup ownership changed')
        shutil.rmtree(directory)
        raise


def _verified_artifact(directory, scratch_root):
    directory=Path(directory)
    spool._safe_component(directory)
    spool._verify_ntfs(directory)
    spool._acl(directory)
    manifest_path=directory/'manifest.json'
    spool._acl(manifest_path)
    require(manifest_path.stat().st_size<=16384,'Backup manifest exceeds bound')
    manifest=json.loads(manifest_path.read_text())
    require(manifest['format']==1 and manifest['application_id']==APPLICATION_ID and manifest['revision']==REVISION,
            'Backup identity or revision is incompatible')
    database_root=directory/'database'
    spool._acl(database_root)
    path=database_root/'snapshot.sqlite'
    spool._safe_component(path)
    spool._acl(path)
    require(path.stat().st_size==manifest['size_bytes'] and _sha(path)==manifest['database_sha256'],
            'Backup checksum differs')
    snapshot=SQLiteOperationalStore(path,database_root,scratch_root)
    # This also rejects drift and incompatible native schema metadata.
    with snapshot.transaction():
        pass
    return snapshot,manifest


def restore_backup(directory: Path, target: SQLiteOperationalStore, settings: Settings, *, timeout: float = 30,
                   historical: HistoricalAudit | None = None) -> SQLiteOperationalStore:
    """Verify first, then exclusively restore into a new private target database."""
    require(not target.path.exists(),'Restore never replaces an existing database')
    archive=settings.archive_folder.resolve()
    for boundary in (target.root,target.scratch_root):
        require(not archive.is_relative_to(boundary.resolve()) and not boundary.resolve().is_relative_to(archive),
                'Restore archive must be separate from database and scratch')
    require(target.journal_mode == 'DELETE','Restore target must request standalone DELETE storage')
    snapshot,manifest=_verified_artifact(directory,target.scratch_root)
    archives,checkpoints=audit_recovery(snapshot,settings,historical=historical)
    require((archives,checkpoints)==(manifest['archives_verified'],manifest['checkpoints_verified']),
            'Backup recovery inventory differs')
    with WorkerLease(target,allow_missing=True) as lease:
        binding = _exclusive_file(target.path)
        try:
            source=storage.open_database(snapshot.path,root=snapshot.root,scratch_root=snapshot.scratch_root,read_only=True)
            try:
                _copy_snapshot(source,target.path,timeout=timeout)
            finally:
                source.close()
            _standalone(target)
            require(audit_recovery(target,settings,historical=historical) == (archives,checkpoints),
                    'Restored recovery inventory differs')
            lease.bind_created_database()
        except BaseException:
            _remove_target(target.path, binding)
            raise
    # Restored storage is standalone DELETE. SQLiteWorker explicitly enables WAL
    # when starting it; pending AI attempts are retained, never sent again here.
    return target
