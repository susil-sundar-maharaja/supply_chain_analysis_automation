"""D3-2 integration uses authentic historical and current native checkpoints."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops import backup as b
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from supply_chain_analytics.etl.native_identity import transformation_version_native
from supply_chain_analytics.etl.models import ETLRecoveryError
from tests.sqlite_storage.test_historical_recovery_v1 import (
    context, frozen, historical_origin, historical_python, offline,
)
from tests.sqlite_storage.test_historical_selected_v1 import append_run, ids
from tests.sqlite_storage.test_processing import state


@pytest.fixture
def configured(context, frozen):
    old, simple = context
    store = SQLiteOperationalStore(old.path, old.root, old.scratch_root)
    settings = Settings(_env_file=None, DATABASE_URL=None, application_backend='sqlite',
        archive_folder=simple.archive_folder, etl_scratch_folder=store.scratch_root,
        etl_source_chunk_rows=5000, etl_max_quarantine_ratio=.1, automatic_ai_generation=False)
    return store, settings, b.HistoricalAudit(frozen, old.python)


def target_for(store, settings):
    parent = store.root.parent/('restore-'+str(uuid4()))
    parent.mkdir(mode=0o700)
    target = SQLiteOperationalStore(parent/'db/result.sqlite', parent/'db', parent/'scratch')
    return target, settings.model_copy(update={'etl_scratch_folder':target.scratch_root})


def all_state(store):
    result = state(store)
    with store.transaction() as db:
        result['files'] = tuple(tuple(r) for r in db.execute('SELECT * FROM ingestion_files ORDER BY 1'))
        result['ai'] = tuple(tuple(r) for r in db.execute('SELECT * FROM ai_insight_generations ORDER BY 1'))
    return result


def artifact(configured):
    store, settings, historical = configured
    with SQLiteWorker(store, settings) as worker:
        return b.create_backup(worker, store.root.parent/'backups', historical=historical)


@pytest.mark.parametrize('native', ['absent','completed','pending'])
def test_roundtrip_preserves_every_table_and_identity(configured, context, frozen, native):
    store, settings, historical = configured
    if native != 'absent':
        append_run(context, frozen, native=True, pending=native == 'pending')
    run = ids(context[0])[0]
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET status='COMPLETED' WHERE status='ANALYTICS_READY'")
        db.execute("INSERT INTO ai_insight_generations(generation_id,ingestion_run_id,request_key,filter_hash,evidence_hash,generation_no,status,evidence_snapshot,model_id,prompt_version,schema_version,created_at,started_at,lease_expires_at) VALUES (?,?,?,?,?,1,'PENDING','{}','offline','v1','v1',?,?,?)",
            (str(uuid4()),run,*['1'*64]*3,'2026-01-01T00:00:00.000000Z','2026-01-01T00:00:00.000000Z','2026-01-01T00:10:00.000000Z'))
    before = all_state(store)
    archives = {p.name:b._sha(p) for p in settings.archive_folder.iterdir()}
    art = artifact(configured)
    assert art.checkpoints_verified == (1 if native == 'absent' else 2)
    target, ts = target_for(store, settings)
    b.restore_backup(art.directory,target,ts,historical=historical)
    assert all_state(target) == before == all_state(replace(store,journal_mode='WAL'))
    assert {p.name:b._sha(p) for p in settings.archive_folder.iterdir()} == archives
    assert all(before[name] for name in ('customers','products','suppliers','plants','warehouses',
        'carriers','vehicles','orders','order_lines','production_records','inventory_fulfillment','shipments','ai'))
    with pytest.raises(Exception,match='existing'):
        b.restore_backup(art.directory,target,ts,historical=historical)


@pytest.mark.parametrize('damage', ['unknown','malformed','forged','settings','dq','accepted','business','archive'])
def test_corruption_refuses_backup_and_cleans_owned_directory(configured, damage):
    store, settings, _ = configured
    if damage == 'archive':
        next(settings.archive_folder.iterdir()).write_bytes(b'bad')
    else:
        with store.transaction(write=True) as db:
            if damage in ('unknown','malformed','forged'):
                # Deliberate malformed test data only, never production.
                db.execute('PRAGMA ignore_check_constraints=ON')
                value = 'garbage' if damage == 'malformed' else 'm4-v2:'+('0'*64 if damage == 'unknown' else b.historical_v1.LOGIC_SHA256)+':'+'0'*64
                db.execute('UPDATE etl_checkpoints SET transformation_version=?',(value,))
            elif damage in ('settings','accepted'):
                db.execute('UPDATE etl_checkpoints SET '+('settings_sha256' if damage == 'settings' else 'accepted_sha256')+'=?',('0'*64,))
            elif damage == 'dq': db.execute("UPDATE data_quality_events SET message='changed'")
            else: db.execute('DELETE FROM shipments WHERE shipment_id=(SELECT min(shipment_id) FROM shipments)')
    with pytest.raises(Exception): artifact(configured)
    assert list((store.root.parent/'backups').iterdir()) == []


@pytest.mark.parametrize('failure',['missing_config','missing_python','timeout','exit','source','runtime','missing','extra','duplicate','partial'])
def test_historical_failures_fail_closed(configured, monkeypatch, failure):
    store, settings, historical = configured
    if failure == 'missing_config': configured = store, settings, None
    elif failure == 'missing_python': configured = store,settings,replace(historical,python_executable=store.root/'missing')
    elif failure == 'source':
        p=historical.source_root/'src/supply_chain_analytics/sqlite_ops/backup.py'; p.write_bytes(p.read_bytes()+b'\n# changed\n')
    else:
        original=b.historical_v1.subprocess.run
        def altered(*args,**kwargs):
            if failure == 'timeout': raise subprocess.TimeoutExpired('historical',180)
            if failure in ('exit','runtime'): return subprocess.CompletedProcess([],1,'Historical runtime differs','')
            response=original(*args,**kwargs)
            data=json.loads(response.stdout)
            if failure=='missing': data['verified_run_ids']=[]
            elif failure=='extra': data['verified_run_ids'].append(str(uuid4()))
            elif failure=='duplicate': data['verified_run_ids']*=2
            else: data['selected_run_audit']=False
            return subprocess.CompletedProcess([],0,json.dumps(data),'')
        monkeypatch.setattr(b.historical_v1.subprocess,'run',altered)
    with pytest.raises(Exception): artifact(configured)
    assert not list((store.root.parent/'backups').iterdir())


@pytest.mark.parametrize('failure',['count','postcopy','copy'])
def test_restore_rejection_and_postcopy_cleanup(configured, monkeypatch, failure):
    store,settings,historical=configured
    art=artifact(configured)
    target,ts=target_for(store,settings)
    if failure=='count':
        p=art.directory/'manifest.json'; data=json.loads(p.read_text()); data['checkpoints_verified']+=1; p.write_text(json.dumps(data))
    elif failure=='copy':
        def fail(*a,**k): raise TimeoutError('injected copy failure')
        monkeypatch.setattr(b,'_copy_snapshot',fail)
    else:
        original=b.audit_recovery
        def audit(s,*a,**k):
            if s.path == target.path: raise ValueError('injected restored audit failure')
            return original(s,*a,**k)
        monkeypatch.setattr(b,'audit_recovery',audit)
    with pytest.raises(Exception): b.restore_backup(art.directory,target,ts,historical=historical)
    assert not target.path.exists()
    assert not target.root.exists() or not list(target.root.iterdir())
    assert (art.directory/'manifest.json').is_file()


def test_native_rejects_previous_digest_and_historical_worker(configured, context, frozen):
    store, settings, historical = configured
    old=ids(context[0])[0]
    run=append_run(context,frozen,native=True)
    with SQLiteWorker(store,settings) as worker:
        with pytest.raises(ETLRecoveryError): worker.process(UUID(old))
    store=replace(store,journal_mode='WAL')
    with store.transaction(write=True) as db:
        identity,mask=db.execute('SELECT transformation_version,invalid_mask_order FROM etl_checkpoints WHERE ingestion_run_id=?',(run,)).fetchone()
        assert identity == transformation_version_native(UUID(run),json.loads(mask))
        assert identity.split(':')[1] != 'ac86769df39db2d10781f93fe481794557809b96360bd1f9ec4439c42a10f062'
        db.execute('UPDATE etl_checkpoints SET transformation_version=? WHERE ingestion_run_id=?',
            (identity.replace(identity.split(':')[1],'ac86769df39db2d10781f93fe481794557809b96360bd1f9ec4439c42a10f062'),run))
    with pytest.raises(ETLRecoveryError): artifact(configured)


def test_bounded_batch_boundary_above_128(configured, monkeypatch):
    # Boundary-only fixture: no simulated response is accepted as ETL proof.
    store,settings,historical=configured
    calls=[]
    def selected(*args,selected_run_ids,**kwargs):
        calls.append(selected_run_ids)
        return dict(verified_run_ids=selected_run_ids,selected_run_audit=True,
            full_recovery_audit=False,profile=b.historical_v1.profile()['format'],archives_verified=1)
    monkeypatch.setattr(b.historical_v1,'audit_selected_runs',selected)
    with store.transaction(write=True) as db:
        original=dict(db.execute('SELECT * FROM etl_checkpoints').fetchone())
        for _ in range(128):
            run=str(uuid4())
            db.execute("INSERT INTO ingestion_runs(ingestion_run_id,file_id,source_type,source_identifier,original_filename,status) SELECT ?,file_id,source_type,?,original_filename,status FROM ingestion_runs LIMIT 1",(run,run))
            values={**original,'ingestion_run_id':run}
            db.execute('INSERT INTO etl_checkpoints('+','.join(values)+') VALUES ('+','.join('?' for _ in values)+')',tuple(values.values()))
    assert b.audit_recovery(store,settings,historical=historical)==(1,129)
    assert list(map(len,calls))==[128,1]
    assert len({v for batch in calls for v in batch})==129


@pytest.mark.parametrize('operation', ['backup', 'restore'])
def test_scoped_policy_reaches_backup_and_both_restore_audits(configured, context, frozen, monkeypatch, operation):
    store, settings, historical = configured
    append_run(context, frozen, native=True)
    observed = []
    original = b.historical_v1.subprocess.run
    def dispatch(*args, **kwargs):
        if args[0][-1] == str(Path(b.historical_v1.__file__).resolve()):
            request = json.loads(kwargs['input'])
            observed.append((request['max_source_rows'], kwargs['timeout'], request['database']))
        return original(*args, **kwargs)
    monkeypatch.setattr(b.historical_v1.subprocess, 'run', dispatch)
    # With 15 actual historical rows, a limit of 14 must reject before ETL.
    if operation == 'backup':
        with b.historical_v1.historical_audit_policy(max_source_rows=14, subprocess_timeout=300):
            with pytest.raises(b.historical_v1.HistoricalRecoveryError, match='source-row limit'):
                artifact(configured)
        assert not list((store.root.parent/'backups').iterdir())
        assert [(r, t) for r, t, _ in observed] == [(14, 300)]
        observed.clear()
    with b.historical_v1.historical_audit_policy(max_source_rows=15, subprocess_timeout=300):
        art = artifact(configured)
        assert art.checkpoints_verified == 2
        target, ts = target_for(store, settings)
        if operation == 'restore':
            with b.historical_v1.historical_audit_policy(max_source_rows=14):
                with pytest.raises(b.historical_v1.HistoricalRecoveryError, match='source-row limit'):
                    b.restore_backup(art.directory, target, ts, historical=historical)
            assert not target.path.exists()
            assert [(r, t) for r, t, _ in observed] == [(15, 300), (14, 300)]
            observed[:] = observed[:1]
        b.restore_backup(art.directory, target, ts, historical=historical)
    assert [(r, t) for r, t, _ in observed] == [(15, 300)] * 3
    # One child for backup, one pre-copy restore audit, one restored-target audit.
    assert observed[0][2] == observed[1][2] == str(art.directory/'database/snapshot.sqlite')
    assert observed[2][2] == str(target.path)
    assert all_state(target) == all_state(replace(store, journal_mode='WAL'))


from tests.sqlite_storage.test_processing import context as native_context, register


def test_native_only_backup_restore_unaffected_by_historical_scope(native_context, monkeypatch):
    store, settings = native_context
    run = register(native_context)
    (settings.archive_folder / f'{run}.csv').chmod(0o600)
    def forbidden(*args, **kwargs):
        pytest.fail('Native-only backup must not invoke historical subprocess')
    monkeypatch.setattr(b.historical_v1.subprocess, 'run', forbidden)
    with b.historical_v1.historical_audit_policy(max_source_rows=1, subprocess_timeout=.1):
        with SQLiteWorker(store, settings) as worker:
            worker.process(run)
            art = b.create_backup(worker, store.root.parent/'native-backups')
        target, ts = target_for(store, settings)
        b.restore_backup(art.directory, target, ts)
    assert art.checkpoints_verified == 1
    assert all_state(target) == all_state(replace(store, journal_mode='WAL'))
