"""Selected audits use real historical/native fixtures, never substituted hashes."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from supply_chain_analytics.recovery import historical_v1 as recovery
from tests.sqlite_storage.test_historical_recovery_v1 import (
    _FIXTURE_ROWS, _FROZEN_CREATE, context, frozen, historical_origin,
    historical_python, offline, state,
)


def ids(store):
    with store.transaction() as db:
        return [row[0] for row in db.execute(
            'SELECT ingestion_run_id FROM etl_checkpoints ORDER BY ingestion_run_id')]


def audit(frozen, context, tmp_path, selected, name='selected', **kwargs):
    store, settings = context
    return recovery.audit_selected_runs(
        frozen, store.path, settings.archive_folder, tmp_path/name,
        selected_run_ids=selected, python_executable=store.python, **kwargs)


def append_run(context, frozen, *, native=False, pending=False):
    """Create real new-key rows through the chosen implementation in a subprocess."""
    store, settings = context
    root = Path(__file__).resolve().parents[2] if native else frozen
    script = _FROZEN_CREATE.replace(
        'initialize_database(store.path,root=store.root,scratch_root=store.scratch_root)', '')
    script = script.replace("archive.mkdir(mode=0o700)", "None")
    if native:
        # Native fixture code is from the isolated current checkout. Historical
        # fixtures ALWAYS authenticate the frozen tree and runtime unchanged.
        script = script.replace("api['verify_source'](root)",
                                "assert root == Path(sys.argv[4])")
    if pending:
        script = script.replace('SQLiteBatchProcessor(store,settings).process(run)',
            'from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline\n'
            'from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository\n'
            'handoff = BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run)\n'
            'handoff.workspace.discard_owned()')
    script = script.replace("{'runtime_prefix':sys.prefix}",
                            "{'runtime_prefix':sys.prefix,'run_id':str(run)}")
    definition = _FIXTURE_ROWS.replace('8_700_001', '8_800_001' if native else '8_900_001')
    definition = definition.replace('8799999', '8899999' if native else '8999999')
    result = subprocess.run(
        [str(store.python), '-I', '-B', '-c', script, str(root), str(store.root.parent),
         str(Path(recovery.__file__).resolve()), str(root)],
        input=json.dumps({'fixture_definition': definition}), env={},
        text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)['run_id']


def test_selected_equivalent_to_original_full_audit(frozen, context, tmp_path):
    store, settings = context
    selected = ids(store)
    before = state(store)
    original = recovery.inspect_copy(frozen, store.path, settings.archive_folder,
        tmp_path/'full', audit=True, python_executable=store.python)
    result = audit(frozen, context, tmp_path, selected)
    assert result['verified_run_ids'] == selected
    assert result['selected_run_audit'] is True
    assert result['full_recovery_audit'] is False
    assert original['full_recovery_audit'] is True
    for field in ('identities', 'archives_verified', 'source_rows', 'actual_audit_rows',
                  'source_files_verified', 'runtime_prefix', 'profile', 'verified_run_ids'):
        assert result[field] == original[field]
    assert result['source_rows'] == 15
    assert result['actual_audit_rows'] == 15
    assert result['archives_verified'] == 1
    with store.transaction() as db:
        assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == 12
        assert db.execute('SELECT accepted_row_count, quarantined_row_count, duplicate_row_count '
                          'FROM etl_checkpoints').fetchone() == (12, 1, 2)
    assert state(store) == before


def test_multiple_selected_runs(frozen, context, tmp_path):
    store, settings = context
    first = ids(store)[0]
    second = append_run(context, frozen)
    before = state(store)
    result = audit(frozen, context, tmp_path, [second, first])
    assert result['verified_run_ids'] == sorted([first, second])
    assert len(result['identities']) == 2
    assert result['actual_audit_rows'] == 30
    full = recovery.inspect_copy(frozen, store.path, settings.archive_folder,
        tmp_path/'full', audit=True, python_executable=store.python)
    assert full['identities'] == result['identities']
    assert full['actual_audit_rows'] == 30
    assert state(store) == before


@pytest.mark.parametrize('pending', [False, True])
def test_mixed_complete_snapshot(frozen, context, tmp_path, pending):
    store, settings = context
    historical = ids(store)[0]
    native = append_run(context, frozen, native=True, pending=pending)
    with store.transaction() as db:
        checkpoints = db.execute('SELECT ingestion_run_id,transformation_version FROM etl_checkpoints '
                                 'ORDER BY ingestion_run_id').fetchall()
        assert len(checkpoints) == 2
        assert dict(checkpoints)[historical].split(':')[1] == recovery.LOGIC_SHA256
        assert dict(checkpoints)[native].split(':')[1] != recovery.LOGIC_SHA256
        assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == (12 if pending else 24)
    before = state(store)
    result = audit(frozen, context, tmp_path, [historical])
    assert result['verified_run_ids'] == [historical]
    assert result['actual_audit_rows'] == 15
    assert result['archives_verified'] == 2  # All archive bytes still checked.
    with pytest.raises(recovery.HistoricalRecoveryError, match='identity'):
        audit(frozen, context, tmp_path, [native], name='native-rejected')
    with pytest.raises(recovery.HistoricalRecoveryError, match='identity'):
        recovery.inspect_copy(frozen, store.path, settings.archive_folder,
            tmp_path/'full-rejected', audit=True, python_executable=store.python)
    assert state(store) == before
    with store.transaction(write=True) as db:
        db.execute('DELETE FROM etl_checkpoints WHERE ingestion_run_id=?', (native,))
    damaged = state(store)
    with pytest.raises(recovery.HistoricalRecoveryError, match='without checkpoint|missing checkpoint'):
        audit(frozen, context, tmp_path, [historical], name='global-missing')
    assert state(store) == damaged


def test_pending_historical_is_reconstructed_without_loading(frozen, context, tmp_path):
    store, settings = context
    run = append_run(context, frozen, pending=True)
    before = state(store)
    result = audit(frozen, context, tmp_path, [run])
    assert result['verified_run_ids'] == [run]
    with store.transaction() as db:
        assert db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?', (run,)).fetchone()[0] == 'TRANSFORMING'
        assert db.execute('SELECT count(*) FROM shipments').fetchone()[0] == 12
    assert state(store) == before


@pytest.mark.parametrize('selected', [None, [], '', 'not-a-list', (), [None], [1],
    ['bad'], ['00000000000000000000000000000000'],
    ['AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA'],
    ['00000000-0000-0000-0000-000000000000'] * 2,
    [str(uuid4()) for _ in range(129)]])
def test_invalid_selection_before_dispatch(tmp_path, monkeypatch, selected):
    def forbidden(*a, **k):
        pytest.fail('Invalid request must not authenticate/import/dispatch')
    monkeypatch.setattr(recovery, 'verify_source', forbidden)
    with pytest.raises(recovery.HistoricalRecoveryError):
        recovery.audit_selected_runs(tmp_path, tmp_path/'db', tmp_path/'archive',
            tmp_path/'scratch', selected_run_ids=selected)


def test_omitted_selection(tmp_path):
    with pytest.raises(TypeError):
        recovery.audit_selected_runs(tmp_path, tmp_path/'db', tmp_path/'archive', tmp_path/'scratch')


def test_unknown_and_duplicate_ids(frozen, context, tmp_path):
    store, settings = context
    before = state(store)
    run = ids(store)[0]
    for selected in ([str(uuid4())], [run, str(uuid4())], [run, run]):
        with pytest.raises(recovery.HistoricalRecoveryError):
            audit(frozen, context, tmp_path, selected)
        assert not (tmp_path/'selected').exists()
    assert state(store) == before


@pytest.mark.parametrize('damage', ['uuid', 'mask', 'settings', 'archive', 'accepted',
    'dq', 'dq_order', 'quarantine', 'counts', 'state', 'missing_checkpoint', 'business'])
def test_selected_corruption_fails_read_only(frozen, context, tmp_path, damage):
    store, settings = context
    run = ids(store)[0]
    if damage == 'archive':
        next(settings.archive_folder.iterdir()).write_bytes(b'corrupt')
    else:
        with store.transaction(write=True) as db:
            if damage == 'uuid':
                other = str(uuid4())
                # Move all run references consistently: old identity must still fail.
                for table in ('ingestion_runs', 'etl_checkpoints', 'data_quality_events',
                              'quarantined_records', 'customers', 'products', 'suppliers',
                              'plants', 'warehouses', 'carriers', 'vehicles', 'orders',
                              'order_lines', 'production_records', 'inventory_fulfillment', 'shipments'):
                    columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                    for column in columns & {'ingestion_run_id', 'first_seen_run_id', 'last_seen_run_id'}:
                        db.execute(f'UPDATE {table} SET {column}=? WHERE {column}=?', (other, run))
                run = other
            elif damage == 'mask':
                order = json.loads(db.execute('SELECT invalid_mask_order FROM etl_checkpoints').fetchone()[0])
                order[0], order[1] = order[1], order[0]
                db.execute('UPDATE etl_checkpoints SET invalid_mask_order=?', (json.dumps(order),))
            elif damage in ('accepted', 'settings'):
                column = 'accepted_sha256' if damage == 'accepted' else 'settings_sha256'
                db.execute(f'UPDATE etl_checkpoints SET {column}=?', ('0'*64,))
            elif damage == 'dq':
                db.execute("UPDATE data_quality_events SET message='changed'")
            elif damage == 'dq_order':
                db.execute('UPDATE data_quality_events SET event_id=event_id+100000')
                db.execute('UPDATE data_quality_events SET event_id=200000-event_id')
            elif damage == 'quarantine':
                db.execute("UPDATE quarantined_records SET reason_code='CHANGED'")
            elif damage == 'counts':
                db.execute('UPDATE ingestion_runs SET warning_count=warning_count+1')
            elif damage == 'state':
                db.execute("UPDATE ingestion_runs SET status='RECEIVED'")
            elif damage == 'missing_checkpoint':
                db.execute('DELETE FROM etl_checkpoints')
            else:
                db.execute('DELETE FROM shipments WHERE shipment_id=(SELECT min(shipment_id) FROM shipments)')
    before = state(store)
    with pytest.raises(recovery.HistoricalRecoveryError,
                       match='identity' if damage in ('uuid', 'mask') else None):
        audit(frozen, context, tmp_path, [run])
    assert state(store) == before


@pytest.mark.parametrize('failure', ['unavailable', 'timeout', 'exit', 'json', 'omitted', 'extra', 'duplicate', 'wrong', 'partial'])
def test_dispatch_failures_and_exact_reconciliation(frozen, tmp_path, monkeypatch, failure):
    run = str(uuid4())
    expected = dict(profile=recovery.profile()['format'], verified_run_ids=[run],
                    selected_run_audit=True, full_recovery_audit=False)
    def dispatch(*a, **kw):
        assert a[0][1:3] == ['-I', '-B']
        assert kw['timeout'] == 180
        assert json.loads(kw['input'])['selected_run_ids'] == [run]
        if failure == 'unavailable':
            raise FileNotFoundError('sensitive runtime path')
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(a[0], 180, output='sensitive output')
        if failure == 'exit':
            return SimpleNamespace(returncode=1, stdout='', stderr='sensitive stderr')
        if failure == 'json':
            return SimpleNamespace(returncode=0, stdout='not JSON')
        if failure == 'omitted': del expected['verified_run_ids']
        if failure == 'extra': expected['verified_run_ids'].append(str(uuid4()))
        if failure == 'duplicate': expected['verified_run_ids'].append(run)
        if failure == 'wrong': expected['verified_run_ids'] = [str(uuid4())]
        if failure == 'partial': expected['selected_run_audit'] = False
        return SimpleNamespace(returncode=0, stdout=json.dumps(expected))
    monkeypatch.setattr(recovery.subprocess, 'run', dispatch)
    with pytest.raises(recovery.HistoricalRecoveryError) as error:
        recovery.audit_selected_runs(frozen, tmp_path/'db', tmp_path/'archives', tmp_path/'scratch',
                                     selected_run_ids=[run])
    assert 'sensitive' not in str(error.value)
    assert not (tmp_path/'scratch').exists()


def test_actual_missing_interpreter(frozen, context, tmp_path):
    store, settings = context
    with pytest.raises(recovery.HistoricalRecoveryError, match='unavailable'):
        recovery.audit_selected_runs(frozen, store.path, settings.archive_folder, tmp_path/'scratch-2',
            selected_run_ids=ids(store), python_executable=tmp_path/'absent-python')


@pytest.mark.parametrize('tamper', ['source', 'profile', 'runtime'])
def test_authentication_before_historical_import(frozen, context, tmp_path, tamper):
    store, settings = context
    tool = tmp_path/'wrapper.py'
    tool.write_bytes(Path(recovery.__file__).read_bytes())
    profile = tmp_path/'historical_v1_profile.json'
    profile.write_bytes(Path(recovery.__file__).with_name(profile.name).read_bytes())
    if tamper == 'source':
        target = frozen/'src/supply_chain_analytics/sqlite_ops/backup.py'
        target.write_bytes(target.read_bytes()+b'\nraise RuntimeError("must not import")\n')
    elif tamper == 'profile':
        profile.write_bytes(profile.read_bytes()+b' ')
    script = '''import json, runpy, sys
api = runpy.run_path(sys.argv[1])
class ForbidApplication:
 def find_spec(self, fullname, path=None, target=None):
  if fullname.startswith('supply_chain_analytics'):
   raise AssertionError('Application import before authentication')
sys.meta_path.insert(0,ForbidApplication())
'''
    if tamper == 'runtime':
        script += "sys.version = 'wrong build'\n"
    script += '''try:
 api['_child'](json.load(sys.stdin))
except api['HistoricalRecoveryError']:
 print('authentication rejected before import')
else:
 raise AssertionError('Authentication accepted corruption')
'''
    result = subprocess.run([str(store.python), '-I', '-B', '-c', script, str(tool)],
        input=json.dumps(dict(source_root=str(frozen), database=str(store.path),
            archive_root=str(settings.archive_folder), scratch_root=str(tmp_path/'scratch-3'),
            audit=True, selected_run_ids=ids(store), quarantine_ratio=.1, max_source_rows=5000)),
        text=True, capture_output=True, env={}, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'authentication rejected before import'


def test_selected_actual_row_bound(frozen, context, tmp_path):
    store, settings = context
    before = state(store)
    with pytest.raises(recovery.HistoricalRecoveryError, match='source-row limit'):
        audit(frozen, context, tmp_path, ids(store), max_source_rows=5)
    assert state(store) == before
    assert not (tmp_path/'selected').exists()


def test_selected_original_adapter_never_writes_main(frozen, context, tmp_path):
    """Observe actual SQLite authorizations without substituting any validator."""
    import hashlib
    store, settings = context
    before = state(store)
    archives = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in settings.archive_folder.iterdir()}
    script = r'''
import json, runpy, sqlite3, sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
api = runpy.run_path(sys.argv[1])
request = json.load(sys.stdin)
original = sqlite3.connect
main_connections = []
writes = []
actions = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
           sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_ALTER_TABLE}
def authorize(action, arg1, arg2, database, trigger):
 if database == 'main' and action in actions:
  writes.append(action)
  return sqlite3.SQLITE_DENY
 return sqlite3.SQLITE_OK
def observed(database, *args, **kwargs):
 name = str(database)
 db = original(database, *args, **kwargs)
 if Path(unquote(urlsplit(name).path)) == Path(request['database']):
  assert 'mode=ro' in urlsplit(name).query
  main_connections.append(name)
  db.set_authorizer(authorize)
 return db
sqlite3.connect = observed
result = api['_child'](request)
assert main_connections and not writes
result['read_only_connections'] = len(main_connections)
print(json.dumps(result))
'''
    result = subprocess.run([str(store.python), '-I', '-B', '-c', script,
            str(Path(recovery.__file__).resolve())], env={}, text=True, capture_output=True,
        timeout=180, input=json.dumps(dict(source_root=str(frozen), database=str(store.path),
            archive_root=str(settings.archive_folder), scratch_root=str(tmp_path/'observed'),
            audit=True, selected_run_ids=ids(store), quarantine_ratio=.1, max_source_rows=5000)))
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response['verified_run_ids'] == ids(store)
    assert response['read_only_connections'] > 0
    assert state(store) == before
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in settings.archive_folder.iterdir()} == archives


@pytest.mark.parametrize('multiple,limit,succeeds', [
    (False, 14, False), (False, 15, True), (False, 16, True),
    (True, 29, False), (True, 30, True),
])
def test_scoped_actual_row_boundary_and_aggregate_limit(frozen, context, tmp_path, multiple, limit, succeeds):
    store, settings = context
    if multiple:
        append_run(context, frozen)
    before = state(store)
    selected = ids(store)
    with recovery.historical_audit_policy(max_source_rows=limit, subprocess_timeout=300):
        if succeeds:
            result = audit(frozen, context, tmp_path, selected)
            assert result['actual_audit_rows'] == (30 if multiple else 15)
            assert result['verified_run_ids'] == selected
            assert result['source_files_verified'] == 81
            assert Path(result['runtime_prefix']) == store.python.parent.parent
            assert all(value.split(':')[1] == recovery.LOGIC_SHA256 for value in result['identities'])
        else:
            with pytest.raises(recovery.HistoricalRecoveryError, match='Actual archive exceeds explicit source-row limit'):
                audit(frozen, context, tmp_path, selected)
            assert not (tmp_path/'selected').exists()
    assert state(store) == before
