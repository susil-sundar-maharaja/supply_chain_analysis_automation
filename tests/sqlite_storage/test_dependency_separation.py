"""P0-D2-5 fresh-process import and offline SQLite dependency proof.

The executable harness accepts --offline MODE ROOT PYTEST_ARGS or --probe TARGET.
MODE is postgres, sqlalchemy, or compatibility (legacy comparison tests only).
Only private disposable ROOT databases may be opened. No installed package is
removed. The preserved historical interpreter remains an explicitly legacy tool.
"""
import importlib
import importlib.abc
import importlib.machinery
import json
import os

import pytest
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys

DEV = Path(__file__).resolve().parents[2]
LEGACY = (
    'supply_chain_analytics.database.connection',
    'supply_chain_analytics.database.metadata',
    'supply_chain_analytics.database.tables',
    'supply_chain_analytics.database.smoke_test',
    'supply_chain_analytics.ingestion.repository',
    'supply_chain_analytics.etl.repository',
    'supply_chain_analytics.loading.repository',
    'supply_chain_analytics.loading.loader',
    'supply_chain_analytics.kpi.service',
    'supply_chain_analytics.kpi.queries',
    'supply_chain_analytics.ai.repository',
    'supply_chain_analytics.ai.service',
    'supply_chain_analytics.ai.evidence',
    'supply_chain_analytics.orchestration.worker',
    'supply_chain_analytics.dashboard.postgresql_queries',
)
TARGETS = (
    'database.sqlite_schema', 'database.sqlite_storage',
    'ingestion.contracts', 'ingestion.service', 'ingestion.folder_watcher',
    'etl.schemas', 'etl.quality', 'etl.pipeline', 'etl.batch_pipeline',
    'etl.native_identity', 'loading.contracts', 'loading.mapper',
    'sqlite_ops.store', 'sqlite_ops.configuration', 'sqlite_ops.ingestion',
    'sqlite_ops.etl', 'sqlite_ops.processing', 'sqlite_ops.kpi',
    'sqlite_ops.ai', 'sqlite_ops.ai_service', 'sqlite_ops.orchestration',
    'sqlite_ops.reliability', 'sqlite_ops.backup',
    'orchestration.core', 'ai.provider', 'ai.generation_core',
    'dashboard.app', 'dashboard.desktop', 'dashboard.queries',
    'dashboard.ai_adapter', 'dashboard.components', 'dashboard.sqlite_backend',
    'dashboard.pages.executive', 'dashboard.pages.manufacturing',
    'dashboard.pages.inventory', 'dashboard.pages.delivery_freight',
    'dashboard.pages.customer_product', 'dashboard.pages.data_quality',
    'dashboard.pages.run_history', 'dashboard.pages.ai_insights',
)


def install_guards(mode, root):
    root = Path(root).resolve()
    assert root.stat().st_mode & 0o777 == 0o700
    assert root != DEV and not root.is_relative_to(DEV)
    assert root.parent == Path.home() and root.name.startswith('p0-d2-3-private-')
    assert root.stat().st_uid == os.getuid()
    assert not any(n == p or n.startswith(p+'.') for n in sys.modules
        for p in ('psycopg', 'psycopg_binary', 'alembic', *LEGACY,
                  *(('sqlalchemy',) if mode == 'sqlalchemy' else ()))
        if mode != 'compatibility'), 'Blocked dependency was preloaded'
    sys.path[:0] = [str(DEV/'src'), str(DEV)]
    blocked = () if mode == 'compatibility' else ('psycopg', 'psycopg_binary', 'alembic', *LEGACY)
    if mode == 'sqlalchemy':
        blocked += ('sqlalchemy',)

    class Guard(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if any(fullname == p or fullname.startswith(p+'.') for p in blocked):
                raise AssertionError('Blocked dependency import: '+fullname)
            if fullname == 'supply_chain_analytics' or fullname.startswith('supply_chain_analytics.') or fullname == 'tests' or fullname.startswith('tests.'):
                spec = importlib.machinery.PathFinder.find_spec(fullname, path)
                assert spec is not None, fullname
                origins = [spec.origin] if spec.origin else spec.submodule_search_locations
                assert origins and all(Path(p).resolve().is_relative_to(DEV) for p in origins), fullname
                return spec
    sys.meta_path.insert(0, Guard())

    def forbidden(*a, **kw):
        raise AssertionError('External network/provider/PostgreSQL dispatch forbidden')
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
    # Audit hooks also cover alternate sqlite3/socket APIs and pre-bound aliases.
    def audit(event, args):
        if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto'):
            forbidden()
        if event == 'sqlite3.connect':
            from urllib.parse import urlsplit, unquote
            name = str(args[0])
            if name != ':memory:':
                path = Path(unquote(urlsplit(name).path) if name.startswith('file:') else name).absolute().resolve()
                assert path.is_relative_to(root), 'Non-disposable SQLite connection blocked'
        if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(args[0])).absolute()
            for protected in (Path.home()/'SupplyChainAnalytics', Path.home()/'SupplyChainAnalyticsScratch',
                              Path(__file__).resolve().parents[2]/'storage'):
                assert not path.is_relative_to(protected), 'Production storage access blocked'
    sys.addaudithook(audit)
    if mode == 'compatibility':
        import psycopg
        from sqlalchemy.engine import Engine
        psycopg.connect = psycopg.Connection.connect = forbidden
        Engine.connect = Engine.begin = forbidden
    from groq.resources.chat.completions import Completions, AsyncCompletions
    Completions.create = AsyncCompletions.create = forbidden
    return blocked


