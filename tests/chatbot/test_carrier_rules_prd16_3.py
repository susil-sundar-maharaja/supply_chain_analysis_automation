"""TDD unit and integration tests for PRD §16.3 Carrier Recommendation Rules.

Covers:
1. Comparison group: customer + route + carrier (no mixing of other routes/customers).
2. Latest 10 shipments per group (fewer than 10 uses all available and reports count).
3. Primary metric: cost per kg = freight_cost / total_shipped_kg (ratio of sums).
4. Stale-rate warning when latest shipment is older than 6 months (configurable).
5. Carrier with zero shipments for route omitted from comparison and rankings.
6. Single carrier group shows rate without a ranking.
7. Top 3 rankings for cost, speed, and OTIF, each with evidence IDs.
8. Differing vehicle types note: direct comparison may not be like-for-like.
9. Optional quantity total estimate labeled as history-based estimate, not a quote.
10. Old M3 gates removed (no 30-shipment floor, no 70% coverage floor, no strata standardization).
"""
from datetime import date
from decimal import Decimal
import sqlite3
import pytest

from supply_chain_analytics.chatbot.carrier_comparison import (
    CarrierMeasure,
    compare,
)
from supply_chain_analytics.chatbot.carrier_recommendation import (
    CarrierRankEntry,
    Recommendation,
    recommend,
)
from supply_chain_analytics.chatbot.contracts import (
    AnalyticsOperationType,
    AnalyticsQueryRequest,
)
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401


