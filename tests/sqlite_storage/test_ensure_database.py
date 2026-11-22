"""DEMO-M1: watcher/dashboard create a NEW empty SQLite database only when none exists.

Disposable private storage under pytest tmp_path only; never the project storage.
"""
import hashlib
import os
import threading

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import sqlite_schema as schema
from supply_chain_analytics.sqlite_ops import configuration
from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError, _kernel_lock


@pytest.fixture
def settings(tmp_path):
    tmp_path.chmod(0o700)
    root, scratch = tmp_path / 'state' / 'database', tmp_path / 'scratch'
    return Settings(_env_file=None, DATABASE_URL=None, sqlite_path=root / 'application.sqlite',
                    sqlite_root=root, sqlite_scratch_root=scratch, etl_scratch_folder=scratch,
                    sqlite_journal_mode='WAL', input_folder=tmp_path / 'inbox',
                    archive_folder=tmp_path / 'archive', rejected_folder=tmp_path / 'rejected',
                    log_folder=tmp_path / 'logs')


def revision_and_journal(settings):
    with configuration.configured_store(settings).transaction() as db:
        return (db.execute('SELECT max(revision) FROM schema_migrations').fetchone()[0],
                db.execute('PRAGMA journal_mode').fetchone()[0])


def test_missing_database_is_created_current_and_wal(settings):
    assert not settings.sqlite_path.exists()
    assert configuration.ensure_configured_database(settings) is True
    assert revision_and_journal(settings) == (schema.REVISION, 'wal')


def test_existing_database_is_left_byte_for_byte_untouched(settings):
    assert configuration.ensure_configured_database(settings) is True
    path = settings.sqlite_path
    before = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    assert configuration.ensure_configured_database(settings) is False
    assert (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns) == before


def test_missing_database_with_stray_files_is_refused_and_nothing_changes(settings):
    settings.sqlite_root.parent.mkdir(mode=0o700)
    settings.sqlite_root.mkdir(mode=0o700)
    stray = settings.sqlite_root / 'application.sqlite-wal'
    stray.write_bytes(b'leftover')
    with pytest.raises(WorkerOwnershipError, match='empty database directory'):
        configuration.ensure_configured_database(settings)
    assert sorted(p.name for p in settings.sqlite_root.iterdir()) == ['application.sqlite-wal']
    assert stray.read_bytes() == b'leftover'
    assert not settings.sqlite_path.exists()


def test_concurrent_callers_create_exactly_once_and_both_succeed(settings):
    barrier, results, errors = threading.Barrier(2), [], []

    def call():
        try:
            barrier.wait()
            results.append(configuration.ensure_configured_database(settings))
        except BaseException as error:  # pragma: no cover - failure path
            errors.append(error)

    threads = [threading.Thread(target=call) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and sorted(results) == [False, True]
    assert revision_and_journal(settings) == (schema.REVISION, 'wal')


def test_creation_lock_timeout_raises_ownership_error_without_creating(settings):
    configuration.ensure_configured_database(settings)
    settings.sqlite_path.unlink()
    for extra in settings.sqlite_root.iterdir():
        extra.unlink()
    lock = (settings.sqlite_root.parent / 'worker-ownership' /
            (hashlib.sha256(str(settings.sqlite_path).encode()).hexdigest() + '.create.lock'))
    fd = os.open(lock, os.O_RDWR)
    try:
        _kernel_lock(fd)
        now, sleeps = [0.0], []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        with pytest.raises(WorkerOwnershipError, match='creating the SQLite database'):
            configuration.ensure_configured_database(settings, wait_seconds=1.0, sleep=sleep,
                                                     clock=lambda: now[0])
        assert sleeps and all(s == 0.2 for s in sleeps)
        assert not settings.sqlite_path.exists()
    finally:
        _kernel_lock(fd, release=True)
        os.close(fd)


def test_missing_database_guidance_mentions_automatic_creation():
    message = configuration.startup_error_message(ValueError('database is missing'))
    assert 'automatically' in message and 'first start' in message


def test_creation_logs_the_full_resolved_path_at_info(settings, caplog, monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    caplog.set_level('INFO', logger=configuration.__name__)
    assert configuration.ensure_configured_database(settings) is True
    infos = [r.getMessage() for r in caplog.records if r.levelname == 'INFO']
    assert any(str(settings.sqlite_path.resolve()) in message for message in infos)
    assert not [r for r in caplog.records if r.levelname == 'WARNING']


def test_creation_warns_when_the_old_home_default_database_exists(settings, caplog, monkeypatch, tmp_path):
    home = tmp_path / 'home'
    legacy = home / 'SupplyChainAnalytics' / 'database' / 'application.sqlite'
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b'old data')
    monkeypatch.setenv('HOME', str(home))
    caplog.set_level('INFO', logger=configuration.__name__)
    assert configuration.ensure_configured_database(settings) is True
    warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
    assert len(warnings) == 1 and str(legacy) in warnings[0]
    assert legacy.read_bytes() == b'old data'


def test_existing_database_logs_no_creation(settings, caplog, monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    configuration.ensure_configured_database(settings)
    caplog.clear()
    caplog.set_level('INFO', logger=configuration.__name__)
    assert configuration.ensure_configured_database(settings) is False
    assert not caplog.records
