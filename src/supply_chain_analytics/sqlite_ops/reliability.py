"""Opt-in SQLite worker ownership, WAL durability and bounded restart recovery.

The kernel lock, not a PID or timestamp, grants ownership. No AI provider is
called here, and no SQL write transaction spans external work. The application
default remains unchanged; SQLite automation enters SQLiteWorker before intake.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import hashlib
import os
import sqlite3
import time
from threading import RLock
from uuid import UUID, uuid4
from typing import TypeVar

from supply_chain_analytics.config.settings import Settings

from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.models import ETLRecoveryError
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, update_run, now
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor, SQLiteProcessingResult

Result = TypeVar("Result")


class WorkerOwnershipError(RuntimeError):
    """Worker ownership, path identity or recovery preconditions are unsafe."""


def require(value: object, message: str) -> None:
    if not value:
        raise WorkerOwnershipError(message)


def _kernel_lock(fd, *, release=False):
    if os.name == 'posix':
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN if release else fcntl.LOCK_EX | fcntl.LOCK_NB)
    elif os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    else:
        raise WorkerOwnershipError('OS worker locking is unavailable')


class WorkerLease:
    """Private persistent lock file. Never unlink it: doing so permits split locks."""
    def __init__(self, store: SQLiteOperationalStore, *, allow_missing: bool = False) -> None:
        self.store, self.allow_missing = store, allow_missing
        self.fd = None
        self._mutex = RLock()
        self.pid, self.token = os.getpid(), uuid4().hex
        self.lock_root = store.root.parent / 'worker-ownership'
        key = hashlib.sha256(str(store.path).encode()).hexdigest()
        self.path = self.lock_root / (key + '.lock')

    def _binding(self):
        if not self.store.path.exists():
            return None
        stat = self.store.path.stat()
        return [stat.st_dev, stat.st_ino]

    def _read(self):
        os.lseek(self.fd, 0, os.SEEK_SET)
        payload = os.read(self.fd, 4097)
        require(len(payload) <= 4096, 'Worker metadata exceeds bound')
        return json.loads(payload) if payload else None

    def _save(self):
        self.metadata = dict(version=1, database=str(self.store.path), binding=self.binding,
                             pid=self.pid, token=self.token)
        payload = json.dumps(self.metadata, sort_keys=True).encode()
        os.lseek(self.fd, 0, os.SEEK_SET)
        require(os.write(self.fd, payload) == len(payload), 'Worker metadata write failed')
        os.ftruncate(self.fd, len(payload))
        os.fsync(self.fd)

    def __enter__(self):
        require(self.fd is None, 'Worker lease is already entered')
        storage._paths(self.store.path, self.store.root, self.store.scratch_root, create=self.allow_missing)
        require(self.allow_missing or self.store.path.exists(), 'Worker database is missing')
        require(not self.allow_missing or not self.store.path.exists(), 'Restore never replaces a database')
        if self.allow_missing:
            with os.scandir(self.store.root) as entries:
                require(next(entries, None) is None, 'Restore requires an empty database directory')
        require(not self.lock_root.resolve().is_relative_to(self.store.scratch_root.resolve()) and
                not self.store.scratch_root.resolve().is_relative_to(self.lock_root.resolve()), 'Worker lock root overlaps scratch')
        spool._prepare_root(self.lock_root)
        spool._safe_component(self.path)
        if self.path.exists():
            spool._acl(self.path)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
        self.fd = os.open(self.path, flags, 0o600)
        try:
            spool._acl(self.path)
            try:
                _kernel_lock(self.fd)
            except OSError as error:
                raise WorkerOwnershipError('Another SQLite worker owns this database') from error
            prior = self._read()
            self.binding = self._binding()
            if prior:
                require(prior.get('version') == 1 and prior.get('database') == str(self.store.path)
                        and prior.get('binding') == self.binding, 'Worker database binding differs')
            self._save()
            self.assert_owned()
            return self
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise

    def assert_owned(self) -> None:
        # Intake and automation threads share one lease descriptor. Serialize
        # seeks/reads (and Windows byte locking) to avoid false ownership loss.
        with self._mutex:
            self._assert_owned()

    def _assert_owned(self) -> None:
        require(self.fd is not None and os.getpid() == self.pid, 'Worker lease is inactive or inherited')
        spool._safe_component(self.path)
        spool._acl(self.path)
        descriptor, current = os.fstat(self.fd), self.path.stat()
        require((descriptor.st_dev, descriptor.st_ino) == (current.st_dev, current.st_ino), 'Worker lock file was replaced')
        # Detect replacement, lost descriptor ownership and another owner's token.
        if os.name == 'posix':
            _kernel_lock(self.fd)
        require(self._read() == self.metadata and self._binding() == self.binding, 'Worker ownership was lost')
        storage._paths(self.store.path, self.store.root, self.store.scratch_root)

    def bind_created_database(self) -> None:
        require(self.allow_missing and self.binding is None, 'Only a new restore may bind storage')
        self.binding = self._binding()
        require(self.binding is not None, 'Restored database is missing')
        self._save()
        self.assert_owned()

    def __exit__(self, *args):
        if self.fd is not None:
            try:
                # A forked child may close its inherited FD, never unlock the
                # parent's shared open-file-description lock.
                if os.getpid() == self.pid:
                    _kernel_lock(self.fd, release=True)
            finally:
                os.close(self.fd)
                self.fd = None


@dataclass(frozen=True)
class LeasedStore(SQLiteOperationalStore):
    lease: WorkerLease | None = field(default=None, repr=False, compare=False)

    @contextmanager
    def transaction(self, *, write=False):
        require(self.lease is not None and self.path == self.lease.store.path and self.root == self.lease.store.root,
                'Matching worker ownership required')
        self.lease.assert_owned()
        with super().transaction(write=write) as db:
            yield db
            # This runs before the enclosing context commits the transaction.
            self.lease.assert_owned()


def enable_wal(store: SQLiteOperationalStore, lease: WorkerLease) -> SQLiteOperationalStore:
    lease.assert_owned()
    require(store.path == lease.store.path and store.root == lease.store.root, 'Lease and database differ')
    db = storage._open(store.path, store.root, store.scratch_root, journal_mode=None, busy_timeout_ms=250)
    try:
        storage._validate(db)
        require(db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal', 'WAL activation failed')
        storage._configure(db, read_only=False, journal_mode='WAL', busy_timeout_ms=250)
        lease.assert_owned()
    finally:
        db.close()
    return LeasedStore(store.path, store.root, store.scratch_root, 'WAL', 250, lease)


def retry_locked(operation: Callable[[], Result], *, attempts: int = 3, delay: float = .02) -> Result:
    """Retry only a complete idempotent operation on SQLITE_BUSY/SQLITE_LOCKED."""
    require(type(attempts) is int and 1 <= attempts <= 3 and 0 <= delay <= .1, 'Invalid retry bound')
    for attempt in range(attempts):
        try:
            return operation()
        except sqlite3.OperationalError as error:
            code = (getattr(error, 'sqlite_errorcode', 0) or 0) & 255
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt + 1 == attempts:
                raise
            time.sleep(delay)


@dataclass(frozen=True)
class RecoveryOutcome:
    run_id: UUID
    disposition: str
    code: str | None = None


class SQLiteWorker:
    def __init__(self, store: SQLiteOperationalStore, settings: Settings) -> None:
        self.original_store, self.settings = store, settings
        self.lease = WorkerLease(store)
        self.anchor = None

    def __enter__(self):
        for boundary in (self.original_store.root, self.original_store.scratch_root):
            archive = self.settings.archive_folder.resolve()
            boundary = boundary.resolve()
            require(not archive.is_relative_to(boundary) and not boundary.is_relative_to(archive),
                    'Archive storage must be separate from database and scratch')
        self.lease.__enter__()
        try:
            self.store = enable_wal(self.original_store, self.lease)
            self.anchor = storage.open_database(self.store.path, root=self.store.root,
                scratch_root=self.store.scratch_root, journal_mode='WAL', busy_timeout_ms=250)
            self.processor = SQLiteBatchProcessor(self.store, self.settings)
            return self
        except BaseException:
            if self.anchor is not None:
                self.anchor.close()
                self.anchor = None
            self.lease.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        try:
            if self.anchor is not None:
                self.anchor.close()
                self.anchor = None
        finally:
            self.lease.__exit__(*args)

    def _verify_archive(self, run_id):
        source = SQLiteETLRepository(self.store).load_input(run_id)
        pipeline = ETLPipeline(self.settings, SQLiteETLRepository(self.store))
        path = pipeline._resolve_archive_path(source.archived_path)
        spool._acl(self.settings.archive_folder)
        spool._safe_component(path)
        spool._acl(path)
        pipeline._verify_archive(path, source)

    def claim(self, run_id: UUID) -> None:
        self.lease.assert_owned()
        self._verify_archive(run_id)  # No SQL write transaction spans file hashing.
        with self.store.transaction(write=True) as db:
            source, checkpoint, run = SQLiteETLRepository._header(db, run_id)
            if run['status'] in {'RECEIVED', 'VALIDATING'}:
                require(checkpoint is None and not SQLiteETLRepository._has_evidence(db, run_id),
                        'Interrupted validation has ambiguous durable evidence')
                if run['status'] == 'RECEIVED':
                    update_run(db, run_id, dict(status='VALIDATING', started_at=now()))
                return
            if run['status'] not in {'TRANSFORMING','REJECTED','ANALYTICS_READY','COMPLETED'}:
                raise ETLRecoveryError('MANUAL_RECOVERY_REQUIRED', 'Run state needs manual review')
            if checkpoint is None or not checkpoint['transformation_version'].startswith('m4-v2:'):
                raise ETLRecoveryError('CHECKPOINT_MISSING', 'A compatible v2 checkpoint is required')

    def process(self, run_id: UUID) -> SQLiteProcessingResult:
        def operation():
            self.claim(run_id)
            result = self.processor.process(run_id)
            self.lease.assert_owned()
            return result
        return retry_locked(operation)

    def recover(self, *, limit: int = 64) -> Iterator[RecoveryOutcome]:
        """Bounded startup sweep. AI_PENDING is retained for operator review."""
        require(type(limit) is int and 1 <= limit <= 5000, 'Invalid recovery limit')
        cursor = ('', '')
        remaining = limit
        while remaining:
            with self.store.transaction() as db:
                rows = db.execute("SELECT ingestion_run_id,received_at,status FROM ingestion_runs WHERE source_type='folder' AND completed_at IS NULL AND (received_at,ingestion_run_id)>(?,?) ORDER BY received_at,ingestion_run_id LIMIT ?", (*cursor,min(64,remaining))).fetchall()
            if not rows:
                return
            for row in rows:
                cursor = (row['received_at'],row['ingestion_run_id'])
                remaining -= 1
                run_id = UUID(row['ingestion_run_id'])
                if row['status'] == 'AI_PENDING':
                    yield RecoveryOutcome(run_id, 'MANUAL_RECOVERY', 'AI_OUTCOME_UNRESOLVED')
                    continue
                try:
                    result = self.process(run_id)
                    yield RecoveryOutcome(run_id, 'REPLAYED' if result.replay else result.batch_status.value)
                except ETLRecoveryError as error:
                    yield RecoveryOutcome(run_id, 'MANUAL_RECOVERY', error.code)
