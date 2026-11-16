"""Offline recovery tests: fixture ETL runs only in authenticated historical code."""
import csv
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from supply_chain_analytics.recovery import historical_v1 as recovery


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Offline historical recovery test')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def historical_origin():
    value = os.environ.get('SCA_HISTORICAL_SOURCE_ROOT')
    if not value:
        pytest.skip('Set SCA_HISTORICAL_SOURCE_ROOT to authenticated preserved source')
    root = Path(value)
    recovery.verify_source(root)
    return root


def historical_python(origin):
    return Path(os.environ.get('SCA_HISTORICAL_PYTHON',
                               str(origin/'.venv'/('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))))


@pytest.fixture
def frozen(tmp_path, historical_origin):
    target = tmp_path/'historical-source'
    for name in recovery.profile()['source_files']:
        destination = target/name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(historical_origin/name, destination)
    recovery.verify_source(target)
    return target


# An explicit handcrafted fixture definition copied from the pre-existing parity
# test, not imported from active application/tests. Its schema and all ETL below
# come from authenticated preserved modules in a fresh historical interpreter.
_FIXTURE_ROWS = r'''
def fixture_rows() -> tuple[dict[str, str], ...]:
    """Fifteen handcrafted rows, independent of all protected sample assets.

    Twelve unique candidates, one exact and one canonical duplicate, and one
    missing-critical-key quarantine. Dates span January/February; missing KPI
    fields, a zero production denominator, enrichment and decimals are explicit.
    These are intended dispositions, to be verified rather than assumed.
    """
    rows = []
    for offset in range(12):
        serial = 8_700_001 + offset
        month = 1 if offset < 6 else 2
        day = date(2026, month, 4)
        start = day.replace(day=1)
        pickup = day.replace(day=3)
        actual = 0 if offset == 2 else (20 if offset == 0 else 24)
        row = dict.fromkeys(CANONICAL_COLUMNS, "")
        row.update({
            "order_id": f"ORD{serial:07}", "order_line_id": f"ORD{serial:07}-01",
            "production_order_id": f"PROD{serial:07}", "shipment_id": f"SHP{serial:07}",
            "order_date": start.isoformat(), "customer_id": f"CUS{9001 + offset % 2}",
            "customer_name": f"Parity Customer {offset % 2}", "customer_type": "OEM",
            "order_status": "Completed", "product_id": "PRD9001",
            "product_name": "Parity Product", "product_category": "Industrial Components",
            "ordered_quantity": "24", "unit_price": "12.50", "unit_weight_kg": "1.25",
            "supplier_id": "SUP901", "supplier_name": "Parity Supplier",
            "supplier_city": "Pune", "supplier_lead_time_days": "2", "supplier_rating": "4.25",
            "plant_id": "PLT901", "plant_city": "Pune",
            "planned_production_qty": "0" if offset == 2 else "24",
            "actual_production_qty": str(actual), "defective_quantity": "0",
            "downtime_minutes": "0" if offset == 2 else "6",
            "planned_start_date": start.isoformat(), "actual_start_date": start.isoformat(),
            "planned_completion_date": pickup.isoformat(), "actual_completion_date": pickup.isoformat(),
            "warehouse_id": "WH901", "warehouse_city": "Pune",
            "opening_stock": "24", "received_quantity": str(actual),
            "available_stock": str(24 + actual), "dispatched_quantity": "24",
            "closing_stock": str(actual), "reorder_level": "25",
            "carrier_id": "CAR901", "carrier_name": "Parity Carrier",
            "vehicle_id": "VEH9001", "vehicle_type": "Mini Truck", "vehicle_capacity_kg": "120.00",
            "origin": "Pune", "destination": "Mumbai", "distance_km": "150.25",
            "pickup_date": pickup.isoformat(), "promised_delivery_date": day.isoformat(),
            "actual_delivery_date": day.isoformat(), "shipped_quantity": "24",
            "delivered_quantity": "24", "damaged_quantity": "0", "shipment_status": "Delivered",
            "freight_cost": "30.01" if offset % 2 == 0 else "30.02",
            # M4's CSV contract is second-resolution text with a space separator.
            # Fractional timestamp precision is exercised separately by codec tests.
            "pickup_timestamp": f"{pickup.isoformat()} 09:00:00",
            "delivered_timestamp": f"{day.isoformat()} 09:00:00",
            "delay_reason": "No delay",
        })
        if offset == 1:
            row["customer_name"] = ""  # Recovered from other CUS9002 rows.
        if offset == 3:
            row["freight_cost"] = ""
        if offset == 4:
            row["unit_price"] = ""
        if offset == 5:
            for name in ("planned_start_date", "actual_start_date", "planned_completion_date",
                         "actual_completion_date", "pickup_date", "promised_delivery_date",
                         "actual_delivery_date", "pickup_timestamp", "delivered_timestamp"):
                row[name] = ""
        require(set(row) == set(CANONICAL_COLUMNS), "Fixture columns differ")
        rows.append(row)
    exact = dict(rows[0])
    canonical = {**rows[0], "customer_name": "  Parity Customer 0  "}
    bad = {**rows[0], "order_id": "", "order_line_id": "ORD8799999-01",
           "production_order_id": "PROD8799999", "shipment_id": "SHP8799999"}
    return tuple([*rows[:8], exact, *rows[8:], canonical, bad])
'''

_FROZEN_CREATE = r"""
import sys, json, runpy, socket
from pathlib import Path
root, base, tool = map(Path, sys.argv[1:4])
api = runpy.run_path(str(tool))
api['verify_source'](root)
api['verify_runtime'](api['profile']())
require = api['require']
sys.pycache_prefix = str(base/'absent-bytecode')
sys.path.insert(0, str(root/'src'))
def forbidden(*a, **k): raise RuntimeError('Offline fixture generator')
socket.socket.connect = socket.create_connection = forbidden
import psycopg
psycopg.connect = psycopg.Connection.connect = forbidden
import csv, hashlib
from datetime import date
from uuid import uuid4
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database.sqlite_storage import initialize_database
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor
store = SQLiteOperationalStore(base/'permanent/business.sqlite',base/'permanent',base/'scratch')
initialize_database(store.path,root=store.root,scratch_root=store.scratch_root)
archive = base/'archive'; archive.mkdir(mode=0o700)
settings = Settings(_env_file=None,DATABASE_URL=None,application_backend='sqlite',
 archive_folder=archive,etl_scratch_folder=store.scratch_root,etl_source_chunk_rows=5000,
 etl_max_quarantine_ratio=.1,automatic_ai_generation=False)
exec(json.load(sys.stdin)['fixture_definition'])
run, file_id = uuid4(), uuid4()
path = archive/(str(run)+'.csv')
with path.open('x',newline='') as stream:
 writer = csv.DictWriter(stream,fieldnames=CANONICAL_COLUMNS,lineterminator='\n')
 writer.writeheader(); writer.writerows(fixture_rows())
path.chmod(0o600)
repo=SQLiteIngestionRepository(store)
repo.create_run(run_id=run,source_identifier=str(run),original_filename=path.name)
repo.attach_canonical_file(run_id=run,file_id=file_id,original_filename=path.name,
 archived_path=path.name,checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),file_size_bytes=path.stat().st_size)
SQLiteBatchProcessor(store,settings).process(run)
for name,module in tuple(sys.modules.items()):
 if name.startswith('supply_chain_analytics') and getattr(module,'__file__',None):
  api['require'](Path(module.__file__).resolve().is_relative_to(root/'src'),'Fixture source provenance differs')
api['verify_source'](root)
print(json.dumps({'runtime_prefix':sys.prefix}))
"""


@dataclass
class DisposableStore:
    path: Path
    root: Path
    scratch_root: Path
    python: Path

    @contextmanager
    def transaction(self, *, write=False):
        # These connections exist only for deliberate corruption of disposable
        # fixtures. No active application UDFs or schemas are imported.
        db = sqlite3.connect(self.path.as_uri()+'?mode='+('rw' if write else 'ro'), uri=True)
        try:
            if write:
                db.execute('PRAGMA ignore_check_constraints=ON')
            yield db
            if write:
                db.commit()
        finally:
            db.close()


def create_historical_context(tmp_path, frozen, python):
    tmp_path.chmod(0o700)
    tool = Path(recovery.__file__).resolve()
    result = subprocess.run([str(python),'-I','-B','-c',_FROZEN_CREATE,str(frozen),str(tmp_path),str(tool)],
                            input=json.dumps({'fixture_definition':_FIXTURE_ROWS}),
                            env={},text=True,capture_output=True,timeout=60)
    assert result.returncode == 0, result.stderr
    assert Path(json.loads(result.stdout)['runtime_prefix']) == python.parent.parent
    store = DisposableStore(tmp_path/'permanent/business.sqlite',tmp_path/'permanent',tmp_path/'scratch',python)
    return store, SimpleNamespace(archive_folder=tmp_path/'archive')


@pytest.fixture
def context(tmp_path, frozen, historical_origin):
    return create_historical_context(tmp_path, frozen, historical_python(historical_origin))


def state(store):
    return hashlib.sha256(store.path.read_bytes()).hexdigest()


def inspect(frozen, context, tmp_path, **kwargs):
    store, settings = context
    return recovery.inspect_copy(frozen, store.path, settings.archive_folder,
                                 tmp_path/'compat-scratch',python_executable=store.python,**kwargs)


def test_trusted_source_and_full_small_audit(frozen, context, tmp_path):
    store, settings = context
    before = state(store)
    result = inspect(frozen, context, tmp_path, audit=True)
    assert result['full_recovery_audit'] is True
    assert result['source_files_verified'] == 81
    assert result['actual_audit_rows'] == 15
    assert Path(result['runtime_prefix']) == store.python.parent.parent
    assert result['identities'][0].split(':')[1] == recovery.LOGIC_SHA256
    assert state(store) == before


@pytest.mark.parametrize('damage', ['unknown', 'malformed', 'mask', 'run', 'settings', 'dq', 'archive', 'business', 'accepted', 'counts', 'missing'])
def test_rejects_tampering(frozen, context, tmp_path, damage):
    store, settings = context
    if damage == 'archive':
        next(settings.archive_folder.iterdir()).write_bytes(b'altered')
    else:
        with store.transaction(write=True) as db:
            if damage in ('unknown', 'malformed', 'run'):
                if damage == 'malformed':
                    db.execute('PRAGMA ignore_check_constraints=ON')
                original = db.execute('SELECT transformation_version FROM etl_checkpoints').fetchone()[0]
                changed = {'unknown': original.replace(recovery.LOGIC_SHA256, '0'*64),
                           'malformed': 'm4-v2:broken', 'run': original[:-64]+'0'*64}[damage]
                db.execute('UPDATE etl_checkpoints SET transformation_version=?', (changed,))
            elif damage == 'mask':
                order = json.loads(db.execute('SELECT invalid_mask_order FROM etl_checkpoints').fetchone()[0])
                order[0], order[1] = order[1], order[0]
                db.execute('UPDATE etl_checkpoints SET invalid_mask_order=?', (json.dumps(order),))
            elif damage == 'settings':
                db.execute("UPDATE etl_checkpoints SET settings_sha256=?", ('0'*64,))
            elif damage == 'dq':
                db.execute("UPDATE data_quality_events SET message='altered' WHERE event_id=(SELECT min(event_id) FROM data_quality_events)")
            elif damage == 'business':
                db.execute('DELETE FROM shipments WHERE shipment_id=(SELECT min(shipment_id) FROM shipments)')
            elif damage == 'accepted':
                db.execute('UPDATE etl_checkpoints SET accepted_sha256=?', ('0'*64,))
            elif damage == 'counts':
                db.execute('UPDATE ingestion_runs SET source_row_count=source_row_count+1')
            else:
                db.execute('DELETE FROM data_quality_events')
                db.execute('DELETE FROM quarantined_records')
                db.execute('DELETE FROM etl_checkpoints')
    before = state(store)
    with pytest.raises(recovery.HistoricalRecoveryError):
        inspect(frozen, context, tmp_path, audit=True)
    assert state(store) == before


@pytest.mark.parametrize('damage', ['hashed', 'unhashed', 'extra', 'bytecode', 'missing', 'linked'])
def test_source_provenance_rejects(frozen, tmp_path, damage):
    target = frozen/'src/supply_chain_analytics/etl/batch_checkpoint.py'
    if damage == 'hashed':
        target.write_bytes(target.read_bytes()+b'\n# altered\n')
    elif damage == 'unhashed':
        target = frozen/'src/supply_chain_analytics/sqlite_ops/backup.py'
        target.write_bytes(target.read_bytes()+b'\n# altered\n')
    elif damage == 'extra':
        (target.parent/'foreign.py').write_text('')
    elif damage == 'bytecode':
        (target.parent/'foreign.pyc').write_bytes(b'altered')
    elif damage == 'missing':
        target.unlink()
    else:
        outside = tmp_path/'alias.py'
        shutil.copyfile(target, outside)
        target.unlink()
        target.symlink_to(outside)
    with pytest.raises(recovery.HistoricalRecoveryError):
        recovery.verify_source(frozen)


def test_runtime_and_profile_fail_closed(monkeypatch):
    trusted = recovery.profile()
    # The active native runtime must fail closed because legacy PostgreSQL dependencies are excluded.
    with pytest.raises(recovery.HistoricalRecoveryError):
        recovery.verify_runtime(trusted)
    for key in ('python', 'sqlite', 'packages'):
        altered = json.loads(json.dumps(trusted))
        altered['runtime'][key] = [] if key == 'packages' else 'missing'
        with pytest.raises(recovery.HistoricalRecoveryError):
            recovery.verify_runtime(altered)
    monkeypatch.setattr(recovery, 'PROFILE_SHA256', '0'*64)
    with pytest.raises(recovery.HistoricalRecoveryError):
        recovery.profile()
    # If the historical environment is configured, verify that positive runtime verification succeeds in it.
    historical_root = os.environ.get('SCA_HISTORICAL_SOURCE_ROOT')
    if historical_root:
        python = historical_python(Path(historical_root))
        cmd = [str(python), '-c',
               'from supply_chain_analytics.recovery import historical_v1 as recovery; '
               'trusted = recovery.profile(); recovery.verify_runtime(trusted)']
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


@pytest.mark.parametrize('ratio', [-1, 2, True, float('nan'), float('inf'), '0.1'])
def test_invalid_settings_fail_before_dispatch(frozen, context, tmp_path, ratio):
    with pytest.raises(recovery.HistoricalRecoveryError):
        inspect(frozen, context, tmp_path, quarantine_ratio=ratio)


def test_p0_c_restored_copy_without_100k_replay(tmp_path):
    """Opt-in metadata/archive/DQ validation; full 100K reconstruction is barred."""
    import hashlib
    location = os.environ.get('SCA_P0_C_EVIDENCE')
    source_root = os.environ.get('SCA_HISTORICAL_SOURCE_ROOT')
    if not location or not source_root:
        pytest.skip('Requires explicit P0-C evidence and preserved P0-B source paths')
    evidence = Path(location)
    original_db = evidence/'restore/database/restored.sqlite'
    def sha(path):
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024*1024), b''):
                digest.update(block)
        return digest.hexdigest()
    before = sha(original_db)
    tmp_path.chmod(0o700)
    database_root = tmp_path/'database'
    database_root.mkdir(mode=0o700)
    database = database_root/'copy.sqlite'
    shutil.copyfile(original_db, database)
    database.chmod(0o600)
    archives = tmp_path/'archives'
    shutil.copytree(evidence/'archives', archives)
    def check(label, **kwargs):
        return recovery.inspect_copy(Path(source_root), database, archives, tmp_path/label,
                                     python_executable=historical_python(Path(source_root)),**kwargs)
    original_copy = sha(database)
    result = check('inspect')
    assert result['source_rows'] == 100000 and result['full_recovery_audit'] is False
    assert result['identities'] == [
        'm4-v2:'+recovery.LOGIC_SHA256+':7129954665a4b44e157d6c161df2d279302109975b64d6fd14d8a0ac03e15025']
    assert sha(database) == original_copy
    with pytest.raises(recovery.HistoricalRecoveryError, match='source-row limit'):
        check('barred-full-replay', audit=True)
    assert not (tmp_path/'barred-full-replay').exists()
    store = DisposableStore(database, database_root, tmp_path/'write-scratch',historical_python(Path(source_root)))
    with store.transaction(write=True) as db:
        original = db.execute('SELECT transformation_version FROM etl_checkpoints').fetchone()[0]
        db.execute('UPDATE etl_checkpoints SET transformation_version=?', (original.replace(recovery.LOGIC_SHA256,'0'*64),))
    with pytest.raises(recovery.HistoricalRecoveryError, match='identity'):
        check('untrusted')
    with store.transaction(write=True) as db:
        db.execute('UPDATE etl_checkpoints SET transformation_version=?', (original,))
    archive = next(archives.rglob('*.csv'))
    with archive.open('ab') as stream:
        stream.write(b'altered')
    with pytest.raises(recovery.HistoricalRecoveryError, match='ARCHIVE_INTEGRITY_MISMATCH'):
        check('altered-archive')
    assert sha(original_db) == before
    manifest = json.loads((evidence/'archive-manifest.json').read_text())
    assert all(sha(evidence/'archives'/entry['relative_path']) == entry['sha256'] for entry in manifest)


@pytest.mark.parametrize('limit', [0, -1, True, 100001, 5.0, '5000'])
def test_invalid_audit_bound_rejected(frozen, context, tmp_path, limit):
    with pytest.raises(recovery.HistoricalRecoveryError, match='source-row limit'):
        inspect(frozen, context, tmp_path, max_source_rows=limit)


@pytest.mark.parametrize('limit,message', [(5,'source-row limit'), (20,'count differs from checkpoint')])
def test_actual_archive_limit_rejects_understated_counts(frozen, context, tmp_path, limit, message):
    store, settings = context
    # Both persisted count sets agree, but the immutable archive still has 15
    # records. DQ, archive bytes, identity and settings remain untouched.
    with store.transaction(write=True) as db:
        for table in ('etl_checkpoints', 'ingestion_runs'):
            db.execute(f'UPDATE {table} SET source_row_count=4, accepted_row_count=1')
    before = state(store)
    with pytest.raises(recovery.HistoricalRecoveryError, match=message):
        with recovery.historical_audit_policy(max_source_rows=limit):
            inspect(frozen, context, tmp_path, audit=True)
    assert not (tmp_path/'compat-scratch').exists()  # No historical reconstruction.
    assert state(store) == before


@pytest.mark.parametrize('body,limit,expected', [
    ('a,b\n"one\ntwo",value\n\nlast,value\n',2,2),
    ('a,b\nx,y\nx,y\n',1,None),
    ('a,b\n"unterminated\n',10,None),
    ('a,b\nx\n',10,None),
    ('a,b\n',10,None),
    ('a,a\nx,y\n',10,None),
    ('a,b\n'+('x'*65537)+',y\n',10,None),
    ('a,b\n"'+('x\n'*33000)+'",y\n',10,None),
])
def test_bounded_actual_record_counter(tmp_path, body, limit, expected):
    path = tmp_path/'records.csv'
    path.write_text(body)
    if expected is None:
        with pytest.raises(recovery.HistoricalRecoveryError):
            recovery._count_archive_records(path, ('a','b'), limit)
    else:
        assert recovery._count_archive_records(path, ('a','b'), limit) == expected


def test_fixture_and_audit_ignore_active_etl(frozen, historical_origin, tmp_path, monkeypatch):
    import sys
    from types import ModuleType
    class Unavailable(ModuleType):
        def __getattr__(self, name):
            raise AssertionError('Active ETL must not generate historical fixtures')
    for name in ('supply_chain_analytics.sqlite_ops.processing',
                 'supply_chain_analytics.etl.batch_checkpoint'):
        monkeypatch.setitem(sys.modules, name, Unavailable(name))
    # Simulate an unusable active environment without changing any actual code.
    monkeypatch.setenv('SCA_BACKEND', 'postgresql')
    python = historical_python(historical_origin)
    context = create_historical_context(tmp_path, frozen, python)
    result = inspect(frozen, context, tmp_path, audit=True)
    assert result['actual_audit_rows'] == 15
    assert result['identities'][0].split(':')[1] == recovery.LOGIC_SHA256
    assert Path(result['runtime_prefix']) == python.parent.parent


@pytest.fixture
def policy_dispatch(frozen, tmp_path, monkeypatch):
    """Observe request/timeout only; real-child audits have separate tests."""
    from uuid import uuid4
    calls = []
    run = str(uuid4())
    def dispatch(*args, **kwargs):
        request = json.loads(kwargs['input'])
        limits = (request['max_source_rows'], kwargs['timeout'])
        calls.append(limits)
        assert args[0][1:3] == ['-I', '-B']
        return subprocess.CompletedProcess([], 0, json.dumps(dict(
            observed_limits=limits, profile=recovery.profile()['format'], verified_run_ids=[run],
            selected_run_audit=True, full_recovery_audit=False)), '')
    monkeypatch.setattr(recovery.subprocess, 'run', dispatch)
    def invoke(*, selected=False, **kwargs):
        method = recovery.audit_selected_runs if selected else recovery.inspect_copy
        if selected:
            kwargs['selected_run_ids'] = [run]
        result = method(frozen, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch', **kwargs)
        return tuple(result['observed_limits'])
    return invoke


@pytest.mark.parametrize('selected', [False, True])
def test_audit_policy_defaults_and_per_field_precedence(policy_dispatch, selected):
    call = lambda **kw: policy_dispatch(selected=selected, **kw)
    assert call() == (5000, 180)
    with recovery.historical_audit_policy(max_source_rows=30, subprocess_timeout=450.5):
        assert call() == (30, 450.5)
        assert call(max_source_rows=15) == (15, 450.5)
        assert call(subprocess_timeout=60) == (30, 60)
        assert call(max_source_rows=40, subprocess_timeout=500) == (40, 500)
        assert call(max_source_rows=5000, subprocess_timeout=180) == (5000, 180)
        with recovery.historical_audit_policy(subprocess_timeout=20):
            assert call() == (30, 20)
        assert call() == (30, 450.5)
        with pytest.raises(RuntimeError, match='nested failure'):
            with recovery.historical_audit_policy(max_source_rows=10):
                assert call() == (10, 450.5)
                raise RuntimeError('nested failure')
        assert call() == (30, 450.5)
    assert call() == (5000, 180)
    # Ceiling values are dispatch-only checks; no large source is generated.
    with recovery.historical_audit_policy(max_source_rows=100000, subprocess_timeout=1800):
        assert call() == (100000, 1800)
    assert call() == (5000, 180)


_INVALID_ROWS = [None, True, False, 0, -1, 100001, 10**1000, 1.0, '15', [], {}, float('nan'), float('inf')]
_INVALID_TIMEOUTS = [None, True, False, 0, -1, 1800.1, 1801, 10**1000, '180', [], {}, float('nan'), float('inf'), -float('inf')]


@pytest.mark.parametrize('field,value', [('max_source_rows', v) for v in _INVALID_ROWS] +
    [('subprocess_timeout', v) for v in _INVALID_TIMEOUTS])
def test_invalid_policy_or_api_arguments_rejected_before_dispatch(tmp_path, monkeypatch, field, value):
    def forbidden(*a, **k):
        pytest.fail('Invalid policy must fail before source or child dispatch')
    monkeypatch.setattr(recovery, 'verify_source', forbidden)
    monkeypatch.setattr(recovery.subprocess, 'run', forbidden)
    kwargs = {field: value}
    with pytest.raises(recovery.HistoricalRecoveryError, match='Invalid audit'):
        with recovery.historical_audit_policy(**kwargs):
            pytest.fail('Invalid scope was entered')
    with pytest.raises(recovery.HistoricalRecoveryError, match='Invalid audit'):
        recovery.inspect_copy(tmp_path, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch', **kwargs)
    from uuid import uuid4
    with pytest.raises(recovery.HistoricalRecoveryError, match='Invalid audit'):
        recovery.audit_selected_runs(tmp_path, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch',
                                     selected_run_ids=[str(uuid4())], **kwargs)


def test_invalid_nested_scope_does_not_change_outer_policy(policy_dispatch):
    with recovery.historical_audit_policy(max_source_rows=30, subprocess_timeout=300):
        with pytest.raises(recovery.HistoricalRecoveryError):
            with recovery.historical_audit_policy(max_source_rows=False):
                pytest.fail('Invalid scope entered')
        assert policy_dispatch() == (30, 300)
    assert policy_dispatch() == (5000, 180)


def test_independent_and_copied_contexts_isolate_policies(policy_dispatch):
    from contextvars import Context, copy_context
    with recovery.historical_audit_policy(max_source_rows=30, subprocess_timeout=300):
        copied = copy_context()
        assert Context().run(policy_dispatch) == (5000, 180)
    assert policy_dispatch() == (5000, 180)
    assert copied.run(policy_dispatch) == (30, 300)
    def scoped():
        with recovery.historical_audit_policy(max_source_rows=7):
            return policy_dispatch()
    assert copied.run(scoped) == (7, 300)
    assert copied.run(policy_dispatch) == (30, 300)
    assert policy_dispatch() == (5000, 180)


def test_concurrent_async_contexts_do_not_leak_policy(policy_dispatch):
    import asyncio
    async def exercise():
        first, second = asyncio.Event(), asyncio.Event()
        async def scoped(rows, timeout, entered, other):
            with recovery.historical_audit_policy(max_source_rows=rows, subprocess_timeout=timeout):
                entered.set()
                await other.wait()
                assert policy_dispatch() == (rows, timeout)
            assert policy_dispatch() == (5000, 180)
        await asyncio.gather(scoped(15, 300, first, second), scoped(30, 600, second, first))
    asyncio.run(exercise())
    assert policy_dispatch() == (5000, 180)


def test_concurrent_threads_do_not_leak_policy(policy_dispatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)
    def scoped(rows):
        assert policy_dispatch() == (5000, 180)
        with recovery.historical_audit_policy(max_source_rows=rows, subprocess_timeout=300):
            barrier.wait(timeout=10)
            assert policy_dispatch() == (rows, 300)
        assert policy_dispatch() == (5000, 180)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(scoped, rows) for rows in (15, 30)]
        for result in results:
            result.result(timeout=15)
    assert policy_dispatch() == (5000, 180)


def test_scoped_timeout_fails_closed_and_restores_context(frozen, tmp_path, monkeypatch):
    calls = []
    def timeout(*a, **kw):
        calls.append(kw['timeout'])
        raise subprocess.TimeoutExpired(a[0], kw['timeout'], output='sensitive fixture output')
    monkeypatch.setattr(recovery.subprocess, 'run', timeout)
    with pytest.raises(recovery.HistoricalRecoveryError, match='^Historical verifier timed out$'):
        with recovery.historical_audit_policy(max_source_rows=15, subprocess_timeout=300):
            recovery.inspect_copy(frozen, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch')
    with pytest.raises(recovery.HistoricalRecoveryError, match='^Historical verifier timed out$'):
        recovery.inspect_copy(frozen, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch')
    assert calls == [300, 180]  # No automatic retry.
