"""S5-F1 small-data acceptance through actual intake, automation and Streamlit."""
import csv
from dataclasses import replace
from threading import Event
from time import monotonic
from uuid import UUID

import pytest
from streamlit.testing.v1 import AppTest
from watchdog.observers.polling import PollingObserver

from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.app import NAVIGATION, PAGES_DIR
from supply_chain_analytics.dashboard import sqlite_backend
from supply_chain_analytics.database.sqlite_schema import OPERATIONAL_TABLES
from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.ingestion import folder_watcher
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.orchestration.core import ManualRecoveryRequired
from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
from supply_chain_analytics.ai.generation_core import GenerationOutcome
from supply_chain_analytics.sqlite_ops.ai_service import SQLiteAIInsightService
from supply_chain_analytics.sqlite_ops.backup import create_backup, restore_backup
from supply_chain_analytics.sqlite_ops.configuration import configured_store
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.orchestration import SQLiteOrchestrationService, SQLitePipelineWorker
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, WorkerOwnershipError
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from tests.sqlite_storage.test_kpi import tmp_path, context, offline
from tests.sqlite_storage.test_processing import state
from tests.sqlite_fixture_rows import fixture_rows
# Original SDK fakes, kept local to avoid importing legacy service test modules.
import json
from types import SimpleNamespace
import httpx
from groq import APIStatusError, RateLimitError
from pydantic import SecretStr
from supply_chain_analytics.ai.provider import GroqProvider
from tests.sqlite_fixture_rows import sdk_response

class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

