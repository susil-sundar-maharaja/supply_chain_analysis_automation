"""S5-E1 application KPI contracts on private, disposable permanent SQLite."""
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from uuid import UUID

import pandas as pd
import pytest

from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension as Dim, KPIContractError, TrendInterval
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_poc_kpi import SQLitePoCKPIService
from supply_chain_analytics.sqlite_poc_schema import connect_prototype, encode_scaled_decimal
from supply_chain_analytics.sqlite_ops import kpi as module
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from tests.sqlite_poc.test_kpi import kpi_database
from tests.sqlite_storage.test_processing import context, register, state


@contextmanager
def private_workspace(parent):
    """Use a verified local parent; never relax guards or repair its permissions."""
    spool._verify_ntfs(parent)
    spool._acl(parent, parent=True)
    with tempfile.TemporaryDirectory(prefix='sca-kpi-', dir=parent) as directory:
        path = Path(directory)
        spool._acl(path)
        yield path


@pytest.fixture
def tmp_path(tmp_path_factory):
    # Imported context/kpi_database fixtures both resolve this module-local
    # fixture. Linux /tmp is world writable even when a leaf is mode 0700.
    # Match the existing Linux security tests' configurable trusted-parent policy.
    if sys.platform == 'linux':
        parent = Path(os.environ.get('SCA_LINUX_SCRATCH_TEST_PARENT', str(Path.home())))
        with private_workspace(parent) as path:
            yield path
    else:
        yield tmp_path_factory.mktemp('sqlite-kpi')


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('SQLite KPI tests forbid PostgreSQL and network connections')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def permanent(context, kpi_database):
    """Reuse the tiny hand-calculated S2 facts; copy no production data or DDL.

    These are query-unit facts, not fabricated M4 checkpoints. Separate processor
    tests below exercise real registration, archived CSV, checkpoint and replay.
    """
    store, settings = context
    with closing(connect_prototype(kpi_database)) as source:
        run = UUID(source.execute('SELECT ingestion_run_id FROM orders LIMIT 1').fetchone()[0])
        SQLiteIngestionRepository(store).create_run(run_id=run, source_identifier='hand-calculated', original_filename='unit.csv')
        with store.transaction(write=True) as target:
            for spec in DATABASE_SPECS:
                names = ','.join(spec.columns)
                cursor = source.execute(f'SELECT {names} FROM {spec.name}')
                while rows := cursor.fetchmany(64):
                    target.executemany(f'INSERT INTO {spec.name} ({names}) VALUES ({",".join("?" for _ in spec.columns)})', rows)
    return store, settings, kpi_database


def results(bundle):
    return {item.key: item for item in bundle.results}


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux private test-root contract')
def test_private_fixture_checks_security_and_removes_owned_workspace(tmp_path):
    parent = tmp_path/'trusted'
    parent.mkdir(mode=0o700)
    with private_workspace(parent) as path:
        assert path.parent == parent and path.stat().st_mode & 0o777 == 0o700
        spool._acl(path)
    assert not path.exists()
    unsafe = tmp_path/'unsafe'
    unsafe.mkdir(mode=0o700)
    unsafe.chmod(0o777)
    with pytest.raises(ETLTechnicalError, match='permissions are unsafe'):
        with private_workspace(unsafe):
            pytest.fail('An unsafe test parent must be rejected')
    assert list(unsafe.iterdir()) == []


