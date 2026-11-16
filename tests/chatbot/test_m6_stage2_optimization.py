"""Golden period contracts and full selected-KPI result parity."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from supply_chain_analytics import sqlite_poc_kpi
from supply_chain_analytics.chatbot.contracts import AnalyticsContractError, AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.periods import resolve_period_specification
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, KPIContractError
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from tests.chatbot.test_engine import EXPECTED, offline, permanent_db, tmp_path  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401


def request_for(period, operation=AnalyticsOperationType.KPI_VALUE, **kwargs):
    return AnalyticsQueryRequest(operation, kpi_key='otif_pct', period_spec=period,
                                 filters=AnalyticsFilters(start_date=period.start_date, end_date=period.end_date),
                                 **kwargs)


@pytest.mark.parametrize('relative', [
    'trailing_30_days', 'trailing_3_months', 'trailing_6_months', 'trailing_12_months',
    'month_over_month', 'quarter_over_quarter', 'this_month', 'this_quarter',
])
def test_resolved_calendar_and_rolling_periods_pass_contract(relative):
    # May 31 tests month-end clamping. A leap-year anchor exercises rolling arithmetic.
    for anchor in (date(2024, 2, 29), date(2024, 5, 31), date(2024, 12, 31)):
        period = resolve_period_specification(relative=relative, clock=lambda: anchor)
        request = request_for(period)
        assert request.period_spec is period
        assert request.filters.end_date == period.end_date


def test_request_rejects_mismatched_current_filters_and_accepts_legacy():
    period = resolve_period_specification(start='2026-01-05', end='2026-01-05')
    request = request_for(period)
    for filters in (AnalyticsFilters(), AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 5))):
        with pytest.raises(AnalyticsContractError, match='Current filter dates must match'):
            replace(request, filters=filters)
    assert replace(request, period_spec=None).filters == request.filters


@pytest.mark.parametrize('changes,message', [
    ({'baseline_start_date': None}, 'Baseline dates'),
    ({'baseline_end_date': None}, 'Baseline dates'),
    ({'baseline_start_date': date(2026, 1, 5)}, 'Baseline dates'),
    ({'baseline_end_date': date(2026, 1, 5)}, 'Baseline dates'),
    ({'baseline_days': 2}, 'Baseline day count'),
    ({'current_days': 2}, 'Current period day count'),
    ({'start_date': '2026-01-05'}, 'ordered current dates'),
])
def test_request_rejects_inconsistent_period_boundaries(changes, message):
    request = request_for(resolve_period_specification(start='2026-01-05', end='2026-01-05'))
    with pytest.raises(AnalyticsContractError, match=message):
        replace(request, period_spec=replace(request.period_spec, **changes))


@pytest.mark.parametrize('key', tuple(EXPECTED))
def test_selected_periods_match_both_complete_executive_results(permanent_db, monkeypatch, key):
    store, _ = permanent_db
    service = SQLiteKPIService(store)
    baseline = AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 4), customer_ids=('C1',))
    current = replace(baseline, start_date=date(2026, 1, 5), end_date=date(2026, 1, 6))

    def oracle(filters):
        item = next(item for item in service.get_executive_kpis(filters).results if item.key == key)
        return replace(item, comparison_value=None, absolute_change=None, percentage_change=None)

    expected = oracle(current), oracle(baseline)
    reads = []
    execute = sqlite_poc_kpi._execute

    def capture(db, sql, params):
        assert db.in_transaction and db.execute('PRAGMA query_only').fetchone()[0] == 1
        reads.append((sql, params))
        return execute(db, sql, params)

    monkeypatch.setattr(sqlite_poc_kpi, '_execute', capture)
    assert service.get_kpi_periods(key, current, baseline) == expected
    (sql, params), = reads
    assert sql.startswith('SELECT * FROM ' + sqlite_poc_kpi.SPECS[key].view + ' ')
    assert f'{expected[0].date_basis} IS NULL' in sql
    assert params[-4:] == ['2026-01-05', '2026-01-06', '2026-01-04', '2026-01-04']


def test_baseline_cannot_change_customer_scope(permanent_db):
    store, _ = permanent_db
    current = AnalyticsFilters(start_date=date(2026, 1, 5), end_date=date(2026, 1, 5), customer_ids=('C1',))
    baseline = AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 4), customer_ids=('C2',))
    with pytest.raises(KPIContractError, match='same entity filters'):
        SQLiteKPIService(store).get_kpi_periods('otif_pct', current, baseline)
    malformed_current = replace(current, start_date='2026-01-05', end_date='2026-01-05')
    with pytest.raises(KPIContractError, match='Baseline must precede'):
        SQLiteKPIService(store).get_kpi_periods('otif_pct', malformed_current, replace(baseline, customer_ids=('C1',)))


def test_delivery_filter_retains_whole_split_line_and_null_counts(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET promised_delivery_date='2026-02-02' WHERE shipment_id='SH2B'")
    period = resolve_period_specification(start='2026-01-05', end='2026-01-05')
    item, = ReadOnlyAnalyticsEngine(store).execute(request_for(period)).items
    assert item.calculated_value is None
    assert item.supporting_evidence.eligible_rows == 0
    assert item.supporting_evidence.date_unscoped_rows == 2
    assert item.supporting_evidence.comparison_value == Decimal(100)


@pytest.mark.parametrize('operation', [AnalyticsOperationType.KPI_VALUE, AnalyticsOperationType.KPI_BUNDLE,
                                      AnalyticsOperationType.DIAGNOSE_KPI])
def test_explicit_period_without_baseline_does_not_invent_one(permanent_db, operation):
    store, _ = permanent_db
    period = resolve_period_specification(start='2026-01-05', end='2026-01-05')
    period = replace(period, baseline_start_date=None, baseline_end_date=None, baseline_days=None, baseline_label=None)
    options = {'domain': 'executive'} if operation == AnalyticsOperationType.KPI_BUNDLE else {}
    result = ReadOnlyAnalyticsEngine(store).execute(request_for(period, operation, **options))
    item = next(item for item in result.items if item.metric_name == 'otif_pct')
    assert item.calculated_value == Decimal(0)
    assert item.supporting_evidence.comparison_value is None
    if operation == AnalyticsOperationType.DIAGNOSE_KPI:
        assert any(note.code == 'NO_BASELINE_DATA' and note.description == 'No baseline period was supplied.'
                   for note in result.general_limitations)


def test_diagnostic_evidence_uses_recorded_baseline(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET promised_delivery_date='2026-01-02', actual_delivery_date='2026-01-02' "
                   "WHERE shipment_id='SH1'")
    period = resolve_period_specification(start='2026-01-05', end='2026-01-05')
    period = replace(period, baseline_start_date=date(2026, 1, 2), baseline_end_date=date(2026, 1, 2))
    result = ReadOnlyAnalyticsEngine(store).execute(request_for(
        period, AnalyticsOperationType.DIAGNOSE_KPI, dimension=BreakdownDimension.CUSTOMER))
    assert result.items[0].supporting_evidence.comparison_value == Decimal(100)
    assert result.decomposition is not None
    assert result.decomposition.reconciled_change == Decimal(-100)


def test_diagnostic_kpi_periods_single_key_matches_kpi_periods(permanent_db):
    store, _ = permanent_db
    service = SQLiteKPIService(store)
    baseline = AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 4), customer_ids=('C1',))
    current = replace(baseline, start_date=date(2026, 1, 5), end_date=date(2026, 1, 6))

    curr_exp, base_exp = service.get_kpi_periods('otif_pct', current, baseline)
    curr_diag, prev_diag = service.get_diagnostic_kpi_periods(('otif_pct',), current, baseline)

    assert curr_diag['otif_pct'] == curr_exp
    assert prev_diag is not None
    assert prev_diag['otif_pct'] == base_exp


def test_diagnostic_kpi_periods_multi_key_single_scan_and_matching(permanent_db, monkeypatch):
    store, _ = permanent_db
    service = SQLiteKPIService(store)
    baseline = AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 4), customer_ids=('C1',))
    current = replace(baseline, start_date=date(2026, 1, 5), end_date=date(2026, 1, 6))

    keys = ('otif_pct', 'on_time_delivery_pct', 'in_full_pct')
    reads = []
    execute = sqlite_poc_kpi._execute

    def capture(db, sql, params):
        assert db.in_transaction and db.execute('PRAGMA query_only').fetchone()[0] == 1
        reads.append((sql, params))
        return execute(db, sql, params)

    monkeypatch.setattr(sqlite_poc_kpi, '_execute', capture)
    curr_diag, prev_diag = service.get_diagnostic_kpi_periods(keys, current, baseline)

    # Verify single scan of the delivery view
    assert len(reads) == 1
    sql, params = reads[0]
    assert sql.startswith('SELECT * FROM vw_delivery_performance ')
    assert 'promised_delivery_date BETWEEN ? AND ?' in sql
    assert params[-4:] == ['2026-01-05', '2026-01-06', '2026-01-04', '2026-01-04']

    # Verify results match individual get_kpi_periods
    monkeypatch.undo()
    for key in keys:
        curr_exp, base_exp = service.get_kpi_periods(key, current, baseline)
        assert curr_diag[key] == curr_exp
        assert prev_diag[key] == base_exp


def test_diagnostic_kpi_periods_validates_inputs(permanent_db):
    store, _ = permanent_db
    service = SQLiteKPIService(store)
    baseline = AnalyticsFilters(start_date=date(2026, 1, 4), end_date=date(2026, 1, 4))
    current = replace(baseline, start_date=date(2026, 1, 5), end_date=date(2026, 1, 6))

    # Empty keys
    with pytest.raises(KPIContractError, match='At least one KPI key'):
        service.get_diagnostic_kpi_periods((), current, baseline)

    # Unknown key
    with pytest.raises(KPIContractError, match='unknown KPI key'):
        service.get_diagnostic_kpi_periods(('nonexistent_kpi',), current, baseline)

    # Mismatched view
    with pytest.raises(KPIContractError, match='must share view'):
        service.get_diagnostic_kpi_periods(('otif_pct', 'production_attainment_pct'), current, baseline)

    # Mismatched date column
    with pytest.raises(KPIContractError, match='must share view and date column'):
        service.get_diagnostic_kpi_periods(('average_transit_time', 'total_freight_cost'), current, baseline)

    # Domain validation: carrier filter on freight metric succeeds
    freight_filters = AnalyticsFilters(start_date=date(2026, 1, 5), end_date=date(2026, 1, 6), carrier_ids=('CAR1',))
    freight_base = replace(freight_filters, start_date=date(2026, 1, 3), end_date=date(2026, 1, 4))
    res, _ = service.get_diagnostic_kpi_periods(('freight_cost_per_kg',), freight_filters, freight_base)
    assert 'freight_cost_per_kg' in res

    # Domain validation: plant filter on delivery metric raises
    invalid_filters = replace(current, plant_ids=('P1',))
    with pytest.raises(KPIContractError, match='plant_ids'):
        service.get_diagnostic_kpi_periods(('otif_pct',), invalid_filters, baseline)

    # Baseline ordering
    with pytest.raises(KPIContractError, match='Baseline must precede'):
        service.get_diagnostic_kpi_periods(('otif_pct',), current, current)

    # Baseline filter mismatch
    with pytest.raises(KPIContractError, match='same entity filters'):
        service.get_diagnostic_kpi_periods(('otif_pct',), current, replace(baseline, customer_ids=('C2',)))

    # None baseline returns None previous
    curr_only, prev_none = service.get_diagnostic_kpi_periods(('otif_pct',), current, None)
    assert 'otif_pct' in curr_only
    assert prev_none is None


def test_execute_diagnose_kpi_avoids_freight_view_scan(permanent_db, monkeypatch):
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    period = resolve_period_specification(start='2026-01-05', end='2026-01-05')
    request = request_for(period, AnalyticsOperationType.DIAGNOSE_KPI)

    queries = []
    execute = sqlite_poc_kpi._execute

    def capture(db, sql, params):
        queries.append(sql)
        return execute(db, sql, params)

    monkeypatch.setattr(sqlite_poc_kpi, '_execute', capture)
    result = engine.execute(request)

    # Ensure vw_freight_cost_analysis is never queried during OTIF diagnosis
    assert not any('vw_freight_cost_analysis' in sql for sql in queries)
    # Ensure vw_delivery_performance is queried
    assert any('vw_delivery_performance' in sql for sql in queries)
    assert result.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert result.items[0].metric_name == 'otif_pct'

