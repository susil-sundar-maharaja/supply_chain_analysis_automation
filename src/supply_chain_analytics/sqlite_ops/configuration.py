"""Shared SQLite-first application storage configuration; opening never initializes."""
import logging
from pathlib import Path

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

LOGGER = logging.getLogger(__name__)


def legacy_default_database_path() -> Path:
    """Pre-DEMO-M1 default location, checked only to warn before creating a new one."""
    return Path.home() / 'SupplyChainAnalytics' / 'database' / 'application.sqlite'


def configured_store(settings: Settings) -> SQLiteOperationalStore:
    """Resolve configured durable and scratch paths for the SQLite application."""
    if settings.application_backend != 'sqlite':
        raise ValueError('Select SCA_BACKEND=sqlite for SQLite operations')
    if any(path is None for path in (settings.sqlite_path, settings.sqlite_root, settings.sqlite_scratch_root)):
        raise ValueError('Explicit SQLite database, root and scratch paths are required')
    if settings.sqlite_scratch_root != settings.etl_scratch_folder:
        raise ValueError('SQLite and ETL scratch roots must match')
    return SQLiteOperationalStore(settings.sqlite_path, settings.sqlite_root,
        settings.sqlite_scratch_root, settings.sqlite_journal_mode)


def initialize_configured_database(settings: Settings) -> None:
    """Explicit first-time creation; refuse every existing destination."""
    from supply_chain_analytics.database.sqlite_storage import initialize_database
    from supply_chain_analytics.etl import spool
    from supply_chain_analytics.sqlite_ops.reliability import WorkerLease, enable_wal
    store = configured_store(settings)
    if store.path.exists():
        raise FileExistsError('SQLite database already exists; initialization refused')
    # A dedicated new state parent is safe to create. Existing parents are only
    # verified; existing permissions and existing database files are never repaired.
    spool._prepare_root(store.root.parent)
    with WorkerLease(store, allow_missing=True) as lease:
        initialize_database(store.path, root=store.root, scratch_root=store.scratch_root)
        lease.bind_created_database()
        if store.journal_mode == 'WAL':
            enable_wal(store, lease)


def ensure_configured_database(settings: Settings, *, wait_seconds: float = 30.0,
                               sleep=None, clock=None) -> bool:
    """Create a NEW empty database only when the configured file is missing.

    Serialized by a short creation lock so a watcher and dashboard starting
    together never see a half-created database. An existing file is never
    initialized, repaired, upgraded or replaced; returns True only when created.
    """
    import hashlib
    import os
    import time
    from supply_chain_analytics.etl import spool
    from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError, _kernel_lock
    sleep = time.sleep if sleep is None else sleep
    clock = time.monotonic if clock is None else clock
    store = configured_store(settings)
    spool._prepare_root(store.root.parent)
    lock_root = store.root.parent / 'worker-ownership'
    spool._prepare_root(lock_root)
    path = lock_root / (hashlib.sha256(str(store.path).encode()).hexdigest() + '.create.lock')
    spool._safe_component(path)
    if path.exists():
        spool._acl(path)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags, 0o600)
    locked = False
    try:
        spool._acl(path)
        deadline = clock() + wait_seconds
        while not locked:
            try:
                _kernel_lock(fd)
                locked = True
            except OSError as error:
                if clock() >= deadline:
                    raise WorkerOwnershipError('Another process is creating the SQLite database') from error
                sleep(0.2)
        if store.path.exists():
            return False
        legacy = legacy_default_database_path()
        if legacy.exists() and legacy.resolve() != store.path.resolve():
            LOGGER.warning('Old default SQLite database still exists at %s; a new empty '
                           'database is being created instead. Set SCA_SQLITE_PATH and '
                           'SCA_SQLITE_ROOT to keep using the old data.', legacy)
        LOGGER.info('Creating a new empty SQLite database at %s', store.path.resolve())
        initialize_configured_database(settings)
        return True
    finally:
        try:
            if locked:
                _kernel_lock(fd, release=True)
        finally:
            os.close(fd)


UPGRADE_COMMAND = 'python -m supply_chain_analytics.sqlite_ops.configuration upgrade'


