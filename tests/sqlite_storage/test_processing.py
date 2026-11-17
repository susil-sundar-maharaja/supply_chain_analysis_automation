"""S5-C processing on tiny handcrafted fixtures and private disposable SQLite."""
from dataclasses import replace
import csv
import hashlib
from pathlib import Path
import socket
from uuid import uuid4

import pandas as pd
import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database.sqlite_storage import initialize_database
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
from supply_chain_analytics.etl.checkpoint import accepted_digest, expected_evidence_digest
from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError, ETLTechnicalError
from supply_chain_analytics.etl.pipeline import ETLPipeline, _ReadOnlyReplayRepository
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.etl import spool
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.loading.models import LoadContractError, LoadConflictError
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor, SQLiteBusinessLoader
from supply_chain_analytics.sqlite_ops import processing
from tests.sqlite_fixture_rows import fixture_rows


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('S5-C prohibits PostgreSQL/network access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def context(tmp_path):
    tmp_path.chmod(0o700)
    root, scratch = tmp_path/'permanent', tmp_path/'scratch'
    store = SQLiteOperationalStore(root/'business.sqlite', root, scratch)
    initialize_database(store.path, root=root, scratch_root=scratch)
    archive = tmp_path/'archive'
    archive.mkdir(mode=0o700)
    settings = Settings(_env_file=None, DATABASE_URL=None, archive_folder=archive,
        input_folder=tmp_path/'inbox', rejected_folder=tmp_path/'rejected', log_folder=tmp_path/'logs',
        # Keep quote folders private too, so a watcher started from this
        # fixture never sweeps the real data/quotes folders.
        quote_input_folder=tmp_path/'quotes'/'inbox', quote_archive_folder=tmp_path/'quotes'/'archive',
        quote_rejected_folder=tmp_path/'quotes'/'rejected',
        etl_scratch_folder=scratch, etl_source_chunk_rows=5000,
        etl_max_quarantine_ratio=.1, automatic_ai_generation=False)
    return store, settings


def register(context, rows=None):
    store, settings = context
    run_id, file_id = uuid4(), uuid4()
    name = f'{run_id}.csv'
    path = settings.archive_folder/name
    with path.open('x',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=CANONICAL_COLUMNS,lineterminator='\n')
        writer.writeheader()
        writer.writerows(fixture_rows() if rows is None else rows)
    repo = SQLiteIngestionRepository(store)
    repo.create_run(run_id=run_id,source_identifier=str(run_id),original_filename=name)
    repo.attach_canonical_file(run_id=run_id,file_id=file_id,original_filename=name,archived_path=name,
        checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),file_size_bytes=path.stat().st_size)
    return run_id


def state(store):
    with store.transaction() as db:
        return {name: tuple(tuple(row) for row in db.execute(f'SELECT * FROM {name} ORDER BY 1'))
            for name in [*(spec.name for spec in DATABASE_SPECS),'ingestion_runs','etl_checkpoints',
                         'data_quality_events','quarantined_records']}


def unique_rows(count):
    base = dict(fixture_rows()[0])
    rows = []
    for offset in range(count):
        row = dict(base)
        serial = 8800001+offset
        row.update(order_id=f'ORD{serial}',order_line_id=f'ORD{serial}-01',
                   shipment_id=f'SHP{serial}',production_order_id=f'PROD{serial}')
        rows.append(row)
    return rows


def test_multiple_internal_batches_cross_batch_duplicates_and_all_twelve_tables(context, monkeypatch):
    store, settings = context
    rows = unique_rows(140)
    rows.append(dict(rows[0]))
    rows.append({**rows[1], 'customer_name':'  '+rows[1]['customer_name']+'  '})
    rows.append({**rows[2], 'order_id':'', 'order_line_id':'ORD8999999-01',
                 'shipment_id':'SHP8999999', 'production_order_id':'PROD8999999'})
    run_id = register(context,rows)
    observed = []
    original = spool.ScratchWorkspace.append_chunk
    def append(self, raw, normalized):
        observed.append((len(raw),int(raw.index[0]),int(raw.index[-1])))
        return original(self,raw,normalized)
    monkeypatch.setattr(spool.ScratchWorkspace,'append_chunk',append)
    # These APIs would materialize whole results. The bounded production path
    # must not invoke them. Frame-local operations remain available to pandas.
    monkeypatch.setattr(processing.ETLPipeline,'run',lambda *a,**kw: pytest.fail('Legacy full-frame ETL called'))
    monkeypatch.setattr(pd,'concat',lambda *a,**kw: pytest.fail('Full-frame concatenation called'))
    result = SQLiteBatchProcessor(store,settings).process(run_id)
    assert observed == [(128,2,129),(15,130,144)]
    assert result.reconciliation.source_rows == 143
    assert (result.reconciliation.accepted_rows,result.reconciliation.quarantined_rows,
            result.reconciliation.removed_duplicate_rows) == (140,1,2)
    assert len(result.tables)==12 and not result.replay
    with store.transaction() as db:
        assert db.execute('SELECT status FROM ingestion_runs').fetchone()[0]=='ANALYTICS_READY'
        for spec in DATABASE_SPECS:
            expected = 1 if spec.master else 140
            assert db.execute(f'SELECT count(*) FROM {spec.name}').fetchone()[0]==expected
            column = 'first_seen_run_id' if spec.master else 'ingestion_run_id'
            assert {row[0] for row in db.execute(f'SELECT DISTINCT {column} FROM {spec.name}')} == {str(run_id)}
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute("SELECT name FROM sqlite_schema WHERE name='prototype_runs'").fetchall()==[]
    assert not list(store.scratch_root.iterdir())


