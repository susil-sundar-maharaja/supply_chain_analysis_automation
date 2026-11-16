"""Offline fresh-process proof; writes only beneath the existing private test root."""
import ast
import csv
from datetime import date
import importlib
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

DEV = Path(__file__).resolve().parents[1]
BASE = Path(os.environ['P0_D2_3_PRIVATE_ROOT']).resolve()
assert BASE.parent == Path('/home/susil') and BASE.name.startswith('p0-d2-3-private-')
assert BASE.stat().st_mode & 0o777 == 0o700
sys.path[:0] = [str(DEV/'src'), str(DEV)]
BLOCKED = (
    'sqlalchemy', 'psycopg', 'alembic',
    'supply_chain_analytics.database.connection', 'supply_chain_analytics.database.tables',
    'supply_chain_analytics.ingestion.repository', 'supply_chain_analytics.etl.repository',
    'supply_chain_analytics.loading.repository', 'supply_chain_analytics.loading.loader',
    'supply_chain_analytics.kpi.service', 'supply_chain_analytics.kpi.queries',
    'supply_chain_analytics.ai.repository', 'supply_chain_analytics.ai.service',
    'supply_chain_analytics.ai.evidence', 'supply_chain_analytics.orchestration.worker',
    'supply_chain_analytics.dashboard.postgresql_queries',
)
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p+'.') for p in BLOCKED):
            raise AssertionError('Forbidden PostgreSQL import: '+fullname)
        if fullname == 'supply_chain_analytics' or fullname.startswith('supply_chain_analytics.'):
            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            assert spec and Path(spec.origin).resolve().is_relative_to(DEV), fullname
            return spec
sys.meta_path.insert(0, Guard())
def forbidden(*a, **kw):
    raise AssertionError('External network/provider access forbidden')
socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
original_connect = sqlite3.connect
def private_connect(database, *a, **kw):
    from urllib.parse import urlsplit, unquote
    name = str(database)
    if name != ':memory:':
        path = Path(unquote(urlsplit(name).path) if name.startswith('file:') else name).absolute()
        assert path.is_relative_to(BASE), path
    return original_connect(database, *a, **kw)
sqlite3.connect = private_connect
from groq.resources.chat.completions import Completions, AsyncCompletions
Completions.create = AsyncCompletions.create = forbidden
os.environ['DATABASE_URL'] = 'postgresql://unused:unused@invalid.invalid/unused'
os.environ['SCA_DASHBOARD_BACKEND'] = 'postgresql'
os.environ.pop('SCA_BACKEND', None)
if sys.argv[1] != 'exercise':
    importlib.import_module('supply_chain_analytics.'+sys.argv[1])
