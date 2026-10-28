"""Persistent dashboard integration; tiny private fixtures, no PostgreSQL/network."""
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from streamlit.testing.v1 import AppTest

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.app import NAVIGATION, PAGES_DIR
from supply_chain_analytics.dashboard import sqlite_backend as backend
from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
from supply_chain_analytics.kpi import AnalyticsFilters, BreakdownDimension, TrendInterval
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from tests.sqlite_storage.test_kpi import tmp_path, context, permanent, kpi_database, offline
from tests.sqlite_storage.test_processing import register


@pytest.fixture(autouse=True)
def no_postgres(monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail('SQLite dashboard attempted PostgreSQL access')
    monkeypatch.setattr(queries, 'create_database_engine', forbidden)
    monkeypatch.setattr(queries, 'database_connection', forbidden)
    monkeypatch.delenv('SCA_DASHBOARD_BACKEND', raising=False)


def select_store(monkeypatch, store):
    monkeypatch.setenv('SCA_DASHBOARD_BACKEND', 'sqlite')
    for name, value in [('PATH',store.path),('ROOT',store.root),('SCRATCH_ROOT',store.scratch_root),
                        ('JOURNAL_MODE',store.journal_mode)]:
        monkeypatch.setenv('SCA_DASHBOARD_SQLITE_'+name, str(value))


@pytest.mark.parametrize('page,extra', [
    ('Executive Overview',{}), ('Manufacturing',{'plants':(('PL1','PL1'),)}),
    ('Inventory',{'warehouses':(('W1','W1'),)}),
    ('Delivery & Freight',{'carriers':(('CAR1','Carrier'),)}), ('Customer & Product',{}),
])
def test_filter_options(permanent, page, extra):
    with backend.dashboard_snapshot(permanent[0]):
        assert queries.get_filter_options(page) == {
            'customers':(('C1','Customer'),), 'categories':('Category',), **extra}
        assert queries.get_customer_options() == (('C1','Customer'),)
        assert queries.get_product_category_options() == ('Category',)
        assert queries.get_plant_options() == (('PL1','PL1'),)
        assert queries.get_warehouse_options() == (('W1','W1'),)
        assert queries.get_carrier_options() == (('CAR1','Carrier'),)


@pytest.mark.parametrize('filters', [AnalyticsFilters(),
    AnalyticsFilters(customer_ids=('missing',)),
    AnalyticsFilters(customer_ids=("C1') OR 1=1 --",)),
    AnalyticsFilters(start_date=date(2026,1,5),end_date=date(2026,1,5)),
])
def test_kpi_filter_comparison_trend_breakdown_contracts(permanent, filters):
    store = permanent[0]
    service = SQLiteKPIService(store)
    expected = service.get_executive_kpis(filters)
    with backend.dashboard_snapshot(store):
        assert queries.get_executive_kpis(filters) == expected
        assert len(expected.results) == 20
        for name in ('get_manufacturing_kpis','get_inventory_kpis','get_delivery_freight_kpis',
                     'get_stockout_by_warehouse','get_freight_by_carrier'):
            assert getattr(queries,name)(filters) == getattr(service,name)(filters)
        for interval in TrendInterval:
            for name in ('get_otif_trend','get_production_trend'):
                assert getattr(queries,name)(filters,interval) == getattr(service,name)(filters,interval)
        assert queries.get_kpi_breakdown('otif_pct',BreakdownDimension.CUSTOMER,filters) == service.get_kpi_breakdown('otif_pct',BreakdownDimension.CUSTOMER,filters)


def test_empty_states(context):
    with backend.dashboard_snapshot(context[0]):
        assert queries.get_run_freshness() == {'latest':None,'last_successful':None,'stale':False}
        assert queries.get_run_history() == ()
        assert queries.get_filter_options('Manufacturing') == {'customers':(),'categories':(),'plants':()}
        assert queries.get_otif_trend(AnalyticsFilters(),TrendInterval.WEEK) == ()
        assert len(queries.get_executive_kpis(AnalyticsFilters()).results) == 20
        for name in ('get_dq_events_by_severity','get_dq_events_by_rule','get_recent_dq_events','get_quarantines_by_reason'):
            assert getattr(queries,name)(uuid4()) == ()


def test_processor_evidence_history_and_reopen(context):
    store, settings = context
    run = register(context)
    for path in settings.archive_folder.iterdir(): path.chmod(0o600)
    with SQLiteWorker(store,settings) as worker:
        worker.process(run)
        with backend.dashboard_snapshot(worker.store):
            freshness = queries.get_run_freshness()
            assert freshness['last_successful']['ingestion_run_id'] == run
            assert not freshness['stale']
            assert isinstance(freshness['latest']['received_at'],datetime)
            history = queries.get_run_history()
            assert len(history) == 1 and history[0]['ingestion_run_id'] == run
            assert not {'failure_message','source_identifier','archived_path'} & history[0].keys()
            events = queries.get_recent_dq_events(run,999)
            assert events and len(events) <= 500
            assert not {'message','before_value','after_value','raw_record'} & events[0].keys()
            assert sum(row['event_count'] for row in queries.get_dq_events_by_severity(run)) >= len(events)
            assert queries.get_dq_events_by_rule(run)
            assert queries.get_quarantines_by_reason(run)
            before = queries.get_executive_kpis(AnalyticsFilters())
    reopened = replace(store,journal_mode='WAL')
    with backend.dashboard_snapshot(reopened):
        assert queries.get_executive_kpis(AnalyticsFilters()) == before
        assert queries.get_run_history() == history


def test_shared_snapshot_and_next_render_sees_committed_writes(permanent):
    store, settings, _ = permanent
    with SQLiteWorker(store,settings) as worker:
        with backend.dashboard_snapshot(worker.store):
            before = queries.get_executive_kpis(AnalyticsFilters())
            options = queries.get_customer_options()
            latest = queries.get_run_freshness()
            with worker.store.transaction(write=True) as db:
                db.execute('UPDATE shipments SET freight_cost=freight_cost+100')
                db.execute("UPDATE customers SET customer_name='Updated'")
                db.execute("UPDATE ingestion_runs SET status='COMPLETED'")
            assert queries.get_executive_kpis(AnalyticsFilters()) == before
            assert queries.get_customer_options() == options
            assert queries.get_run_freshness() == latest
        with backend.dashboard_snapshot(worker.store):
            after = queries.get_executive_kpis(AnalyticsFilters())
            assert after != before
            assert queries.get_customer_options() == (('C1','Updated'),)
            assert queries.get_run_freshness()['last_successful'] is not None
        assert backend._active.get() is None


def test_freshness_ties_and_failed_run(context):
    store, _ = context
    repo = SQLiteIngestionRepository(store)
    ids = [UUID(int=i) for i in range(1,4)]
    for run in ids:
        repo.create_run(run_id=run,source_identifier=str(run),original_filename='unit.csv')
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET received_at='2026-01-01T00:00:00.000000Z'")
        db.execute("UPDATE ingestion_runs SET status='ANALYTICS_READY' WHERE ingestion_run_id IN (?,?)",tuple(map(str,ids[:2])))
        db.execute("UPDATE ingestion_runs SET status='FAILED' WHERE ingestion_run_id=?",(str(ids[2]),))
    with backend.dashboard_snapshot(store):
        result = queries.get_run_freshness()
        assert result['latest']['ingestion_run_id'] == ids[2]
        assert result['last_successful']['ingestion_run_id'] == ids[1]
        assert result['last_successful']['completed_at'] is None
        assert result['stale']
        assert len(queries.get_run_history(limit=1)) == 1
        assert [row['ingestion_run_id'] for row in queries.get_run_history()] == ids[::-1]


def test_fail_closed_and_cleanup(context,monkeypatch):
    store = context[0]
    with pytest.raises(RuntimeError):
        with backend.dashboard_snapshot(store):
            with pytest.raises(RuntimeError): queries.get_engine()
            raise RuntimeError('interrupt render')
    assert backend._active.get() is None
    missing = replace(store,path=store.root/'missing.sqlite')
    with pytest.raises(SQLiteStorageError):
        with backend.dashboard_snapshot(missing): pass
    assert not missing.path.exists()
    with store.transaction(write=True) as db: db.execute('PRAGMA user_version=99')
    select_store(monkeypatch,store)
    with pytest.raises(SQLiteStorageError): queries.get_run_history()


def test_selection_is_explicit_and_no_cross_backend_cache(context,monkeypatch):
    assert not backend.sqlite_selected()
    with backend.dashboard_snapshot() as snapshot: assert snapshot is None
    select_store(monkeypatch,context[0])
    assert queries.get_run_history() == ()
    with context[0].transaction(write=True) as db:
        db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','new.csv','RECEIVED')",(str(uuid4()),))
    assert len(queries.get_run_history()) == 1
    monkeypatch.setenv('SCA_DASHBOARD_BACKEND','typo')
    with pytest.raises(ValueError): queries.get_run_history()
    monkeypatch.setenv('SCA_DASHBOARD_BACKEND','sqlite')
    monkeypatch.delenv('SCA_DASHBOARD_SQLITE_PATH')
    with pytest.raises(ValueError): queries.get_run_history()


def test_all_eight_real_streamlit_pages_filters_and_refresh(permanent,monkeypatch):
    store = permanent[0]
    select_store(monkeypatch,store)
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    assert not app.exception
    assert app.title[0].value == "Executive Overview"
    assert not app.error
    assert app.dataframe
    app.multiselect(key='filter_customers').select('C1')
    app.button(key='apply_filters').click().run()
    assert not app.exception
    assert app.session_state['filter_context']['customer_ids'] == ('C1',)
    app.button(key='reset_filters').click().run()
    assert not app.exception
    assert app.session_state['filter_context']['customer_ids'] == ()
    for title, filename, _ in NAVIGATION[1:]:
        app.switch_page('pages/'+filename).run()
        assert not app.exception, title
        assert not app.error, title
        if filename == 'ai_insights.py':
            assert any('not yet available' in item.value for item in app.info)
            assert not app.button
    assert backend._active.get() is None


def test_missing_storage_ui_sanitizes_configuration(context,monkeypatch):
    select_store(monkeypatch,replace(context[0],path=context[0].root/'missing-private.sqlite'))
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    assert not app.exception and app.error
    assert 'missing-private' not in app.error[0].value
    assert not (context[0].root/'missing-private.sqlite').exists()


def test_new_processed_data_updates_existing_streamlit_session(context,monkeypatch):
    store, settings = context
    # Start WAL under the reviewed single-writer lifecycle before dashboard reads.
    with SQLiteWorker(store,settings) as worker:
        select_store(monkeypatch,worker.store)
        app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
        assert not app.exception and not app.error
        assert app.session_state['dashboard_has_successful_load'] is False
        run = register((worker.store,settings))
        for path in settings.archive_folder.iterdir(): path.chmod(0o600)
        worker.process(run)
        app.run()
        assert not app.exception and not app.error
        assert app.session_state['dashboard_has_successful_load'] is True
        app.switch_page('pages/data_quality.py').run()
        assert not app.exception and not app.error
        assert app.dataframe or app.get('plotly_chart')
        app.switch_page('pages/run_history.py').run()
        assert not app.exception and not app.error
        assert len(app.dataframe[0].value) == 1


def test_operational_and_option_output_caps(context):
    store = context[0]
    run = uuid4()
    with store.transaction(write=True) as db:
        db.executemany("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','unit.csv','RECEIVED')",[(str(run),)]+[(str(uuid4()),) for _ in range(104)])
        db.executemany("INSERT INTO customers(customer_id,customer_name,first_seen_run_id,last_seen_run_id) VALUES (?,?,?,?)",[(f'C{i:04}',f'Customer {i}',str(run),str(run)) for i in range(1005)])
        db.executemany("INSERT INTO data_quality_events(ingestion_run_id,record_type,rule_code,issue_type,severity,action) VALUES (?,'row',?,'invalid','ERROR','QUARANTINE')",[(str(run),f'RULE{i:04}') for i in range(505)])
    with backend.dashboard_snapshot(store):
        assert len(queries.get_customer_options()) == 1000
        assert len(queries.get_run_history(9999)) == 100
        assert len(queries.get_recent_dq_events(run,9999)) == 500
        assert len(queries.get_dq_events_by_rule(run,9999)) == 100
        assert len(queries.get_dq_events_by_rule(run,-1)) == 1
        assert queries.get_recent_dq_events("' OR 1=1 --") == ()
