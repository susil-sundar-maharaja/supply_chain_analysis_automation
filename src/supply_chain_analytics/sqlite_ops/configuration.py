"""Shared opt-in application storage configuration; opening never initializes."""
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore


def configured_store(settings: Settings) -> SQLiteOperationalStore:
    """Require explicit durable and scratch paths for the SQLite application."""
    if settings.application_backend != 'sqlite':
        raise ValueError('SQLite backend must be explicitly selected')
    if any(path is None for path in (settings.sqlite_path, settings.sqlite_root, settings.sqlite_scratch_root)):
        raise ValueError('Explicit SQLite database, root and scratch paths are required')
    if settings.sqlite_scratch_root != settings.etl_scratch_folder:
        raise ValueError('SQLite and ETL scratch roots must match')
    return SQLiteOperationalStore(settings.sqlite_path, settings.sqlite_root,
        settings.sqlite_scratch_root, settings.sqlite_journal_mode)