# Independent hand arithmetic: (value, numerator, denominator, eligible, excluded).
EXPECTED = {
    'otif_pct': (Decimal(50), 1, 2, 2, 1),
    'on_time_delivery_pct': (Decimal(50), 1, 2, 2, 1),
    'in_full_pct': (Decimal(100), 2, 2, 2, 1),
    'production_attainment_pct': (Decimal(85), 170, 200, 2, 1),
    'schedule_adherence_pct': (Decimal(50), 1, 2, 2, 1),
    'defect_rate_pct': (Decimal(10), 17, 170, 2, 1),
    'good_yield_pct': (Decimal(90), 153, 170, 2, 1),
    'downtime_total': (Decimal(90), 90, None, 3, 0),
    'downtime_average': (Decimal(30), 90, 3, 3, 0),
    'stockout_rate_pct': (Decimal(50), 1, 2, 2, 0),
    'reorder_breach_count': (Decimal(1), 1, 2, 2, 0),
    'reorder_breach_pct': (Decimal(50), 1, 2, 2, 0),
    'average_transit_time': (Decimal(10), Decimal(30), 3, 3, 0),
    'average_turnaround_time': (Decimal(20), Decimal(60), 3, 3, 0),
    'average_delivery_delay': (Decimal(1)/3, 1, 3, 3, 0),
    'damage_pct': (Decimal(0), 0, 20, 3, 0),
    'total_freight_cost': (Decimal('200.06'), Decimal('200.06'), None, 3, 0),
    'average_freight_cost': (Decimal('200.06')/3, Decimal('200.06'), 3, 3, 0),
    'freight_cost_per_kg': (Decimal('5.0015'), Decimal('200.06'), Decimal(40), 3, 0),
    'vehicle_utilization_pct': (Decimal(40)/3, Decimal(40), Decimal(300), 3, 0),
}


@pytest.mark.parametrize('key', tuple(EXPECTED))
def test_twenty_hand_calculated_kpis_and_components(permanent, key):
    store, _, _ = permanent
    bundle = SQLiteKPIService(store).get_executive_kpis()
    assert bundle.domain == 'executive' and len(bundle.results) == 20
    assert tuple(item.key for item in bundle.results) == tuple(EXPECTED)
    item = results(bundle)[key]
    assert (item.value, item.numerator, item.denominator, item.eligible_rows, item.excluded_rows) == EXPECTED[key]
    assert item.label and item.unit and item.date_basis
    assert item.period_start is item.period_end is item.comparison_value is None
    assert isinstance(item.value, Decimal)


@pytest.mark.parametrize('method,filters', [
    ('get_executive_kpis', AnalyticsFilters(customer_ids=('C1',), product_categories=('Category',))),
    ('get_executive_kpis', AnalyticsFilters(customer_ids=('missing',))),
    ('get_executive_kpis', AnalyticsFilters(customer_ids=("C1') OR 1=1 --",))),
    ('get_manufacturing_kpis', AnalyticsFilters(plant_ids=('PL1','PL1'))),
    ('get_inventory_kpis', AnalyticsFilters(warehouse_ids=('W1',))),
    ('get_delivery_freight_kpis', AnalyticsFilters(carrier_ids=('CAR1',))),
    ('get_executive_kpis', AnalyticsFilters(start_date=date(2026,1,5), end_date=date(2026,1,5))),
    ('get_executive_kpis', AnalyticsFilters(start_date=date(2026,1,4), end_date=date(2026,1,6))),
    ('get_executive_kpis', AnalyticsFilters(start_date=date(2026,2,1), end_date=date(2026,2,1))),
])
def test_filters_and_all_comparison_fields_match_validated_sqlite_oracle(permanent, method, filters):
    store, _, prototype = permanent
    actual = getattr(SQLiteKPIService(store), method)(filters)
    assert actual == getattr(SQLitePoCKPIService(prototype), method)(filters)


@pytest.mark.parametrize('key,dimension', [
    ('otif_pct', Dim.CUSTOMER), ('otif_pct', Dim.PRODUCT),
    ('otif_pct', Dim.PRODUCT_CATEGORY), ('otif_pct', Dim.SUPPLIER),
    ('otif_pct', Dim.WEEK), ('otif_pct', Dim.MONTH),
    ('production_attainment_pct', Dim.PLANT), ('production_attainment_pct', Dim.PRODUCT),
    ('stockout_rate_pct', Dim.WAREHOUSE), ('stockout_rate_pct', Dim.CUSTOMER),
    ('total_freight_cost', Dim.CARRIER), ('total_freight_cost', Dim.VEHICLE_TYPE),
])
def test_supported_breakdowns_preserve_contracts(permanent, key, dimension):
    store, _, prototype = permanent
    filters = AnalyticsFilters(start_date=date(2026,1,1), end_date=date(2026,1,31))
    actual = SQLiteKPIService(store).get_kpi_breakdown(key, dimension, filters)
    assert actual == SQLitePoCKPIService(prototype).get_kpi_breakdown(key, dimension, filters)
    assert all(row.result.date_unscoped_rows == 0 for row in actual)