def fake_provider(*replies, sleep=None):
    completions = FakeCompletions(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = GroqProvider(SecretStr("synthetic-test-key"), client=client,
                            sleep=sleep or (lambda _: None))
    return provider, completions

def response(payload=None, **kwargs):
    return sdk_response(json.dumps(coded_insight() if payload is None else payload), **kwargs)

def coded_finding(**changes):
    value = {
        "observation_code": "EXEC_KPI_AVAILABLE",
        "uncertainty_code": "NONE",
        "evidence_ids": ["kpi:otif_pct"],
    }
    value.update(changes)
    return value

def coded_insight(**changes):
    value = {
        "executive_summary": coded_finding(), "positive_signals": [], "risks": [],
        "possible_drivers": [], "recommended_checks": [],
        "data_quality_caveats": [],
    }
    value.update(changes)
    return value

def status_error(code, retry_after=None):
    request = httpx.Request("POST", "https://synthetic.invalid/chat")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    received = httpx.Response(code, request=request, headers=headers)
    cls = RateLimitError if code == 429 else APIStatusError
    return cls("synthetic error body that must never escape", response=received, body={})


@pytest.fixture
def application(context, monkeypatch):
    store, settings = context
    quotes = store.root.parent/'quotes'  # private quote folders; never the project data/quotes
    quotes.mkdir(mode=0o700)
    settings = settings.model_copy(update=dict(application_backend='sqlite', sqlite_path=store.path,
        quote_input_folder=quotes/'inbox', quote_archive_folder=quotes/'archive',
        quote_rejected_folder=quotes/'rejected',
        sqlite_root=store.root, sqlite_scratch_root=store.scratch_root, sqlite_journal_mode='WAL',
        file_stability_interval_seconds=.001, file_stability_required_checks=2,
        file_stability_timeout_seconds=2, folder_watcher_use_polling=True,
        folder_watcher_poll_interval_seconds=.02))
    def forbidden(*a, **kw):
        pytest.fail('SQLite application attempted to construct PostgreSQL engine')
    # Guard the SQLite selector without importing the legacy engine factory.
    monkeypatch.setattr(queries, '_legacy', forbidden)
    return store, settings


def write_csv(settings, name='small.csv', rows=None):
    settings.input_folder.mkdir(mode=0o700, exist_ok=True)
    path = settings.input_folder/name
    with path.open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(fixture_rows() if rows is None else rows)
    return path


def wait_for(operation, timeout=15):
    deadline = monotonic()+timeout
    pause = Event()
    while monotonic() < deadline:
        value = operation()
        if value:
            return value
        pause.wait(.02)
    pytest.fail('Timed out waiting for folder automation')


def select_application(monkeypatch, store, settings):
    for name, value in dict(SCA_BACKEND='sqlite', SCA_SQLITE_PATH=store.path,
        SCA_SQLITE_ROOT=store.root, SCA_SQLITE_SCRATCH_ROOT=store.scratch_root,
        SCA_SQLITE_JOURNAL_MODE='WAL', ETL_SCRATCH_FOLDER=store.scratch_root).items():
        monkeypatch.setenv(name, str(value))
    get_settings.cache_clear()


def completed(store):
    with store.transaction() as db:
        row = db.execute("SELECT ingestion_run_id FROM ingestion_runs WHERE status='COMPLETED' LIMIT 1").fetchone()
        return UUID(row[0]) if row else None


def test_csv_automatic_folder_to_all_pages_tables_kpis_ai_and_restart(application, monkeypatch):
    store, settings = application
    # Startup scan exercises files that arrived while offline.
    write_csv(settings)
    watcher, engine = folder_watcher.create_watcher(settings)
    assert engine is None
    assert isinstance(watcher.observer, PollingObserver)
    watcher.start()
    active = watcher.pipeline_worker.owner.store
    try:
        run = wait_for(lambda: completed(active))
        with active.transaction() as db:
            counts = {spec.name: db.execute(f'SELECT count(*) FROM {spec.name}').fetchone()[0] for spec in DATABASE_SPECS}
            assert len(counts) == 12 and all(counts.values())
            receipt = db.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?', (str(run),)).fetchone()
            assert (receipt['source_row_count'], receipt['accepted_row_count'],receipt['quarantined_row_count'],receipt['duplicate_row_count']) == (15,12,1,2)
            assert db.execute('SELECT count(*) FROM etl_checkpoints').fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM quarantined_records').fetchone()[0] == 1
            assert db.execute('PRAGMA foreign_key_check').fetchone() is None
        assert len(SQLiteKPIService(active).get_executive_kpis().results) == 20
        select_application(monkeypatch, active, settings)
        provider, sdk = fake_provider(response())
        monkeypatch.setattr('supply_chain_analytics.ai.generation_core.GroqProvider', lambda key: provider)
        app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'), default_timeout=30).run()
        assert not app.exception and not app.error and app.dataframe
        assert app.session_state['dashboard_has_successful_load']
        for title, filename, _ in NAVIGATION[1:]:
            app.switch_page('pages/'+filename).run()
            assert not app.exception and not app.error, title
        generated = SQLiteAIInsightService(active, provider=provider).generate(run)
        assert generated.outcome == GenerationOutcome.SUCCEEDED
        assert len(sdk.calls) == 1
        # Real polling observer processes a second arrival without manual enqueue.
        write_csv(settings, 'duplicate.csv')
        def duplicate():
            with active.transaction() as db:
                return db.execute("SELECT 1 FROM ingestion_runs WHERE status='DUPLICATE'").fetchone()
        wait_for(duplicate)
        with active.transaction() as db:
            assert db.execute('SELECT count(*) FROM ingestion_files').fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == counts['shipments']
        with active.transaction() as db:
            assert len(OPERATIONAL_TABLES) == 6
            assert all(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in OPERATIONAL_TABLES)
        assert len(SQLiteAIInsightRepository(active).history(run)) == 1
    finally:
        watcher.stop()
    reopened = replace(store, journal_mode='WAL')
    assert completed(reopened) == run
    assert len(SQLiteAIInsightRepository(reopened).history(run)) == 1
    restarted, _ = folder_watcher.create_watcher(settings)
    restarted.start()
    try:
        restarted.queue.join()
        restarted.pipeline_worker.queue.join()
        with reopened.transaction() as db:
            assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == counts['shipments']
            assert db.execute('SELECT count(*) FROM etl_checkpoints').fetchone()[0] == 1
        assert SQLiteAIInsightRepository(reopened).history(run)[0].validated_output
    finally:
        restarted.stop()


@pytest.mark.parametrize('interruption', ['registered','validating','m4','loaded'])
def test_restart_recovery_and_idempotent_replay(application, interruption):
    store, settings = application
    path = write_csv(settings)
    watcher, _ = folder_watcher.create_watcher(settings)
    owner = watcher.pipeline_worker.owner
    # Simulate process termination at each durable boundary without active thread.
    with owner:
        watcher.service.ensure_directories()
        result = watcher.service.process(path)
        run = result.run_id
        if interruption != 'registered':
            owner.claim(run)
        if interruption == 'm4':
            from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
            handoff = BatchETLPipeline(settings,owner.processor.repository).prepare(run)
            handoff.workspace.discard_owned()
        if interruption == 'loaded':
            owner.process(run)
    fresh, _ = folder_watcher.create_watcher(settings)
    fresh.start()
    try:
        active = fresh.pipeline_worker.owner.store
        wait_for(lambda: completed(active))
        before = state(active)
        assert fresh.pipeline_worker.owner.process(run).replay
        assert state(active) == before
        assert fresh.pipeline_worker.service.process_run(run) == 'already_completed'
    finally:
        fresh.stop()


@pytest.mark.parametrize('reply,expected', [(response(),'completed_ai_succeeded'),
    (status_error(401),'completed_ai_failed'),(RuntimeError('private'),'manual')])
def test_automatic_ai_policy_history_and_restart(application, reply, expected):
    store, settings = application
    settings = settings.model_copy(update={'automatic_ai_generation':True})
    provider, sdk = fake_provider(reply)
    path = write_csv(settings)
    watcher, _ = folder_watcher.create_watcher(settings)
    with watcher.pipeline_worker.owner as owner:
        watcher.service.ensure_directories()
        run = watcher.service.process(path).run_id
        service = SQLiteOrchestrationService(owner,settings,provider=provider)
        if expected == 'manual':
            with pytest.raises(ManualRecoveryRequired): service.process_run(run)
        else:
            assert service.process_run(run) == expected
        count = len(sdk.calls)
        history = service.ai_repository.history(run)
        assert len(history) == 1
    with SQLiteWorker(store,settings) as owner:
        service = SQLiteOrchestrationService(owner,settings,provider=provider)
        if expected == 'manual':
            with pytest.raises(ManualRecoveryRequired): service.process_run(run)
        else:
            assert service.process_run(run) == 'already_completed'
        assert len(sdk.calls) == count
        assert service.ai_repository.history(run) == history


def test_worker_lock_and_backup_restore_of_completed_application(application):
    store, settings = application
    path = write_csv(settings)
    watcher, _ = folder_watcher.create_watcher(settings)
    with watcher.pipeline_worker.owner as owner:
        watcher.service.ensure_directories()
        run = watcher.service.process(path).run_id
        service = SQLiteOrchestrationService(owner,settings)
        assert service.process_run(run) == 'completed_ai_skipped'
        second, _ = folder_watcher.create_watcher(settings)
        with pytest.raises(WorkerOwnershipError): second.start()
        artifact = create_backup(owner, store.root.parent/'backups')
        original = state(owner.store)
    parent = store.root.parent/'restored'
    parent.mkdir(mode=0o700)
    target = SQLiteOperationalStore(parent/'db'/'recovered.sqlite',parent/'db',parent/'scratch')
    restored_settings = settings.model_copy(update={'etl_scratch_folder':target.scratch_root})
    restored = restore_backup(artifact.directory,target,restored_settings)
    assert state(restored) == original
    with SQLiteWorker(restored,restored_settings) as owner:
        service = SQLiteOrchestrationService(owner,restored_settings)
        assert service.process_run(run) == 'already_completed'
        assert owner.process(run).replay
        assert state(owner.store) == original


def test_missing_storage_and_explicit_configuration_fail_closed(application, monkeypatch):
    store, settings = application
    assert Settings(_env_file=None).application_backend == 'sqlite'
    assert configured_store(Settings(_env_file=None)).path.is_absolute()
    with pytest.raises(ValueError, match='WAL'):
        folder_watcher.create_watcher(settings.model_copy(update={'sqlite_journal_mode':'DELETE'}))
    missing = settings.model_copy(update={'sqlite_path':store.root/'absent.sqlite'})
    watcher, _ = folder_watcher.create_watcher(missing)
    with pytest.raises((SQLiteStorageError, WorkerOwnershipError)):
        watcher.start()
    assert not missing.sqlite_path.exists()
    assert not watcher.pipeline_worker.is_alive
    select_application(monkeypatch, store, settings)
    monkeypatch.setenv('SCA_SQLITE_PATH',str(missing.sqlite_path))
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    assert not app.exception and app.error
    assert not missing.sqlite_path.exists()
    monkeypatch.setenv('SCA_BACKEND','unsupported')
    with pytest.raises(ValueError): sqlite_backend.sqlite_selected()


def test_rejected_batch_and_file_do_not_load_business_data(application):
    store, settings = application
    path = write_csv(settings,rows=[dict(fixture_rows()[0],order_id='')])
    watcher, _ = folder_watcher.create_watcher(settings)
    with watcher.pipeline_worker.owner as owner:
        watcher.service.ensure_directories()
        service = SQLiteOrchestrationService(owner,settings)
        run = watcher.service.process(path).run_id
        assert service.process_run(run) == 'rejected'
        assert service.process_run(run) == 'skipped'
        bad = settings.input_folder/'bad.txt'
        bad.write_text('bad')
        assert watcher.service.process(bad).status == 'REJECTED'
        with owner.store.transaction() as db:
            assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM quarantined_records').fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM ingestion_runs WHERE status='REJECTED'").fetchone()[0] == 2


def test_shared_dotenv_configuration_for_watcher_and_dashboard(application, monkeypatch):
    store, settings = application
    configuration = store.root.parent/'local.env'
    configuration.write_text('\n'.join([
        'SCA_BACKEND=sqlite', f'SCA_SQLITE_PATH={store.path}',
        f'SCA_SQLITE_ROOT={store.root}', f'SCA_SQLITE_SCRATCH_ROOT={store.scratch_root}',
        f'ETL_SCRATCH_FOLDER={store.scratch_root}', 'SCA_SQLITE_JOURNAL_MODE=WAL',
    ])+'\n')
    for name in ('SCA_BACKEND','SCA_SQLITE_PATH','SCA_SQLITE_ROOT',
        'SCA_SQLITE_SCRATCH_ROOT','ETL_SCRATCH_FOLDER','SCA_SQLITE_JOURNAL_MODE',
        'SCA_DASHBOARD_BACKEND'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config,'env_file',configuration)
    assert sqlite_backend.sqlite_selected()
    assert sqlite_backend.configured_store() == configured_store(Settings())
    watcher, engine = folder_watcher.create_watcher(Settings())
    assert engine is None and watcher.pipeline_worker.store.path == store.path
    monkeypatch.setenv('SCA_SQLITE_PATH','relative.sqlite')
    with pytest.raises(ValueError): configured_store(Settings())