def test_carrier_comparison_customer_route_isolation(permanent_db):
    """PRD §16.3: Rates of one carrier for other customers or routes are never mixed in."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        # Add CAR2 and shipments on different routes and customers
        db.execute("INSERT INTO carriers SELECT 'CAR2', 'FastHaul', first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("INSERT INTO customers SELECT 'C2', 'Customer Two', customer_type, first_seen_run_id, last_seen_run_id FROM customers WHERE customer_id='C1'")
        db.execute("INSERT INTO orders SELECT 'O-C2', 'C2', order_date, order_status, ingestion_run_id FROM orders WHERE order_id='O1'")
        db.execute("""INSERT INTO order_lines (order_line_id, order_id, product_id, supplier_id,
                      ordered_quantity, unit_price, order_value, unit_weight_kg, total_weight_kg, ingestion_run_id)
                      SELECT 'L-C2', 'O-C2', product_id, supplier_id, ordered_quantity, unit_price, order_value,
                             unit_weight_kg, total_weight_kg, ingestion_run_id FROM order_lines WHERE order_line_id='L1'""")

        # Shipment for C2 (should be ignored when querying C1)
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-C2', 'L-C2', 'CAR1', vehicle_id, 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-14', 100, 100, 0, 99999, 20, 20, 0, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

        # Shipment for C1 on different route 'Pune' -> 'Chennai' (should be ignored when querying Pune -> Mumbai)
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-DIFF-ROUTE', 'L1', 'CAR1', vehicle_id, 'Pune', 'Chennai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-14', 50, 50, 0, 88888, 30, 30, 0, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    # Must only include C1 on route Pune -> Mumbai
    by_key = {m.key: m for m in measures if m.carrier_id == 'CAR1'}
    cost_m = by_key['freight_cost_per_kg']
    assert cost_m.origin == 'Pune'
    assert cost_m.destination == 'Mumbai'
    # Seeded: SH1 (100.01 / 20kg), SH2A (40.02 / 8kg), SH2B (60.03 / 12kg) -> 3 shipments
    assert cost_m.eligible == 3
    assert cost_m.numerator == Decimal('200.06')
    assert cost_m.denominator == Decimal('40')


def test_carrier_comparison_latest_10_shipments_and_count(permanent_db):
    """PRD §16.3: Basis is latest 10 shipments per group; fewer than 10 uses all available and reports count."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        # Insert 15 shipments for CAR1 on Pune -> Mumbai with dates from 2026-01-01 to 2026-01-15
        for i in range(1, 16):
            s_id = f"SH-L10-{i:02d}"
            day = f"2026-01-{i:02d}"
            cost_cents = 1000 + i * 100
            db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                          pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                          damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                          SELECT ?, 'L1', 'CAR1', vehicle_id, 'Pune', 'Mumbai', distance_km,
                                 ?, '2026-01-20', '2026-01-19', 10, 10, 0, ?, 24, 24, 0, ingestion_run_id
                          FROM shipments WHERE shipment_id='SH1'""", (s_id, day, cost_cents))

    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    by_key = {m.key: m for m in measures if m.carrier_id == 'CAR1'}
    cost_m = by_key['freight_cost_per_kg']
    # Total available is 18 (3 seeded + 15 new), but latest 10 must be selected
    assert cost_m.eligible == 10
    assert cost_m.latest_date == date(2026, 1, 15)
    assert cost_m.earliest_date == date(2026, 1, 6)


def test_carrier_comparison_stale_rate_warning(permanent_db):
    """PRD §16.3: If latest shipment is older than 6 months (configurable), show a stale-rate warning."""
    store, _ = permanent_db
    # Seeded shipments have pickup_date 2026-01-04.
    # If as_of_date is 2026-08-01 (> 6 months later), it must trigger is_stale=True
    with store.transaction(write=False) as db:
        stale_measures = compare(db, 'C1', origin='Pune', destination='Mumbai',
                                 as_of_date=date(2026, 8, 1), stale_months=6)
        fresh_measures = compare(db, 'C1', origin='Pune', destination='Mumbai',
                                 as_of_date=date(2026, 3, 1), stale_months=6)

    stale_cost = next(m for m in stale_measures if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg')
    fresh_cost = next(m for m in fresh_measures if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg')

    assert stale_cost.is_stale is True
    assert fresh_cost.is_stale is False


def test_carrier_with_zero_shipments_omitted(permanent_db):
    """PRD §16.3: A carrier with zero shipments for the customer + route has no evidence and is left out."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR-GHOST', 'Ghost Transport', first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")

    with store.transaction(write=False) as db:
        # Explicitly ask for CAR1 and CAR-GHOST
        measures = compare(db, 'C1', carrier_ids=('CAR1', 'CAR-GHOST'),
                           origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    carrier_ids_present = {m.carrier_id for m in measures}
    assert 'CAR1' in carrier_ids_present
    assert 'CAR-GHOST' not in carrier_ids_present  # Zero shipments -> omitted


def test_single_carrier_recommendation_shows_rate_without_ranking(permanent_db):
    """PRD §16.3: With one carrier in the group, show its rate without a ranking."""
    store, _ = permanent_db
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    rec = recommend(measures, priority='cost')
    assert rec.status == 'SINGLE_CARRIER'
    assert rec.carriers == ('CAR1',)
    # No multi-carrier rankings dict
    assert len(rec.rankings.get('cost', ())) == 0
    # References to evidence exist
    assert any(ref[0] == 'CAR1' for ref in rec.references)


def test_top_three_rankings_cost_speed_otif(permanent_db):
    """PRD §16.3: Output top three carriers for cost (lowest), speed (fastest), and OTIF (highest)."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        # CAR1 has cost = 200.06 / 40 = 5.0015, avg transit = ~9.33h, OTIF = 66.7%
        for cid, cname in (('CAR2', 'Carrier 2'), ('CAR3', 'Carrier 3'), ('CAR4', 'Carrier 4')):
            db.execute("INSERT INTO carriers SELECT ?, ?, first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'", (cid, cname))

        # CAR2: 60/20 = 3.00 (cheapest), Transit 48h, on-time & in-full
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-CAR2', 'L1', 'CAR2', vehicle_id, 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-14', 10, 10, 0, 6000, 48, 48, 0, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

        # CAR3: 80/20 = 4.00, Transit 4h (fastest), not on-time
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-CAR3', 'L1', 'CAR3', vehicle_id, 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-16', 10, 10, 0, 8000, 4, 4, 1, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

        # CAR4: 200/20 = 10.00 (worst), Transit 72h (slowest), not on-time
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-CAR4', 'L1', 'CAR4', vehicle_id, 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-18', 10, 10, 0, 20000, 72, 72, 3, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    rec = recommend(measures, priority='cost')
    assert rec.status == 'RECOMMENDED'
    # Cost priority: CAR2 (3.00) is #1
    assert rec.carriers == ('CAR2',)

    # Verify Top 3 for Cost: CAR2 (3.00), CAR3 (4.00), CAR1 (~5.00) (CAR4 is 10.00 and excluded from top 3)
    cost_ranks = rec.rankings['cost']
    assert len(cost_ranks) == 3
    assert [r.carrier_id for r in cost_ranks] == ['CAR2', 'CAR3', 'CAR1']
    assert [r.rank for r in cost_ranks] == [1, 2, 3]
    assert all(r.evidence_id.startswith('carrier:') for r in cost_ranks)

    # Verify Top 3 for Speed: CAR3 (4h fastest), CAR1 (~9.3h), CAR2 (48h)
    speed_ranks = rec.rankings['speed']
    assert len(speed_ranks) == 3
    assert speed_ranks[0].carrier_id == 'CAR3'
    assert speed_ranks[0].rank == 1

    # Verify Top 3 for OTIF
    otif_ranks = rec.rankings['otif']
    assert len(otif_ranks) == 3


def test_vehicle_types_differ_note(permanent_db):
    """PRD §16.3: When vehicle types differ, show note that direct comparison may not be like-for-like."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        # Create vehicle V-HEAVY of different type
        db.execute("INSERT INTO vehicles SELECT 'V-HEAVY', '20-Ton Heavy Trailer', 20000, first_seen_run_id, last_seen_run_id FROM vehicles WHERE vehicle_id='V1'")
        db.execute("INSERT INTO carriers SELECT 'CAR2', 'Heavy Transport', first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        # CAR2 uses V-HEAVY
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-HEAVY', 'L1', 'CAR2', 'V-HEAVY', 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-14', 10, 10, 0, 5000, 24, 24, 0, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    rec = recommend(measures, priority='cost')
    assert any("not be like-for-like" in note.lower() or "vehicle" in note.lower() for note in rec.notes)


def test_optional_quantity_history_based_estimate(permanent_db):
    """PRD §16.3: Estimated total (cost per kg * quantity) is optional and labeled a history-based estimate, not a quote."""
    store, _ = permanent_db
    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai',
                           quantity=Decimal('500'), as_of_date=date(2026, 1, 31))

    rec = recommend(measures, priority='cost', quantity=Decimal('500'))
    cost_m = next(m for m in measures if m.carrier_id == 'CAR1' and m.key == 'freight_cost_per_kg')
    assert cost_m.estimated_total == cost_m.raw * Decimal('500')
    assert any("estimate" in reason.lower() for reason in rec.reasons)


def test_old_m3_gates_removed_small_sample_and_coverage(permanent_db):
    """PRD §16.3: Removed minimum 30 shipments, 70% coverage floor, and strata standardization.

    A group with only 3 shipments and no cross-carrier stratum coverage succeeds
    with RECOMMENDED rather than abstaining with INSUFFICIENT_EVIDENCE.
    """
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2', 'Carrier 2', first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        # CAR2 has only 1 shipment
        db.execute("""INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
                      damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                      SELECT 'SH-CAR2-ONE', 'L1', 'CAR2', vehicle_id, 'Pune', 'Mumbai', distance_km,
                             '2026-01-10', '2026-01-15', '2026-01-14', 10, 10, 0, 7000, 24, 24, 0, ingestion_run_id
                      FROM shipments WHERE shipment_id='SH1'""")

    with store.transaction(write=False) as db:
        measures = compare(db, 'C1', origin='Pune', destination='Mumbai', as_of_date=date(2026, 1, 31))

    # CAR1 has 3 shipments (< 30), CAR2 has 1 shipment (< 30). Under old M3 this failed with INSUFFICIENT_EVIDENCE.
    # Under PRD §16.3 this succeeds with RECOMMENDED.
    rec = recommend(measures, priority='cost')
    assert rec.status == 'RECOMMENDED'
    assert rec.status != 'INSUFFICIENT_EVIDENCE'
    assert len(rec.carriers) >= 1