@pytest.mark.parametrize('chunk_rows',[2,7,5000])
def test_data_quality_matches_legacy_oracle_and_preserves_durable_checkpoint(context,chunk_rows):
    store, settings = context
    settings = settings.model_copy(update={'etl_source_chunk_rows':chunk_rows})
    run_id = register((store,settings))
    repo = SQLiteETLRepository(store)
    source = repo.load_input(run_id)
    legacy = ETLPipeline(settings,_ReadOnlyReplayRepository(source)).run(run_id)
    prepared = BatchETLPipeline(settings,repo).prepare(run_id)
    try:
        before = state(store)
        assert prepared.checkpoint.accepted_sha256==accepted_digest(legacy.accepted_dataframe)
        assert prepared.checkpoint.dq_sha256==expected_evidence_digest(legacy)
        expected_checkpoint = before['etl_checkpoints']
    finally:
        prepared.workspace.discard_owned()
    result = SQLiteBatchProcessor(store,settings).process(run_id)
    after = state(store)
    assert after['etl_checkpoints']==expected_checkpoint
    assert after['data_quality_events']==before['data_quality_events']
    assert after['quarantined_records']==before['quarantined_records']
    assert result.checkpoint.accepted_sha256==legacy.checkpoint.accepted_sha256
    assert result.reconciliation.correction_count==legacy.reconciliation.correction_count


def test_m4_commit_is_visible_before_m5_and_replay_is_exact_no_op(context,monkeypatch):
    store,settings=context
    run_id=register(context)
    observed=[]
    original=SQLiteBusinessLoader.load
    def load(self,handoff):
        with replace(store).transaction() as db:
            observed.append(db.execute('SELECT status FROM ingestion_runs').fetchone()[0])
            assert db.execute('SELECT count(*) FROM etl_checkpoints').fetchone()[0]==1
        return original(self,handoff)
    monkeypatch.setattr(SQLiteBusinessLoader,'load',load)
    first=SQLiteBatchProcessor(store,settings).process(run_id)
    before=state(store)
    for _ in range(2):
        result=SQLiteBatchProcessor(replace(store),settings).process(run_id)
        assert result.replay and result.checkpoint==first.checkpoint
        assert all(item.inserted==item.updated==0 for item in result.tables)
        assert state(store)==before
    assert observed==['TRANSFORMING','ANALYTICS_READY','ANALYTICS_READY']


@pytest.mark.parametrize('failure',['merge','final_status','archive'])
def test_m5_failure_rolls_back_all_tables_and_status_but_preserves_m4(context,monkeypatch,failure):
    store,settings=context
    run_id=register(context)
    processor=SQLiteBatchProcessor(store,settings)
    if failure in {'merge','archive'}:
        original=processing._merge
        def merge(db,spec):
            original(db,spec)
            if spec.name=='orders':
                if failure=='archive':
                    (settings.archive_folder/f'{run_id}.csv').write_bytes(b'tampered test archive')
                else:
                    raise RuntimeError('injected partial M5 failure')
        monkeypatch.setattr(processing,'_merge',merge)
    else:
        original=processing.update_run
        def update(db,run,values):
            if values['status']=='ANALYTICS_READY':
                raise RuntimeError('injected final status failure')
            return original(db,run,values)
        monkeypatch.setattr(processing,'update_run',update)
    with pytest.raises((RuntimeError,ValueError)):
        processor.process(run_id)
    before=state(store)
    assert len(before['etl_checkpoints'])==1
    assert len(before['quarantined_records'])==1 and before['data_quality_events']
    assert all(not before[spec.name] for spec in DATABASE_SPECS)
    assert SQLiteIngestionRepository(store).get_run(run_id).status=='TRANSFORMING'
    if failure!='archive':
        monkeypatch.undo()
        result=SQLiteBatchProcessor(store,settings).process(run_id)
        assert not result.replay
        assert state(store)['etl_checkpoints']==before['etl_checkpoints']
        assert state(store)['data_quality_events']==before['data_quality_events']


