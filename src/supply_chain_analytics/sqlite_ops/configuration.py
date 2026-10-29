"""Shared SQLite-first application storage configuration; opening never initializes."""
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore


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


def startup_error_message(error: Exception) -> str:
    """Safe operator guidance without paths, SQL, credentials or driver detail."""
    import sqlite3
    message = str(error).lower()
    if isinstance(error, FileExistsError):
        return 'SQLite database already exists. Initialization refused; keep the existing database or choose a new empty location.'
    if 'missing' in message or 'initialize explicitly' in message:
        return ('SQLite database or storage root is missing. Check SCA_SQLITE_PATH. '
                'For first-time setup only, run: python -m supply_chain_analytics.sqlite_ops.configuration initialize. '
                'If data previously existed, restore a verified backup into new storage.')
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
    parser = argparse.ArgumentParser(description='Explicit SQLite first-time setup and validation')
    parser.add_argument('action', choices=('initialize', 'check'))
    args = parser.parse_args()
    try:
        settings = Settings()
        if args.action == 'initialize':
            initialize_configured_database(settings)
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