def test_all_twenty_customer_breakdowns_and_convenience_methods(permanent):
    store, _, _ = permanent
    service = SQLiteKPIService(store)
    for key, headline in results(service.get_executive_kpis()).items():
        rows = service.get_kpi_breakdown(key, Dim.CUSTOMER)
        assert len(rows) == 1 and rows[0].dimension_value == 'C1'
        assert rows[0].result == headline
    assert service.get_stockout_by_warehouse()[0].dimension_value == 'W1'
    assert service.get_freight_by_carrier()[0].result.value == Decimal('200.06')


def test_carrier_filter_preserves_whole_split_line_service_and_shipment_freight(permanent):
    store, _, _ = permanent
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second carrier',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
    service = SQLiteKPIService(store)
    first = results(service.get_delivery_freight_kpis(AnalyticsFilters(carrier_ids=('CAR1',))))
    second = results(service.get_delivery_freight_kpis(AnalyticsFilters(carrier_ids=('CAR2',))))
    assert (first['in_full_pct'].numerator, first['in_full_pct'].denominator) == (2,2)
    assert first['total_freight_cost'].value == Decimal('140.03')
    assert (second['in_full_pct'].value, second['in_full_pct'].denominator) == (100,1)
    assert second['otif_pct'].value == 0
    assert second['total_freight_cost'].value == Decimal('60.03')


def test_week_month_year_boundary_and_inclusive_business_dates(permanent):
    store, _, _ = permanent
    service = SQLiteKPIService(store)
    filters = AnalyticsFilters(start_date=date(2026,1,1), end_date=date(2026,1,31))
    assert [p.period_start for p in service.get_otif_trend(filters, TrendInterval.WEEK)] == [date(2025,12,29),date(2026,1,5)]
    for getter, key in [(service.get_otif_trend,'otif_pct'), (service.get_production_trend,'production_attainment_pct')]:
        for interval in TrendInterval:
            points = getter(filters, interval)
            headline = results(service.get_executive_kpis(filters))[key]
            assert sum(p.numerator for p in points) == headline.numerator
            assert sum(p.denominator for p in points) == headline.denominator
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET promised_delivery_date='2026-02-01',actual_delivery_date='2026-02-02' WHERE order_line_id='L2'")
    month = service.get_otif_trend(AnalyticsFilters(), TrendInterval.MONTH)
    assert [(p.period_start,p.value,p.denominator) for p in month] == [(date(2026,1,1),Decimal(100),1),(date(2026,2,1),Decimal(0),1)]
    february = results(service.get_delivery_freight_kpis(AnalyticsFilters(start_date=date(2026,2,1),end_date=date(2026,2,1))))
    assert february['otif_pct'].denominator == 1 and february['otif_pct'].value == 0
    assert february['average_transit_time'].eligible_rows == 0  # actual delivery is Feb 2


def test_equal_length_previous_period_null_and_zero_change_behavior(permanent):
    store, _, _ = permanent
    service = SQLiteKPIService(store)
    filters = AnalyticsFilters(start_date=date(2026,1,5), end_date=date(2026,1,5))
    item = results(service.get_delivery_freight_kpis(filters))['otif_pct']
    assert (item.value,item.comparison_value,item.absolute_change,item.percentage_change) == (0,100,-100,-100)
    assert item.date_unscoped_rows == 1 and item.date_basis == 'promised_delivery_date'
    with store.transaction(write=True) as db:
        db.execute("UPDATE production_records SET actual_completion_date='2026-01-03' WHERE production_order_id='PR3'")
    item = results(service.get_manufacturing_kpis(AnalyticsFilters(start_date=date(2026,1,4),end_date=date(2026,1,4))))['downtime_total']
    assert (item.value,item.comparison_value,item.absolute_change,item.percentage_change) == (30,0,30,None)
    empty = results(service.get_executive_kpis(AnalyticsFilters(start_date=date(2026,3,1),end_date=date(2026,3,2))))
    assert empty['reorder_breach_count'].value == empty['reorder_breach_count'].comparison_value == 0
    assert all(item.value is None and item.comparison_value is None for key,item in empty.items() if key != 'reorder_breach_count')


