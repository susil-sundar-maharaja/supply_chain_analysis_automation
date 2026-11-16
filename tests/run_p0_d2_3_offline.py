"""Offline isolated-copy verification; executed by the unchanged project venv."""
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys

DEV = Path(__file__).resolve().parents[1]
BASE = Path(os.environ['P0_D2_3_PRIVATE_ROOT']).resolve()
assert BASE.parent == Path('/home/susil') and BASE.name.startswith('p0-d2-3-private-')
assert BASE.stat().st_mode & 0o777 == 0o700
assert Path.cwd() == DEV
os.environ['P0_D2_3_PRIVATE_ROOT'] = str(BASE)
os.environ['P0_D2_5_PRIVATE_ROOT'] = str(BASE)
sys.path[:0] = [str(DEV / 'src'), str(DEV)]
os.environ['PYTHONPATH'] = os.pathsep.join((str(DEV / 'src'), str(DEV)))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
os.environ['STREAMLIT_BROWSER_GATHER_USAGE_STATS'] = 'false'
for key in list(os.environ):
    if key.startswith(('SCA_', 'PG', 'GROQ', 'OPENAI')) or key in ('DATABASE_URL', 'AUTOMATIC_AI_GENERATION'):
        del os.environ[key]
os.environ['SCA_LINUX_SCRATCH_TEST_PARENT'] = str(BASE)
os.environ['SCA_HISTORICAL_SOURCE_ROOT'] = '/home/susil/sca-p0-b-recovery-20261031/verified-tree'
os.environ['SCA_HISTORICAL_PYTHON'] = os.environ['SCA_HISTORICAL_SOURCE_ROOT'] + '/.venv/bin/python'

def forbidden(*args, **kwargs):
    raise AssertionError('External network/PostgreSQL/provider dispatch forbidden')

socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
connect = sqlite3.connect
def disposable_connect(database, *args, **kwargs):
    name = str(database)
    if name != ':memory:':
        from urllib.parse import unquote, urlsplit
        path = Path(unquote(urlsplit(name).path) if name.startswith('file:') else name).absolute()
        assert path.is_relative_to(BASE), ('Non-disposable database', str(path))
    return connect(database, *args, **kwargs)
sqlite3.connect = disposable_connect

class IsolatedImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'supply_chain_analytics' or fullname.startswith('supply_chain_analytics.') or fullname == 'tests' or fullname.startswith('tests.'):
            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            assert spec is not None, fullname
            if spec.origin:
                assert Path(spec.origin).resolve().is_relative_to(DEV), fullname
            else:
                assert spec.submodule_search_locations and all(Path(p).resolve().is_relative_to(DEV) for p in spec.submodule_search_locations), fullname
            return spec
sys.meta_path.insert(0, IsolatedImports())

import psycopg
from sqlalchemy.engine import Engine
psycopg.connect = psycopg.Connection.connect = forbidden
Engine.connect = Engine.begin = forbidden
from groq.resources.chat.completions import Completions, AsyncCompletions
Completions.create = AsyncCompletions.create = forbidden
# The source tree may sit under .codex; all guarded storage must be private.
from supply_chain_analytics.etl.spool import _acl, _verify_ntfs
_verify_ntfs(BASE)
_acl(BASE)
import pytest

class Provenance:
    def pytest_collection_modifyitems(self, session, config, items):
        import csv
        from tests.sqlite_fixture_rows import fixture_rows
        from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
        seed = BASE / 'handcrafted-etl-seed.csv'
        with seed.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS)
            writer.writeheader()
            row = dict(fixture_rows()[0])
            row['vehicle_id'] = 'VEH0038'
            writer.writerow(row)
        for module in tuple(sys.modules.values()):
            if getattr(module, '__file__', None) == str(DEV/'tests/etl/conftest.py'):
                module.SAMPLE_PATH = seed

    def pytest_sessionfinish(self, session, exitstatus):
        origins = {name: str(Path(module.__file__).resolve()) for name, module in tuple(sys.modules.items())
                   if (name == 'supply_chain_analytics' or name.startswith('supply_chain_analytics.') or name == 'tests' or name.startswith('tests.'))
                   and getattr(module, '__file__', None)}
        assert all(Path(path).is_relative_to(DEV) for path in origins.values())
        assert session.config.rootpath == DEV
        (BASE / ('imports-' + Path(session.config.option.xmlpath).stem + '.json')).write_text(json.dumps(origins, indent=2, sort_keys=True))

raise SystemExit(pytest.main(['-p', 'no:cacheprovider', *sys.argv[1:]], plugins=[Provenance()]))