def test_business_loader_requires_durable_m4_checkpoint(context):
    store,settings=context
    run_id=register(context)
    repo=SQLiteETLRepository(store)
    source=repo.load_input(run_id)
    handoff=BatchETLPipeline(settings,repo)._build(source,settings.archive_folder/source.archived_path,process_mask_order())
    before=state(store)
    try:
        with pytest.raises(ETLRecoveryError,match='checkpoint is missing'):
            SQLiteBusinessLoader(store,settings).load(handoff)
        assert state(store)==before
    finally:
        handoff.workspace.discard_owned()


def test_rejected_batch_never_loads_business_records(context):
    store,settings=context
    run_id=register(context)
    settings=settings.model_copy(update={'etl_max_quarantine_ratio':0.0})
    result=SQLiteBatchProcessor(store,settings).process(run_id)
    assert result.batch_status==BatchStatus.REJECTED and not result.tables
    assert SQLiteIngestionRepository(store).get_run(run_id).status=='REJECTED'
    assert all(not state(store)[spec.name] for spec in DATABASE_SPECS)


def test_replay_detects_missing_fact_and_settings_change(context):
    store,settings=context
    run_id=register(context)
    SQLiteBatchProcessor(store,settings).process(run_id)
    with store.transaction(write=True) as db:
        db.execute('DELETE FROM shipments WHERE shipment_id=(SELECT min(shipment_id) FROM shipments)')
    before=state(store)
    with pytest.raises(LoadContractError,match='no longer matches'):
        SQLiteBatchProcessor(store,settings).process(run_id)
    assert state(store)==before
    with pytest.raises(ETLRecoveryError,match='settings identity'):
        SQLiteBatchProcessor(store,settings.model_copy(update={'etl_max_quarantine_ratio':.2})).process(run_id)
    assert state(store)==before


def test_m5_conflicting_existing_business_value_rejects_whole_run(context):
    store,settings=context
    first=register(context)
    SQLiteBatchProcessor(store,settings).process(first)
    rows=[dict(row) for row in fixture_rows()]
    for row in rows:
        row['customer_name']='Conflicting master'
    second=register(context,rows)
    before_business={spec.name:state(store)[spec.name] for spec in DATABASE_SPECS}
    with pytest.raises(LoadConflictError):
        SQLiteBatchProcessor(store,settings).process(second)
    assert {spec.name:state(store)[spec.name] for spec in DATABASE_SPECS}==before_business
    assert SQLiteIngestionRepository(store).get_run(second).status=='TRANSFORMING'


def test_file_backed_sorting_and_security_mode_guard(context):
    store,settings=context
    run_id=register(context)
    repo=SQLiteETLRepository(store)
    handoff=BatchETLPipeline(settings,repo).prepare(run_id)
    try:
        with handoff.workspace.dq_session() as db:
            assert db.execute('PRAGMA temp_store').fetchone()[0]==1
            assert db.execute('PRAGMA cache_size').fetchone()[0]==-2048
            assert db.execute('PRAGMA mmap_size').fetchone()[0]==0
            assert any('dq_peer_order' in detail for *_,detail in db.execute('EXPLAIN QUERY PLAN SELECT value FROM dq_peers INDEXED BY dq_peer_order ORDER BY rule,group_a,group_b,value,source_row_number'))
        handoff.workspace._connection.execute('PRAGMA temp_store=MEMORY')
        with pytest.raises(ETLTechnicalError,match='temp store changed'):
            with handoff.workspace.dq_session():
                pass
        handoff.workspace._connection.execute('PRAGMA temp_store=FILE')
    finally:
        handoff.workspace.discard_owned()


def test_global_iqr_uses_all_peer_rows_across_small_batches(context):
    store,settings=context
    rows=unique_rows(61)
    for index,row in enumerate(rows):
        row['freight_cost']=f'{30+index%10/100:.2f}'
    rows[-1]['freight_cost']='999.99'
    settings=settings.model_copy(update={'etl_source_chunk_rows':17})
    run_id=register((store,settings),rows)
    repo=SQLiteETLRepository(store)
    legacy=ETLPipeline(settings,_ReadOnlyReplayRepository(repo.load_input(run_id))).run(run_id)
    assert legacy.reconciliation.outlier_flag_count>0
    result=SQLiteBatchProcessor(store,settings).process(run_id)
    assert result.reconciliation.accepted_rows==61
    assert result.reconciliation.outlier_flag_count==legacy.reconciliation.outlier_flag_count
    assert result.checkpoint.dq_sha256==legacy.checkpoint.dq_sha256
    assert result.checkpoint.accepted_sha256==legacy.checkpoint.accepted_sha256