def test_missing_values_and_zero_weight_denominators_are_excluded(permanent):
    store, _, _ = permanent
    with store.transaction(write=True) as db:
        db.execute('UPDATE shipments SET freight_cost=NULL,transit_time_hours=NULL,turnaround_time_hours=NULL')
        db.execute('UPDATE vehicles SET vehicle_capacity_kg=NULL')
        db.execute('UPDATE order_lines SET unit_weight_kg=0')
        db.execute('UPDATE production_records SET planned_production_qty=0,actual_production_qty=0,defective_quantity=0')
    values = results(SQLiteKPIService(store).get_executive_kpis())
    for key in ['total_freight_cost','average_transit_time','average_turnaround_time','freight_cost_per_kg','vehicle_utilization_pct']:
        assert values[key].value is None and values[key].eligible_rows == 0 and values[key].excluded_rows == 3
    for key in ['production_attainment_pct','defect_rate_pct','good_yield_pct']:
        assert values[key].value is None and values[key].eligible_rows == 0 and values[key].excluded_rows == 3
    with store.transaction(write=True) as db:
        db.execute('UPDATE shipments SET freight_cost=123')
    values = results(SQLiteKPIService(store).get_delivery_freight_kpis())
    assert values['total_freight_cost'].value == Decimal('3.69')
    assert values['freight_cost_per_kg'].value is None  # Zero weight alone excludes.
    assert values['freight_cost_per_kg'].excluded_rows == 3


def test_large_fixed_scale_decimal_components_stay_exact(permanent):
    store, _, _ = permanent
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET freight_cost=? WHERE shipment_id='SH1'", (encode_scaled_decimal('shipments','freight_cost',Decimal('9999999999999999.99')),))
    item = results(SQLiteKPIService(store).get_delivery_freight_kpis())['total_freight_cost']
    assert item.value == item.numerator == Decimal('10000000000000100.04')
    rows = SQLiteKPIService(store).get_freight_by_carrier()
    assert rows[0].result.value == item.value


def test_one_snapshot_spans_all_views_and_periods_during_a_committed_writer(permanent, monkeypatch):
    store, settings, _ = permanent
    with SQLiteWorker(store, settings) as worker:
        reader = SQLiteOperationalStore(store.path,store.root,store.scratch_root,'WAL',250)
        service = SQLiteKPIService(reader)
        filters = AnalyticsFilters(start_date=date(2026,1,4),end_date=date(2026,1,6))
        before = service.get_executive_kpis(filters)
        original = module.poc._execute
        connections = []
        def interleave(db, sql, params):
            assert db.in_transaction and db.execute('PRAGMA query_only').fetchone()[0] == 1
            connections.append(db)
            if len(connections) == 2:
                with worker.store.transaction(write=True) as writer:
                    writer.execute("UPDATE production_records SET actual_production_qty=10 WHERE production_order_id='PR1'")
                    writer.execute('UPDATE inventory_fulfillment SET stockout_flag=0')
                    writer.execute('UPDATE shipments SET freight_cost=freight_cost+100')
            return original(db,sql,params)
        with monkeypatch.context() as patch:
            patch.setattr(module.poc,'_execute',interleave)
            assert service.get_executive_kpis(filters) == before
        assert len(connections) == 4 and all(db is connections[0] for db in connections)
        after = results(service.get_executive_kpis(filters))
        for key in ['production_attainment_pct','stockout_rate_pct','total_freight_cost']:
            assert after[key].value != results(before)[key].value