else:
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.ingestion.folder_watcher import create_watcher
    from supply_chain_analytics.dashboard import queries, ai_adapter, components
    from supply_chain_analytics.dashboard.sqlite_backend import dashboard_snapshot
    from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
    from supply_chain_analytics.etl.models import ETLTechnicalError
    from supply_chain_analytics.etl import spool
    from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
    from supply_chain_analytics.kpi.models import AnalyticsFilters, KPIContractError
    from supply_chain_analytics.sqlite_ops.configuration import initialize_configured_database
    from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError
    from streamlit.testing.v1 import AppTest
    from supply_chain_analytics.dashboard.app import NAVIGATION, PAGES_DIR
    from supply_chain_analytics.ai.provider import GroqProvider
    from pydantic import SecretStr
    # Reuse the existing handcrafted 15-row fixture without importing its legacy comparison runner.
    tree = ast.parse((DEV/'tests/sqlite_fixture_rows.py').read_text())
    node = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='fixture_rows')
    def require(condition, message):
        assert condition, message
    namespace = {'date': date, 'CANONICAL_COLUMNS': CANONICAL_COLUMNS, 'require': require}
    exec(compile(ast.Module(body=[node],type_ignores=[]),'handcrafted-fixture','exec'), namespace)
    spool._verify_ntfs(BASE)
    spool._acl(BASE)
    with tempfile.TemporaryDirectory(prefix='d2-4-entrypoints-', dir=BASE) as directory:
        root = Path(directory)
        settings = Settings(_env_file=None, sqlite_path=root/'db/app.sqlite', sqlite_root=root/'db',
            sqlite_scratch_root=root/'scratch', etl_scratch_folder=root/'scratch',
            sqlite_journal_mode='WAL', input_folder=root/'inbox', archive_folder=root/'archive',
            rejected_folder=root/'rejected', log_folder=root/'logs',
            file_stability_interval_seconds=.001, file_stability_required_checks=2,
            file_stability_timeout_seconds=2, folder_watcher_use_polling=True,
            folder_watcher_poll_interval_seconds=.02)
        assert settings.application_backend == 'sqlite'
        assert 'could not be loaded' in components.present_query_error(RuntimeError('secret'))
        assert 'supported' in components.present_query_error(KPIContractError('secret'))
        assert 'damaged' in components.present_query_error(sqlite3.DatabaseError('secret'))
        for name in dir(queries):
            value = getattr(queries,name)
            if name.startswith('get_') and hasattr(value,'clear'): value.clear()
        missing, engine = create_watcher(settings)
        assert engine is None
        try:
            missing.start()
        except (SQLiteStorageError,WorkerOwnershipError,ETLTechnicalError): pass
        else: raise AssertionError('Missing storage accepted')
        assert not settings.sqlite_path.exists()
        initialize_configured_database(settings)
        watcher, _ = create_watcher(settings)
        watcher.service.ensure_directories()
        path = settings.input_folder/'small.csv'
        with path.open('x',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=CANONICAL_COLUMNS)
            writer.writeheader(); writer.writerows(namespace['fixture_rows']())
        watcher.start()
        try:
            active = watcher.pipeline_worker.owner.store
            second, _ = create_watcher(settings)
            try: second.start()
            except WorkerOwnershipError: pass
            else: raise AssertionError('Competing owner accepted')
            deadline=monotonic()+30
            run=None
            while monotonic()<deadline:
                with active.transaction() as db:
                    row=db.execute("SELECT ingestion_run_id FROM ingestion_runs WHERE status='COMPLETED'").fetchone()
                if row: run=row[0]; break
                Event().wait(.02)
            assert run
            with dashboard_snapshot(active):
                bundle=queries.get_executive_kpis(AnalyticsFilters())
                assert len(bundle.results)==20
                assert queries.get_run_freshness()['last_successful']
                assert len(queries.get_run_history())==1
            for name, value in dict(SCA_SQLITE_PATH=settings.sqlite_path,SCA_SQLITE_ROOT=settings.sqlite_root,
                SCA_SQLITE_SCRATCH_ROOT=settings.sqlite_scratch_root,ETL_SCRATCH_FOLDER=settings.etl_scratch_folder,
                SCA_SQLITE_JOURNAL_MODE='WAL').items(): os.environ[name]=str(value)
            app=AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
            assert not app.exception and not app.error
            for title,filename,_ in NAVIGATION[1:]:
                app.switch_page('pages/'+filename).run()
                assert not app.exception and not app.error, title
            # Real adapter/service/evidence/history; only the provider SDK is mocked.
            payload={'executive_summary':{'observation_code':'EXEC_KPI_AVAILABLE','uncertainty_code':'NONE',
                'evidence_ids':['kpi:otif_pct']}, **{key:[] for key in
                ('positive_signals','risks','possible_drivers','recommended_checks','data_quality_caveats')}}
            calls=[]
            def reply(**kwargs):
                calls.append(kwargs)
                return SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(
                    content=json.dumps(payload),refusal=None,tool_calls=None))],usage=None)
            provider=GroqProvider(SecretStr('synthetic-test-key'),client=SimpleNamespace(chat=SimpleNamespace(
                completions=SimpleNamespace(create=reply))),sleep=lambda _:None)
            from uuid import UUID
            with patch('supply_chain_analytics.ai.generation_core.GroqProvider',return_value=provider):
                result=ai_adapter.generate(UUID(run),AnalyticsFilters())
            assert result.outcome.value=='SUCCEEDED', result
            assert len(calls)==1
            assert ai_adapter.read_generation(result.record.generation_id)==result.record
            assert ai_adapter.read_history(UUID(run))==(result.record,)
            assert ai_adapter.resolve_evidence(result.record,['kpi:otif_pct'])
        finally: watcher.stop()
        assert not watcher._worker.is_alive() and not watcher.pipeline_worker.is_alive
        settings.sqlite_path.write_bytes(b'damaged disposable database')
        damaged,_=create_watcher(settings)
        try: damaged.start()
        except (SQLiteStorageError,WorkerOwnershipError,ETLTechnicalError,sqlite3.DatabaseError): pass
        else: raise AssertionError('Damaged storage accepted')
        assert settings.sqlite_path.read_bytes()==b'damaged disposable database'
assert not any(name==p or name.startswith(p+'.') for name in sys.modules for p in BLOCKED)
print('verified',sys.argv[1])