def test_cross_run_master_enrichment_preserves_immutable_facts_and_replay(context):
    store,settings=context
    first_rows=unique_rows(3)
    for row in first_rows:
        row['customer_name']=''
    first=register(context,first_rows)
    SQLiteBatchProcessor(store,settings).process(first)
    second_rows=unique_rows(3)
    for offset,row in enumerate(second_rows):
        serial=8900001+offset
        row.update(order_id=f'ORD{serial}',order_line_id=f'ORD{serial}-01',
                   shipment_id=f'SHP{serial}',production_order_id=f'PROD{serial}',customer_name='Recovered Customer')
    second=register(context,second_rows)
    result=SQLiteBatchProcessor(store,settings).process(second)
    assert next(item for item in result.tables if item.table_name=='customers').updated==1
    with store.transaction() as db:
        row=db.execute('SELECT customer_name,first_seen_run_id,last_seen_run_id FROM customers').fetchone()
        assert tuple(row)==('Recovered Customer',str(first),str(second))
        assert db.execute('SELECT count(*) FROM order_lines WHERE ingestion_run_id=?',(str(first),)).fetchone()[0]==3
    before=state(store)
    assert SQLiteBatchProcessor(store,settings).process(first).replay
    assert state(store)==before


@pytest.mark.parametrize('value',[0,5001,True,1.5])
def test_invalid_batch_settings_fail_before_processing(context,value):
    store,settings=context
    with pytest.raises(ValueError,match='chunk size'):
        SQLiteBatchProcessor(store,settings.model_copy(update={'etl_source_chunk_rows':value}))


def test_processor_refuses_legacy_and_incompatible_checkpoints_without_overwrite(context):
    store,settings=context
    run_id=register(context)
    repo=SQLiteETLRepository(store)
    ETLPipeline(settings,repo).run(run_id)
    before=state(store)
    with pytest.raises(ETLRecoveryError,match='v2 M4 checkpoint'):
        SQLiteBatchProcessor(store,settings).process(run_id)
    assert state(store)==before
    # A separate v2 run tests a no-longer-compatible logic identity. Its native
    # metadata must remain intact rather than being rewritten to current code.
    rows=unique_rows(2)
    second=register(context,rows)
    handoff=BatchETLPipeline(settings,repo).prepare(second)
    handoff.workspace.discard_owned()
    with store.transaction(write=True) as db:
        parts=handoff.checkpoint.transformation_version.split(':')
        parts[1]='0'*64
        db.execute('UPDATE etl_checkpoints SET transformation_version=? WHERE ingestion_run_id=?',
                   (':'.join(parts),str(second)))
    before=state(store)
    with pytest.raises(ETLRecoveryError,match='logic identity'):
        SQLiteBatchProcessor(store,settings).process(second)
    assert state(store)==before


def test_oversized_logical_record_stops_before_m4_writes(context):
    store,settings=context
    rows=unique_rows(1)
    rows[0]['delay_reason']='x'*(64*1024)
    run_id=register(context,rows)
    before=state(store)
    with pytest.raises(ETLTechnicalError) as caught:
        SQLiteBatchProcessor(store,settings).process(run_id)
    assert caught.value.code=='CSV_RECORD_TOO_LARGE'
    assert state(store)==before
    assert not store.scratch_root.exists()


def test_checkpoint_hash_reader_does_not_buffer_pages_of_large_payloads(context,monkeypatch):
    from contextlib import contextmanager
    store,settings=context
    run_id=register(context)
    handoff=BatchETLPipeline(settings,SQLiteETLRepository(store)).prepare(run_id)
    original=handoff.workspace.dq_session
    class Cursor:
        def __init__(self,cursor):
            self.cursor=cursor
        def __iter__(self):
            return iter(self.cursor)
        def fetchmany(self,*args):
            pytest.fail('Checkpoint reader buffered multiple potentially 4-MiB payloads')
    class Connection:
        def __init__(self,db):
            self.db=db
        def execute(self,*args):
            return Cursor(self.db.execute(*args))
    @contextmanager
    def session(**kwargs):
        with original(**kwargs) as db:
            yield Connection(db)
    try:
        monkeypatch.setattr(handoff.workspace,'dq_session',session)
        rows=list(handoff.workspace.iter_checkpoint_bytes('event'))
        assert len(rows)==handoff.checkpoint.dq_event_count>0
        assert rows==sorted(rows)
    finally:
        monkeypatch.setattr(handoff.workspace,'dq_session',original)
        handoff.workspace.discard_owned()
