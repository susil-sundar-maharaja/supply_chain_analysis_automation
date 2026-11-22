"""Explicit SQLite dashboard reads with one secure snapshot per Streamlit render.

SQLite results intentionally bypass the PostgreSQL TTL caches. No data survives a
render: the next rerun validates storage again and sees all newly committed data,
including operational-only changes. There is no mtime or run-status cache key that
can miss a write. Context variables isolate concurrent Streamlit sessions.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import os
from pathlib import Path
from threading import Lock
from uuid import UUID

from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore


_active = ContextVar('sqlite_dashboard_snapshot', default=None)
READY = ('ANALYTICS_READY', 'AI_PENDING', 'COMPLETED')


def sqlite_selected() -> bool:
    if _active.get() is not None:
        return True
    from supply_chain_analytics.config.settings import Settings
    return Settings().application_backend == 'sqlite'


def _uses_shared_settings() -> bool:
    return 'SCA_BACKEND' in os.environ or os.environ.get('SCA_DASHBOARD_BACKEND') != 'sqlite'


_ensure_lock = Lock()
_database_ensured = False


def ensure_dashboard_database() -> None:
    """Create a NEW empty database once per process, only when none exists.

    Only the shared-settings path does this; the explicit SCA_DASHBOARD_SQLITE_*
    mode stays open-only. The flag is set after success so failures are retried.
    """
    global _database_ensured
    if _database_ensured or not _uses_shared_settings():
        return
    with _ensure_lock:
        if _database_ensured:
            return
        from supply_chain_analytics.config.settings import Settings
        from supply_chain_analytics.sqlite_ops import configuration
        configuration.ensure_configured_database(Settings())
        _database_ensured = True


def configured_store() -> SQLiteOperationalStore:
    """Require explicit paths; never create, migrate, or guess a database."""
    if _uses_shared_settings():
        from supply_chain_analytics.config.settings import Settings
        from supply_chain_analytics.sqlite_ops.configuration import configured_store as application_store
        return application_store(Settings())
    names = ('SCA_DASHBOARD_SQLITE_PATH', 'SCA_DASHBOARD_SQLITE_ROOT',
             'SCA_DASHBOARD_SQLITE_SCRATCH_ROOT')
    if any(not os.environ.get(name) for name in names):
        raise ValueError('Explicit SQLite dashboard storage paths are required')
    paths = [Path(os.environ[name]) for name in names]
    if any(not path.is_absolute() for path in paths):
        raise ValueError('SQLite dashboard storage paths must be absolute')
    return SQLiteOperationalStore(*paths,
        journal_mode=os.environ.get('SCA_DASHBOARD_SQLITE_JOURNAL_MODE', 'DELETE'))


class _SnapshotStore(SQLiteOperationalStore):
    """Borrow a validated read transaction without opening nested connections."""

    @contextmanager
    def transaction(self, *, write=False):
        snapshot = _active.get()
        if write or snapshot is None or snapshot.store is not self:
            raise RuntimeError('Dashboard snapshot is read-only or no longer active')
        yield snapshot.db


class DashboardSnapshot:
    def __init__(self, store, db):
        self.db = db
        self.store = _SnapshotStore(store.path, store.root, store.scratch_root,
                                    store.journal_mode, store.busy_timeout_ms)
        self.kpis = SQLiteKPIService(self.store)

    def rows(self, sql, params=()):
        cursor = self.db.execute(sql, params)
        try:
            # All operational callers use SQL LIMIT or fixed-cardinality groups.
            return tuple(_decode(dict(row)) for row in cursor)
        finally:
            cursor.close()

    def options(self, name):
        table, key, label = {
            'customers': ('customers', 'customer_id', 'customer_name'),
            'categories': ('products', 'product_category', 'product_category'),
            'plants': ('plants', 'plant_id', 'plant_id'),
            'warehouses': ('warehouses', 'warehouse_id', 'warehouse_id'),
            'carriers': ('carriers', 'carrier_id', 'carrier_name'),
        }[name]
        rows = self.rows(f'SELECT DISTINCT {key} AS id, {label} AS label FROM {table} '
                         f'WHERE {key} IS NOT NULL ORDER BY {key} LIMIT 1000')
        if name == 'categories':
            return tuple(row['id'] for row in rows)
        return tuple((row['id'], row['label'] or row['id']) for row in rows)

    def get_filter_options(self, page_title):
        names = ['customers', 'categories']
        extra = {'Manufacturing': 'plants', 'Inventory': 'warehouses',
                 'Delivery & Freight': 'carriers'}.get(page_title)
        if extra:
            names.append(extra)
        return {name: self.options(name) for name in names}

    def get_run_freshness(self):
        fields = ('ingestion_run_id,status,received_at,completed_at,source_row_count,'
                  'accepted_row_count,quarantined_row_count,duplicate_row_count,warning_count,error_count')
        order = ' ORDER BY received_at DESC,ingestion_run_id DESC LIMIT 1'
        latest = self.rows(f'SELECT {fields} FROM ingestion_runs' + order)
        successful = self.rows('SELECT ingestion_run_id,received_at,completed_at FROM ingestion_runs '
                               'WHERE status IN (?,?,?)' + order, READY)
        latest = latest[0] if latest else None
        successful = successful[0] if successful else None
        stale = bool(latest and successful and latest['status'] not in READY and
            (latest['received_at'], latest['ingestion_run_id']) >
            (successful['received_at'], successful['ingestion_run_id']))
        return {'latest': latest, 'last_successful': successful, 'stale': stale}

    def get_run_history(self, limit=100):
        return self.rows('''SELECT r.ingestion_run_id,
            coalesce(f.original_filename,r.original_filename) AS original_filename,
            r.status,r.received_at,r.started_at,r.completed_at,r.source_row_count,
            r.accepted_row_count,r.quarantined_row_count,r.duplicate_row_count,
            r.warning_count,r.error_count,r.failure_code,r.replay_of_run_id
            FROM ingestion_runs r LEFT JOIN ingestion_files f ON r.file_id=f.file_id
            ORDER BY r.received_at DESC,r.ingestion_run_id DESC LIMIT ?''', (_limit(limit,100),))

    def get_dq_events_by_severity(self, run_id):
        return self.rows('SELECT severity,count(*) AS event_count FROM data_quality_events '
            'WHERE ingestion_run_id=? GROUP BY severity ORDER BY severity LIMIT 100', (str(run_id),))

    def get_dq_events_by_rule(self, run_id, limit=25):
        return self.rows('SELECT rule_code,count(*) AS event_count FROM data_quality_events '
            'WHERE ingestion_run_id=? GROUP BY rule_code ORDER BY event_count DESC,rule_code LIMIT ?',
            (str(run_id), _limit(limit,100)))

    def get_recent_dq_events(self, run_id, limit=100):
        return self.rows('SELECT ingestion_run_id,severity,rule_code,action,record_type,source_row_number,created_at '
            'FROM data_quality_events WHERE ingestion_run_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?',
            (str(run_id), _limit(limit,500)))

    def get_quarantines_by_reason(self, run_id, limit=25):
        return self.rows('SELECT reason_code,record_type,count(*) AS record_count FROM quarantined_records '
            'WHERE ingestion_run_id=? GROUP BY reason_code,record_type '
            'ORDER BY record_count DESC,reason_code,record_type LIMIT ?', (str(run_id), _limit(limit,100)))

    def call(self, name, *args, **kwargs):
        options = {'get_customer_options': 'customers', 'get_product_category_options': 'categories',
                   'get_plant_options': 'plants', 'get_warehouse_options': 'warehouses',
                   'get_carrier_options': 'carriers'}
        if name in options:
            return self.options(options[name])
        target = getattr(self, name, None)
        if target is None:
            target = getattr(self.kpis, name)
        return target(*args, **kwargs)


def _limit(value, maximum):
    return max(1, min(value, maximum))


def _decode(row):
    for key, value in row.items():
        if value is None:
            continue
        if key.endswith('_at'):
            row[key] = datetime.fromisoformat(value.replace('Z', '+00:00'))
        elif key in {'ingestion_run_id', 'replay_of_run_id'}:
            row[key] = UUID(value)
    return row


@contextmanager
def dashboard_snapshot(store=None):
    """Own the render's read transaction; always release it on rerun/stop/error."""
    if _active.get() is not None:
        if store is not None:
            raise RuntimeError('Cannot replace an active dashboard snapshot')
        yield _active.get()
        return
    if store is None and not sqlite_selected():
        raise RuntimeError("PostgreSQL dashboard backend is retired; only SQLite is supported.")
    store = store if store is not None else configured_store()
    with store.transaction() as db:
        # Establish the read snapshot before any page or sidebar query.
        db.execute('SELECT revision FROM schema_migrations').fetchone()
        snapshot = DashboardSnapshot(store, db)
        token = _active.set(snapshot)
        try:
            yield snapshot
        finally:
            _active.reset(token)


def route_query(postgres_query):
    """Route before entering a shared Streamlit cache, preventing backend mixing."""
    @wraps(postgres_query)
    def query(*args, **kwargs):
        if not sqlite_selected():
            raise RuntimeError("PostgreSQL dashboard backend is retired; only SQLite is supported.")
        with dashboard_snapshot() as snapshot:
            return snapshot.call(postgres_query.__name__, *args, **kwargs)
    # Preserve the original cache's clear()/__wrapped__ test and operator APIs.
    query.clear = postgres_query.clear
    query.__wrapped__ = postgres_query.__wrapped__
    return query