def test_streaming_one_pass_no_dataframe_or_prototype_connection(permanent, monkeypatch):
    store, _, _ = permanent
    original = module.poc._execute
    calls = []
    def forbidden(*args, **kwargs):
        pytest.fail('KPI adapter must stream permanent-store rows')
    class Cursor:
        def __init__(self, real): self.real = real
        def fetchall(self): forbidden()
        def fetchmany(self, size):
            assert size == 1
            return self.real.fetchmany(size)
        def close(self): self.real.close()
    def streaming(db, sql, params):
        calls.append(sql)
        assert db.execute('PRAGMA temp_store').fetchone()[0] == 1
        assert db.execute('PRAGMA temp.cache_size').fetchone()[0] == -2048
        return Cursor(original(db,sql,params))
    monkeypatch.setattr(module.poc,'_execute',streaming)
    monkeypatch.setattr(module.poc,'PAGE_ROWS',1)
    monkeypatch.setattr(module.poc,'connect_prototype',forbidden)
    for name in ['read_sql','read_sql_query','concat']:
        monkeypatch.setattr(pd,name,forbidden)
    bundle = SQLiteKPIService(store).get_executive_kpis(AnalyticsFilters(start_date=date(2026,1,4),end_date=date(2026,1,6)))
    assert len(bundle.results) == 20 and len(calls) == len(set(calls)) == 4


def test_group_bound_is_explicit_and_never_returns_truncated_trends(permanent):
    store, _, _ = permanent
    small = SQLiteKPIService(store,max_breakdown_groups=1)
    with pytest.raises(KPIContractError,match='group limit exceeded'):
        small.get_otif_trend(AnalyticsFilters(),TrendInterval.WEEK)
    assert len(small.get_otif_trend(AnalyticsFilters(),TrendInterval.MONTH)) == 1
    assert len(SQLiteKPIService(store,max_breakdown_groups=2).get_otif_trend(AnalyticsFilters(),TrendInterval.WEEK)) == 2


def test_null_dimension_group_is_retained_and_deterministically_last(permanent):
    store, _, _ = permanent
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO products SELECT 'P2',product_name,NULL,default_unit_weight_kg,first_seen_run_id,last_seen_run_id FROM products WHERE product_id='P1'")
        db.execute("UPDATE order_lines SET product_id='P2' WHERE order_line_id='L2'")
    rows = SQLiteKPIService(store).get_kpi_breakdown('otif_pct',Dim.PRODUCT_CATEGORY)
    assert [(row.dimension_value,row.result.value) for row in rows] == [('Category',Decimal(100)),(None,Decimal(0))]
    assert sum(row.result.denominator for row in rows) == 2


def test_empty_initialized_database_returns_twenty_null_safe_results(context):
    store, _ = context
    service = SQLiteKPIService(store)
    values = results(service.get_executive_kpis())
    assert set(values) == set(EXPECTED)
    assert all(item.eligible_rows == item.excluded_rows == item.date_unscoped_rows == 0 for item in values.values())
    assert values['reorder_breach_count'].value == 0
    assert values['otif_pct'].value is None and values['otif_pct'].denominator == 0
    assert values['total_freight_cost'].value is None
    assert service.get_otif_trend(AnalyticsFilters(),TrendInterval.WEEK) == ()
    assert service.get_stockout_by_warehouse() == ()


def test_existing_pure_ai_evidence_consumer_accepts_unchanged_response_contracts(permanent):
    # Compatibility only: no factory/provider/default changes or AI wiring.
    from datetime import datetime, timezone
    from supply_chain_analytics.ai.evidence_core import assemble_evidence
    store, _, _ = permanent
    service = SQLiteKPIService(store)
    with store.transaction() as db:
        run = UUID(db.execute('SELECT ingestion_run_id FROM orders LIMIT 1').fetchone()[0])
    filters = AnalyticsFilters(start_date=date(2026,1,1),end_date=date(2026,1,31))
    snapshot = assemble_evidence(run,filters,service,(),captured_at=datetime(2026,2,1,tzinfo=timezone.utc))
    kpis = [item for item in snapshot.items if item.kind == 'kpi']
    assert len(kpis) == 20
    assert {item.evidence_id for item in kpis} == {'kpi:'+key for key in EXPECTED}
    assert {item.kind for item in snapshot.items} == {'kpi','trend','breakdown'}


