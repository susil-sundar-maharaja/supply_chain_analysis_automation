"""SQLite-first startup and operator acceptance, with no PostgreSQL or provider IO."""
from dataclasses import replace
import hashlib
import sqlite3

import pytest
from streamlit.testing.v1 import AppTest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.dashboard import sqlite_backend
from supply_chain_analytics.dashboard.app import PAGES_DIR
from supply_chain_analytics.dashboard.components import present_query_error
from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError, default_database_path
from supply_chain_analytics.ingestion import folder_watcher
from supply_chain_analytics.sqlite_ops import configuration
from tests.sqlite_storage.test_application import application, select_application
from tests.sqlite_storage import test_application as acceptance
from tests.sqlite_storage.test_kpi import tmp_path, context, offline


@pytest.fixture
def fresh_settings(context):
    store, settings = context
    parent = store.root.parent/'first-time'
    root = parent/'database'
    return settings.model_copy(update=dict(sqlite_path=root/'application.sqlite',sqlite_root=root,
        sqlite_scratch_root=parent/'scratch',etl_scratch_folder=parent/'scratch',
        sqlite_journal_mode='WAL'))


def test_default_backend_ignores_legacy_urls_and_dashboard_selector(monkeypatch, tmp_path):
    for key in ('SCA_BACKEND','SCA_SQLITE_PATH','SCA_SQLITE_ROOT','SCA_SQLITE_SCRATCH_ROOT'):
        monkeypatch.delenv(key,raising=False)
    monkeypatch.setenv('DATABASE_URL','postgresql://unused:unused@invalid.invalid/unused')
    monkeypatch.setenv('SCA_DASHBOARD_BACKEND','postgresql')
    settings = Settings(_env_file=None)
    assert settings.application_backend == 'sqlite'
    assert settings.sqlite_path == default_database_path()
    assert configuration.configured_store(settings).path == settings.sqlite_path
    assert sqlite_backend.sqlite_selected()
    # A stale dotenv URL must also leave the application in SQLite mode.
    env = tmp_path/'old.env'
    env.write_text('DATABASE_URL=postgresql://unused:unused@invalid.invalid/unused\n')
    monkeypatch.delenv('DATABASE_URL')
    assert Settings(_env_file=env).application_backend == 'sqlite'
    assert Settings(_env_file=None,SCA_BACKEND='postgresql').application_backend == 'postgresql'


def test_explicit_initialization_wal_check_and_refuse_overwrite(fresh_settings,monkeypatch,capsys):
    settings = fresh_settings
    assert not settings.sqlite_path.exists()
    monkeypatch.setattr(configuration,'Settings',lambda:settings)
    monkeypatch.setattr('sys.argv',['sqlite-setup','initialize'])
    assert configuration.main() == 0
    store = configuration.configured_store(settings)
    with store.transaction() as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    original = hashlib.sha256(store.path.read_bytes()).hexdigest()
    assert configuration.main() == 2
    assert 'already exists' in capsys.readouterr().err
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == original
    monkeypatch.setattr('sys.argv',['sqlite-setup','check'])
    assert configuration.main() == 0
    # Dashboard starts on a newly explicitly initialized WAL database even
    # before any watcher is running.
    select_application(monkeypatch,store,settings)
    monkeypatch.delenv('SCA_BACKEND',raising=False)
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    assert not app.exception and not app.error


@pytest.mark.parametrize('fault,expected',[('missing','missing'),('damaged','damaged'),('newer','incompatible'),('foreign','incompatible')])
def test_safe_startup_errors_never_initialize_or_replace(fresh_settings,monkeypatch,capsys,fault,expected):
    settings = fresh_settings
    if fault != 'missing':
        configuration.initialize_configured_database(settings)
        if fault == 'damaged':
            settings.sqlite_path.write_bytes(b'not a SQLite database')
        else:
            db = sqlite3.connect(settings.sqlite_path)
            db.execute('PRAGMA user_version=999' if fault == 'newer' else 'PRAGMA application_id=123')
            db.close()
        original = settings.sqlite_path.read_bytes()
    monkeypatch.setattr(folder_watcher,'get_settings',lambda:settings)
    monkeypatch.setattr(folder_watcher,'configure_logging',lambda _:None)
    assert folder_watcher.main() == 2
    error = capsys.readouterr().err
    assert expected in error and 'PostgreSQL' not in error
    assert str(settings.sqlite_path) not in error
    if fault == 'missing':
        assert not settings.sqlite_path.exists()
    else:
        assert settings.sqlite_path.read_bytes() == original
    select_application(monkeypatch,configuration.configured_store(settings),settings)
    monkeypatch.delenv('SCA_BACKEND',raising=False)
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    assert not app.exception and app.error
    assert expected in ' '.join(item.value for item in app.error)


def test_complete_default_application_with_stale_postgresql_settings(application,monkeypatch):
    # Reuse the full reviewed acceptance, this time without a backend opt-in.
    monkeypatch.delenv('SCA_BACKEND',raising=False)
    monkeypatch.setenv('DATABASE_URL','postgresql://unused:unused@invalid.invalid/unused')
    monkeypatch.setenv('SCA_DASHBOARD_BACKEND','postgresql')
    original = acceptance.select_application
    def select_default(*args):
        original(*args)
        monkeypatch.delenv('SCA_BACKEND',raising=False)
    monkeypatch.setattr(acceptance,'select_application',select_default)
    acceptance.test_csv_automatic_folder_to_all_pages_tables_kpis_ai_and_restart(application,monkeypatch)
    assert sqlite_backend.sqlite_selected()
    assert 'SCA_BACKEND' not in __import__('os').environ


def test_error_guidance_redacts_driver_details():
    secret = 'private credential sentinel'
    assert secret not in present_query_error(sqlite3.DatabaseError(secret))
    assert 'incompatible' in present_query_error(SQLiteStorageError('Schema drift detected'))