def test_original_tiny_fixture_and_csv_bytes_are_preserved():
    import ast
    import csv
    import hashlib
    import io
    from datetime import date
    from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
    from tests.sqlite_fixture_rows import fixture_rows, fixture_bytes, require
    from tests.sqlite_storage.test_historical_recovery_v1 import _FIXTURE_ROWS
    namespace = dict(date=date, CANONICAL_COLUMNS=CANONICAL_COLUMNS, require=require)
    exec(compile(ast.parse(_FIXTURE_ROWS), 'frozen-original-fixture', 'exec'), namespace)
    assert fixture_rows() == namespace['fixture_rows']()
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator='\n')
    writer.writeheader(); writer.writerows(namespace['fixture_rows']())
    assert fixture_bytes() == stream.getvalue().encode()
    assert len(fixture_rows()) == 15



def test_offline_driver_guard_covers_absent_and_preloaded_driver(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from tests.sqlite_fixture_rows import prohibit_postgresql
    def forbidden(*a, **kw):
        raise AssertionError('driver dispatch blocked')
    with monkeypatch.context() as patch:
        patch.delitem(sys.modules, 'psycopg', raising=False)
        patch.delitem(sys.modules, 'psycopg_binary', raising=False)
        prohibit_postgresql(patch, forbidden)
        for name in ('psycopg', 'psycopg_binary'):
            with pytest.raises(AssertionError, match='driver dispatch blocked'):
                importlib.import_module(name)
    # Use a fake preloaded module: this regression itself needs no real driver.
    fake = SimpleNamespace(connect=lambda: None,
        Connection=SimpleNamespace(connect=lambda: None))
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, 'psycopg', fake)
        prohibit_postgresql(patch, forbidden)
        with pytest.raises(AssertionError, match='driver dispatch blocked'):
            fake.connect()
        with pytest.raises(AssertionError, match='driver dispatch blocked'):
            fake.Connection.connect()

def test_fresh_process_component_imports_without_postgresql_or_sqlalchemy():
    if 'P0_D2_5_PRIVATE_ROOT' not in os.environ:
        pytest.skip('P0_D2_5_PRIVATE_ROOT is set only by the P0-D2-5 offline runner')
    root = os.environ['P0_D2_5_PRIVATE_ROOT']
    for target in TARGETS:
        result = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()),
            '--probe', target, root], cwd=DEV, capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, target+'\n'+result.stdout+result.stderr
        assert 'verified '+target in result.stdout