@pytest.mark.parametrize('limit',[0,5001,True,1.5])
def test_invalid_output_limits_fail_before_opening_a_database(context,limit):
    with pytest.raises(KPIContractError):
        SQLiteKPIService(context[0],max_breakdown_groups=limit)


def test_validation_and_database_identity_fail_closed(permanent):
    store, _, _ = permanent
    service = SQLiteKPIService(store)
    with pytest.raises(TypeError): SQLiteKPIService(store.path)
    with pytest.raises(KPIContractError): service.get_executive_kpis(object())
    with pytest.raises(KPIContractError): service.get_executive_kpis(AnalyticsFilters(plant_ids=('PL1',)))
    with pytest.raises(KPIContractError): service.get_manufacturing_kpis(AnalyticsFilters(warehouse_ids=('W1',)))
    with pytest.raises(KPIContractError): service.get_kpi_breakdown('otif_pct',Dim.CARRIER)
    with pytest.raises(KPIContractError): service.get_kpi_breakdown('unknown',Dim.CUSTOMER)
    with pytest.raises(KPIContractError): service.get_kpi_breakdown('otif_pct','customer')
    with pytest.raises(KPIContractError): service.get_production_trend(AnalyticsFilters(),'quarter')
    missing = SQLiteOperationalStore(store.root/'missing.sqlite',store.root,store.scratch_root)
    with pytest.raises(SQLiteStorageError): SQLiteKPIService(missing).get_executive_kpis()
    assert not missing.path.exists()
    with store.transaction(write=True) as db:
        db.execute('PRAGMA user_version=99')
    with pytest.raises(SQLiteStorageError,match='Schema version'):
        service.get_executive_kpis()


@pytest.mark.parametrize('message,expected',[('integer overflow',OverflowError),('database is locked',sqlite3.OperationalError)])
def test_late_cursor_failures_close_snapshot_and_preserve_data(permanent,monkeypatch,message,expected):
    store, _, _ = permanent
    before = state(store)
    original = module.poc._pages
    def failure(cursor):
        yield next(iter(original(cursor)))
        raise sqlite3.OperationalError(message)
    with monkeypatch.context() as patch:
        patch.setattr(module.poc,'_pages',failure)
        with pytest.raises(expected):
            SQLiteKPIService(store).get_executive_kpis()
    assert state(store) == before
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET failure_message='write after failed reader'")
    assert len(SQLiteKPIService(store).get_executive_kpis().results) == 20


def test_real_processor_reopen_and_replay_preserve_kpis_and_operational_evidence(context):
    store, settings = context
    run = register(context)
    for path in settings.archive_folder.iterdir(): path.chmod(0o600)
    with SQLiteWorker(store,settings) as worker:
        assert not worker.process(run).replay
        first = SQLiteKPIService(worker.store).get_executive_kpis()
        before = state(worker.store)
        assert worker.process(run).replay
        assert SQLiteKPIService(worker.store).get_executive_kpis() == first
        assert state(worker.store) == before
    with pytest.raises(SQLiteStorageError,match='journal'):
        SQLiteKPIService(store).get_executive_kpis()
    reopened = SQLiteOperationalStore(store.path,store.root,store.scratch_root,'WAL',250)
    assert SQLiteKPIService(reopened).get_executive_kpis() == first
    assert state(reopened) == before


def test_freight_cost_trend_matches_month_breakdown_and_respects_filters(permanent):
    store, _, _ = permanent
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second carrier',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
    service = SQLiteKPIService(store)
    trend = service.get_freight_cost_trend(AnalyticsFilters(), TrendInterval.MONTH)
    breakdown = service.get_kpi_breakdown('total_freight_cost', Dim.MONTH, AnalyticsFilters())
    assert trend and [(p.period_start, p.value) for p in trend] == [(b.dimension_value, b.result.value) for b in breakdown]
    assert all(p.kpi_key == 'total_freight_cost' and p.interval is TrendInterval.MONTH for p in trend)
    assert sum(p.value for p in trend) == Decimal('200.06')
    carrier = service.get_freight_cost_trend(AnalyticsFilters(carrier_ids=('CAR1',)), TrendInterval.MONTH)
    assert sum(p.value for p in carrier) == Decimal('140.03')