def upgrade_configured_database(settings: Settings) -> bool:
    """Explicit operator upgrade of existing storage; never run at startup.

    Holds the worker lease (refused while the watcher runs), opens WAL or DELETE
    storage without changing its journal mode, refuses foreign, unversioned,
    newer, drifted or damaged databases, then applies the reviewed migrations in
    one transaction. Returns False when the schema is already current.
    """
    from supply_chain_analytics.database import sqlite_storage as storage
    from supply_chain_analytics.database.sqlite_schema import APPLICATION_ID, REVISION
    from supply_chain_analytics.sqlite_ops.reliability import WorkerLease
    store = configured_store(settings)
    with WorkerLease(store) as lease:
        db = storage._open(store.path, store.root, store.scratch_root, journal_mode=None)
        try:
            storage._require(db.execute('PRAGMA application_id').fetchone()[0] == APPLICATION_ID,
                             'Foreign database identity')
            current = db.execute('PRAGMA user_version').fetchone()[0]
            storage._require(current > 0, 'Unversioned schema; explicit upgrade refused')
            storage._require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)],
                             'Database integrity check failed')
            lease.assert_owned()
            if current == REVISION:
                db.execute('BEGIN')
                storage._validate(db)
                db.execute('COMMIT')
                return False
            storage._upgrade(db, REVISION)  # Validates the old revision; one transaction.
            return True
        finally:
            db.close()


def startup_error_message(error: Exception) -> str:
    """Safe operator guidance without paths, SQL, credentials or driver detail."""
    import sqlite3
    message = str(error).lower()
    if isinstance(error, FileExistsError):
        return 'SQLite database already exists. Initialization refused; keep the existing database or choose a new empty location.'
    if 'missing' in message or 'initialize explicitly' in message:
        return ('SQLite database or storage root is missing. Check SCA_SQLITE_PATH. '
                'The watcher and dashboard create a new empty database automatically on first start when none exists; '
                'to create it explicitly, run: python -m supply_chain_analytics.sqlite_ops.configuration initialize. '
                'If data previously existed, restore a verified backup into new storage.')
    if 'schema version differs' in message:
        # The same refusal covers older and newer revisions; only `upgrade` tells
        # them apart, and it refuses a newer database without changing it.
        return ('SQLite database schema revision is incompatible with this application. '
                'If it was created by an older release: stop the watcher and dashboard, back up, then run: '
                f'{UPGRADE_COMMAND}. If it is newer, use the matching application release. '
                'Do not initialize over it.')
    if any(word in message for word in ('schema', 'migration', 'foreign database', 'integrity')):
        return ('SQLite database is incompatible or failed integrity validation. '
                'Use a compatible database or restore a verified backup into new storage; do not initialize over it.')
    if isinstance(error, sqlite3.DatabaseError):
        return ('SQLite database could not be read; it may be damaged, locked or inaccessible. '
                'Stop other workers, check storage, and restore a verified backup into new storage if damaged.')
    return ('SQLite startup failed. Check storage paths, private directory permissions, WAL policy '
            'and whether another worker owns this database. Existing data was not replaced.')


def main() -> int:
    """Use the same configuration as watcher and dashboard; never read a URL."""
    import argparse
    import sys
    from supply_chain_analytics.database.sqlite_schema import REVISION
    parser = argparse.ArgumentParser(description='Explicit SQLite first-time setup, upgrade and validation')
    parser.add_argument('action', choices=('initialize', 'upgrade', 'check'))
    args = parser.parse_args()
    try:
        settings = Settings()
        if args.action == 'initialize':
            initialize_configured_database(settings)
        elif args.action == 'upgrade':
            if not upgrade_configured_database(settings):
                print(f'SQLite schema already at revision {REVISION}; nothing to upgrade')
                return 0
            print(f'SQLite upgrade to revision {REVISION} successful')
            return 0
        else:
            with configured_store(settings).transaction():
                pass
    except Exception as error:
        print(startup_error_message(error), file=sys.stderr)
        return 2
    print(f'SQLite {args.action} successful')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
