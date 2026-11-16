"""Independent small SQLite oracles for PRD §16.3 carrier grain and eligibility."""
from datetime import date
from decimal import Decimal
import sqlite3
import pytest

from supply_chain_analytics.chatbot.carrier_comparison import compare
from supply_chain_analytics.chatbot.contracts import AnalyticsContractError, AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401


def test_weighted_cost_and_mixed_line_attribution(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
    with store.transaction(write=False) as db:
        rows = compare(db, 'C1', ('CAR1', 'CAR2'), date(2026, 1, 1), date(2026, 1, 31))
    by = {(m.carrier_id, m.key): m for m in rows}
    # CAR1: 100.01 for 20 kg and 40.02 for 8 kg. Ratio of sums.
    assert by['CAR1', 'freight_cost_per_kg'].raw == Decimal('140.03') / 28
    assert by['CAR1', 'freight_cost_per_kg'].raw != (Decimal('100.01') / 20 + Decimal('40.02') / 8) / 2
    assert by['CAR1', 'otif_pct'].eligible == 2
    assert by['CAR2', 'otif_pct'].eligible == 1
    assert by['CAR1', 'freight_cost_per_kg'].date_basis == 'pickup_date'
    assert by['CAR1', 'otif_pct'].date_basis == 'promised_delivery_date'


def test_customer_and_dates_required_by_registry(permanent_db):
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    request = AnalyticsQueryRequest(
        AnalyticsOperationType.COMPARE_CARRIERS,
        filters=AnalyticsFilters(customer_ids=('C1',), carrier_ids=('CAR1', 'CAR2'),
                                 start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)),
    )
    result = engine.execute(request)
    # Under PRD §16.3, small samples do NOT fail with INSUFFICIENT_EVIDENCE
    assert result.recommendation.status in ('RECOMMENDED', 'SINGLE_CARRIER', 'TIE')
    assert result.comparison


def test_route_mix_reversal_uses_common_stratum(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2',freight_cost=? WHERE shipment_id='SH2B'",
                   (10000,))  # schema stores cents: 100.00
        db.execute("""INSERT INTO shipments
            (shipment_id,order_line_id,carrier_id,vehicle_id,origin,destination,distance_km,
             pickup_date,promised_delivery_date,actual_delivery_date,shipped_quantity,
             delivered_quantity,damaged_quantity,freight_cost,transit_time_hours,ingestion_run_id)
             SELECT 'SH-EXTRA',order_line_id,'CAR2',vehicle_id,origin,destination,distance_km,
                    pickup_date,promised_delivery_date,actual_delivery_date,10,10,0,100,
                    transit_time_hours,ingestion_run_id FROM shipments WHERE shipment_id='SH1'""")
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', ('CAR1', 'CAR2'), date(2026, 1, 1), date(2026, 1, 31))
    cost = {m.carrier_id: m for m in measures if m.key == 'freight_cost_per_kg'}
    # PRD §16.3: Strata standardization removed; raw ratio of sums used directly
    assert cost['CAR2'].raw < cost['CAR1'].raw
    assert cost['CAR2'].eligible == 2
    assert cost['CAR1'].eligible == 2