def main():
    if sys.argv[1] == '--probe':
        target, root = sys.argv[2:4]
        blocked = install_guards('sqlalchemy', root)
        for package in ('psycopg', 'psycopg_binary', 'alembic', 'sqlalchemy', *LEGACY):
            try:
                importlib.import_module(package)
            except AssertionError as exc:
                assert str(exc).startswith('Blocked dependency import: ')
            else:
                raise AssertionError('Import sentinel did not reject '+package)
        if target.startswith('dashboard.pages.'):
            # Pages execute Streamlit controls at top level; bare import does
            # not implement st.stop(). Exercise their actual runtime context.
            import tempfile
            from supply_chain_analytics.config.settings import Settings
            from supply_chain_analytics.sqlite_ops.configuration import initialize_configured_database
            from supply_chain_analytics.dashboard.app import PAGES_DIR
            from streamlit.testing.v1 import AppTest
            with tempfile.TemporaryDirectory(prefix='d2-5-page-', dir=root) as directory:
                base = Path(directory)
                settings = Settings(_env_file=None, application_backend='sqlite',
                    sqlite_path=base/'db/app.sqlite', sqlite_root=base/'db',
                    sqlite_scratch_root=base/'scratch', etl_scratch_folder=base/'scratch')
                initialize_configured_database(settings)
                for name,value in dict(SCA_BACKEND='sqlite',SCA_SQLITE_PATH=settings.sqlite_path,
                    SCA_SQLITE_ROOT=settings.sqlite_root,SCA_SQLITE_SCRATCH_ROOT=settings.sqlite_scratch_root,
                    ETL_SCRATCH_FOLDER=settings.etl_scratch_folder,SCA_SQLITE_JOURNAL_MODE='WAL').items():
                    os.environ[name]=str(value)
                app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'), default_timeout=30).run()
                assert not app.exception and not app.error
                filename=target.rsplit('.',1)[1]+'.py'
                app.switch_page('pages/'+filename).run()
                assert not app.exception and not app.error
        else:
            importlib.import_module('supply_chain_analytics.'+target)
        assert not any(n == p or n.startswith(p+'.') for n in sys.modules for p in blocked)
        print('verified '+target)
        return 0
    assert sys.argv[1] == '--offline'
    mode, root = sys.argv[2:4]
    assert mode in ('postgres','sqlalchemy','compatibility')
    root = Path(root).resolve()
    assert Path.cwd() == DEV
    os.environ.update(P0_D2_5_PRIVATE_ROOT=str(root),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONDONTWRITEBYTECODE='1',
        STREAMLIT_BROWSER_GATHER_USAGE_STATS='false',
        SCA_LINUX_SCRATCH_TEST_PARENT=str(root))
    for key in list(os.environ):
        if key.startswith(('SCA_','PG','GROQ','OPENAI')) or key in ('DATABASE_URL','AUTOMATIC_AI_GENERATION','SCA_BACKEND','SCA_DASHBOARD_BACKEND'):
            del os.environ[key]
    os.environ['SCA_LINUX_SCRATCH_TEST_PARENT'] = str(root)
    blocked = install_guards(mode, root)
    # Protect non-isolated reliability children as well as the pytest process.
    if mode != 'compatibility':
        guard_dir = root/('d2-5-child-guard-'+mode)
        guard_dir.mkdir(mode=0o700, exist_ok=True)
        (guard_dir/'sitecustomize.py').write_text(
            'import runpy\nns=runpy.run_path('+repr(str(Path(__file__).resolve()))+')\n'
            'ns["install_guards"]('+repr(mode)+','+repr(str(root))+')\n')
        os.environ['PYTHONPATH'] = os.pathsep.join((str(guard_dir), str(DEV/'src'), str(DEV)))
    else:
        os.environ['PYTHONPATH'] = os.pathsep.join((str(DEV/'src'), str(DEV)))
    from supply_chain_analytics.etl import spool
    spool._verify_ntfs(root); spool._acl(root)
    import pytest
    class Provenance:
        def pytest_configure(self, config):
            base = Path(config.option.basetemp).resolve()
            assert base != root and base.is_relative_to(root), 'Unsafe pytest basetemp'

        def pytest_collection_modifyitems(self, session, config, items):
            # Existing ETL units need one original row, never the 100K sample.
            from tests.sqlite_fixture_rows import fixture_rows
            from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
            import csv
            seed = root/'d2-5-tiny-etl-seed.csv'
            with seed.open('w', newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=CANONICAL_COLUMNS)
                writer.writeheader(); writer.writerow(fixture_rows()[0])
            for module in tuple(sys.modules.values()):
                if getattr(module,'__file__',None) == str(DEV/'tests/etl/conftest.py'):
                    module.SAMPLE_PATH = seed
        def pytest_sessionfinish(self, session, exitstatus):
            origins = {n:str(Path(m.__file__).resolve()) for n,m in tuple(sys.modules.items())
                if (n == 'supply_chain_analytics' or n.startswith('supply_chain_analytics.') or n == 'tests' or n.startswith('tests.')) and getattr(m,'__file__',None)}
            assert all(Path(p).is_relative_to(DEV) for p in origins.values())
            assert not any(n == p or n.startswith(p+'.') for n in sys.modules for p in blocked)
            assert session.config.rootpath == DEV
            (root/('d2-5-origins-'+mode+'.json')).write_text(json.dumps(origins,indent=2,sort_keys=True))
    return pytest.main(sys.argv[4:], plugins=[Provenance()])


if __name__ == '__main__':
    raise SystemExit(main())
