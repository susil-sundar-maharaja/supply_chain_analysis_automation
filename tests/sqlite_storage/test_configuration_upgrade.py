"""QUOTE-M2 S2: explicit, WAL-aware `configuration upgrade` (revision 1 -> 2).

Disposable private SQLite only; no network, PostgreSQL or real application database.
"""
from contextlib import closing
import socket
import sqlite3
import sys
from uuid import uuid4

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import sqlite_schema as schema
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.sqlite_ops import configuration
from supply_chain_analytics.sqlite_ops.reliability import WorkerLease

UPGRADE_COMMAND = 'python -m supply_chain_analytics.sqlite_ops.configuration upgrade'


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Upgrade tests forbid network access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    state = tmp_path / 'state'
    root, scratch = state / 'database', tmp_path / 'scratch'
    value = Settings(_env_file=None, DATABASE_URL=None, sqlite_path=root / 'application.sqlite',
                     sqlite_root=root, sqlite_scratch_root=scratch, etl_scratch_folder=scratch,
                     sqlite_journal_mode='WAL', input_folder=tmp_path / 'inbox',
                     archive_folder=tmp_path / 'archive', rejected_folder=tmp_path / 'rejected',
                     log_folder=tmp_path / 'logs')
    monkeypatch.setattr(configuration, 'Settings', lambda: value)
    return value


def revision1_application(settings, monkeypatch):
    """Initialize WAL storage exactly as the pre-QUOTE-M2 release did, with one row."""
    monkeypatch.setattr(storage, 'REVISION', 1)
    configuration.initialize_configured_database(settings)
    store = configuration.configured_store(settings)
    with store.transaction(write=True) as db:
        run = str(uuid4())
        db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) "
                   "VALUES (?, 'folder','small.csv','RECEIVED')", (run,))
        db.execute("INSERT INTO customers VALUES ('C1','Customer','OEM',?,?)", (run, run))
    monkeypatch.setattr(storage, 'REVISION', schema.REVISION)
    return store, run


def run_main(monkeypatch, action):
    monkeypatch.setattr(sys, 'argv', ['sqlite-setup', action])
    return configuration.main()


def raw_state(path):
    with closing(sqlite3.connect(path)) as db:
        return (db.execute('PRAGMA application_id').fetchone()[0],
                db.execute('PRAGMA user_version').fetchone()[0],
                db.execute('PRAGMA journal_mode').fetchone()[0],
                sorted(db.execute('SELECT type,name,sql FROM sqlite_schema').fetchall(), key=str))


def test_upgrade_converts_wal_revision1_application_preserving_rows(settings, monkeypatch, capsys):
    store, run = revision1_application(settings, monkeypatch)
    assert raw_state(store.path)[1:3] == (1, 'wal')
    assert run_main(monkeypatch, 'upgrade') == 0
    assert 'revision 2' in capsys.readouterr().out
    with store.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert tuple(db.execute('SELECT customer_id,first_seen_run_id FROM customers').fetchone()) == ('C1', run)
        assert db.execute('SELECT count(*) FROM quote_intake_runs').fetchone()[0] == 0
    assert run_main(monkeypatch, 'check') == 0


def test_upgrade_is_idempotent_at_current_revision(settings, monkeypatch, capsys):
    store, _ = revision1_application(settings, monkeypatch)
    assert run_main(monkeypatch, 'upgrade') == 0
    before = raw_state(store.path)
    capsys.readouterr()
    assert run_main(monkeypatch, 'upgrade') == 0
    assert 'already at revision 2' in capsys.readouterr().out
    assert raw_state(store.path) == before


def test_upgrade_refused_while_another_worker_owns_the_database(settings, monkeypatch, capsys):
    store, _ = revision1_application(settings, monkeypatch)
    before = raw_state(store.path)
    with WorkerLease(store):
        assert run_main(monkeypatch, 'upgrade') == 2
    assert 'another worker' in capsys.readouterr().err
    assert raw_state(store.path) == before


@pytest.mark.parametrize('fault', ['foreign', 'newer', 'drifted', 'revision0'])
def test_upgrade_refuses_unsafe_databases_without_changing_them(settings, monkeypatch, capsys, fault):
    store, _ = revision1_application(settings, monkeypatch)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute({'foreign': 'PRAGMA application_id=123', 'newer': 'PRAGMA user_version=99',
                    'drifted': 'DROP VIEW vw_inventory_health',
                    'revision0': 'PRAGMA user_version=0'}[fault])
    before = raw_state(store.path)
    assert run_main(monkeypatch, 'upgrade') == 2
    error = capsys.readouterr().err
    assert 'incompatible' in error and str(store.path) not in error
    assert raw_state(store.path) == before


def test_upgrade_never_creates_missing_storage(settings, monkeypatch, capsys):
    assert run_main(monkeypatch, 'upgrade') == 2
    assert 'missing' in capsys.readouterr().err
    assert not settings.sqlite_path.exists()


def test_older_revision_startup_guidance_names_the_explicit_upgrade(settings, monkeypatch, capsys):
    store, _ = revision1_application(settings, monkeypatch)
    assert run_main(monkeypatch, 'check') == 2  # Startup and check never upgrade.
    error = capsys.readouterr().err
    assert UPGRADE_COMMAND in error and 'back up' in error.lower() and 'stop' in error.lower()
    assert raw_state(store.path)[1] == 1
    older = configuration.startup_error_message(
        storage.SQLiteStorageError('Schema version differs; explicit reviewed upgrade required'))
    assert UPGRADE_COMMAND in older and 'do not initialize' in older.lower()
    for other in ('Schema drift detected', 'Foreign database identity', 'Migration history differs'):
        message = configuration.startup_error_message(storage.SQLiteStorageError(other))
        assert 'incompatible' in message and 'upgrade' not in message