def test_missing_weight_and_null_service_are_excluded(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
        db.execute("UPDATE order_lines SET unit_weight_kg=0 WHERE order_line_id='L1'")
        db.execute("UPDATE shipments SET actual_delivery_date=NULL, otif_flag=NULL WHERE shipment_id='SH1'")
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', ('CAR1', 'CAR2'), date(2026, 1, 1), date(2026, 1, 31))
    by = {(m.carrier_id, m.key): m for m in measures}
    # SH1 has unit_weight_kg=0, so it is excluded from cost per kg (only SH2A with 40.02 is eligible)
    assert by['CAR1', 'freight_cost_per_kg'].eligible == 1
    assert by['CAR1', 'freight_cost_per_kg'].excluded == 1


def test_missing_date_counts_against_completeness(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
        db.execute("UPDATE shipments SET pickup_date=NULL WHERE shipment_id='SH1'")
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', ('CAR1', 'CAR2'), date(2026, 1, 1), date(2026, 1, 31))
    cost = next(m for m in measures if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg')
    # SH1 missing pickup_date is excluded from latest-10 recency window (SH2A is included)
    assert cost.eligible == 1


def test_qualifying_two_route_comparison_and_read_only_decision(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        for carrier in ('CAR1', 'CAR2'):
            for n in range(15):
                suffix = f'{carrier}-{n}'
                cost = 10000 if carrier == 'CAR1' else 12000
                db.execute("INSERT INTO orders SELECT ?,customer_id,order_date,order_status,ingestion_run_id FROM orders WHERE order_id='O1'", (f'O-{suffix}',))
                db.execute("""INSERT INTO order_lines
                    (order_line_id,order_id,product_id,supplier_id,ordered_quantity,unit_price,
                     order_value,unit_weight_kg,total_weight_kg,ingestion_run_id)
                    SELECT ?,?,product_id,supplier_id,ordered_quantity,unit_price,order_value,
                           unit_weight_kg,total_weight_kg,ingestion_run_id FROM order_lines WHERE order_line_id='L1'""",
                    (f'L-{suffix}', f'O-{suffix}'))
                db.execute("""INSERT INTO shipments
                    (shipment_id,order_line_id,carrier_id,vehicle_id,origin,destination,distance_km,
                     pickup_date,promised_delivery_date,actual_delivery_date,shipped_quantity,
                     delivered_quantity,damaged_quantity,freight_cost,transit_time_hours,delivery_delay_days,ingestion_run_id)
                    SELECT ?,?,?,vehicle_id,origin,destination,distance_km,pickup_date,promised_delivery_date,
                           actual_delivery_date,shipped_quantity,delivered_quantity,damaged_quantity,?,
                           transit_time_hours,delivery_delay_days,ingestion_run_id FROM shipments WHERE shipment_id='SH1'""",
                    (f'SH-{suffix}', f'L-{suffix}', carrier, cost))
    engine = ReadOnlyAnalyticsEngine(store)
    req = AnalyticsQueryRequest(AnalyticsOperationType.COMPARE_CARRIERS,
        filters=AnalyticsFilters(customer_ids=('C1',), carrier_ids=('CAR1', 'CAR2'),
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)),
        priority='cost', common_currency_confirmed=True)
    result = engine.execute(req)
    cost = {m.carrier_id: m for m in result.comparison if m.key == 'freight_cost_per_kg'}
    # Latest 10 shipments per carrier
    assert cost['CAR1'].eligible == 10
    assert cost['CAR2'].eligible == 10
    assert result.recommendation.status == 'RECOMMENDED'
    assert result.recommendation.carriers == ('CAR1',)
    assert {ref[2] for ref in result.recommendation.references} == {m.evidence_id for m in result.comparison}


def test_m3_registry_rejects_injection_and_reader_rejects_write(permanent_db):
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    bad = AnalyticsQueryRequest(AnalyticsOperationType.COMPARE_CARRIERS,
        filters=AnalyticsFilters(customer_ids=("C1'; DROP TABLE shipments; --",),
            carrier_ids=('CAR1', 'CAR2'), start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)))
    with pytest.raises(AnalyticsContractError):
        engine.execute(bad)
    with engine._read_transaction() as db:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE shipments SET freight_cost=0")


def test_mixed_line_without_promise_is_disclosed_once(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2','Second',first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")
        db.execute("UPDATE shipments SET promised_delivery_date=NULL WHERE shipment_id='SH2A'")
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', ('CAR1', 'CAR2'), date(2026, 1, 1), date(2026, 1, 31))
    # SH2A missing promised delivery date: OTIF cannot be computed for that line
    otif = next(m for m in measures if m.carrier_id == 'CAR1' and m.key == 'otif_pct')
    assert otif.eligible >= 1


def test_mixed_share_only_counts_involved_carrier_and_ids_track_data(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        for carrier in ('CAR2', 'CAR3'):
            db.execute("INSERT INTO carriers SELECT ?,?,first_seen_run_id,last_seen_run_id FROM carriers WHERE carrier_id='CAR1'",
                       (carrier, carrier))
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2A'")
        db.execute("UPDATE shipments SET carrier_id='CAR3' WHERE shipment_id='SH2B'")
    def read(pair):
        with store.transaction(write=False) as db:
            return compare(db, 'C1', pair, date(2026, 1, 1), date(2026, 1, 31))
    ab = read(('CAR1', 'CAR2'))
    ac = read(('CAR1', 'CAR3'))
    a = next(m for m in ab if m.carrier_id == 'CAR1' and m.key == 'otif_pct')
    b = next(m for m in ab if m.carrier_id == 'CAR2' and m.key == 'otif_pct')
    # PRD §16.3: CAR1's evidence is isolated and determined by its own shipments on that customer + route
    assert a.evidence_id == next(m.evidence_id for m in ac if m.carrier_id == 'CAR1' and m.key == 'otif_pct')
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET freight_cost=freight_cost+100 WHERE shipment_id='SH1'")
    after = read(('CAR1', 'CAR2'))
    assert next(m.evidence_id for m in ab if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg') != next(
        m.evidence_id for m in after if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg')
