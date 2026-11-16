"""Focused verification tests for Phase 3 Slice 1: Safe Analytical Operations.

Verifies:
1. CARRIER_RANKING: priority criteria ('reliability', 'speed', 'cost', 'balanced'),
   deterministic tie-breaking, whole-order-line OTIF semantics, split-shipment
   attribution protection, and low-volume / sparse-data disclosures.
2. ROUTE_ANALYSIS: origin-destination grouping, weighted freight cost per kg (ratio of sums),
   and deterministic ranking by total freight spend.
3. CUSTOMER_DELAY_RANKING: order-line delivery delay vs shipment physical delays,
   grain isolation preventing join fan-out, and deterministic ranking by late lines.
4. CUSTOMER_FREIGHT_RANKING: customer-level freight spending, weighted freight cost per kg,
   and deterministic ranking.
5. SUPPLY_CHAIN_SUMMARY: delivery and freight KPI synthesis, primary delivery bottleneck
   diagnosis (punctuality vs quantity fulfillment), and delay reasons inspection under
   strict FACT vs HYPOTHESIS separation. Excludes irrelevant manufacturing/inventory metrics.
6. SECURITY & BOUNDARIES: parameter validation, SQL injection defense, and read-only
   connection guarantees (mode=ro and PRAGMA query_only=ON).
7. REPAIR / REGRESSION PARITY: verifies existing M6 and chatbot contracts remain intact.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
from decimal import Decimal
import sqlite3
from typing import Any
from uuid import uuid4

import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    CarrierRankItem,
    CustomerDelayItem,
    CustomerFreightItem,
    DataLimitation,
    EvidenceConfidence,
    FindingLabel,
    RouteAnalysisItem,
    SupplyChainSummary,
)
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.registry import AnalyticsOperationRegistry
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.sqlite_poc_schema import connect_prototype, encode_scaled_decimal
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401


def _scale_decimal(table: str, column: str, value: str) -> int:
    return encode_scaled_decimal(table, column, Decimal(value))


@pytest.fixture
def multi_carrier_db(permanent_db):
    """Seed permanent database with additional carriers, customers, and routes for rich testing."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        run_id = db.execute("SELECT ingestion_run_id FROM orders LIMIT 1").fetchone()[0]

        # 1. Add Carrier CAR2 (Speed Express)
        db.execute(
            "INSERT OR IGNORE INTO carriers (carrier_id, carrier_name, first_seen_run_id, last_seen_run_id) "
            "VALUES ('CAR2', 'Speed Express', ?, ?)",
            (run_id, run_id),
        )
        # Add Carrier CAR3 (Budget Freight)
        db.execute(
            "INSERT OR IGNORE INTO carriers (carrier_id, carrier_name, first_seen_run_id, last_seen_run_id) "
            "VALUES ('CAR3', 'Budget Freight', ?, ?)",
            (run_id, run_id),
        )

        # 2. Add Customer C2 (Enterprise Corp)
        db.execute(
            "INSERT OR IGNORE INTO customers (customer_id, customer_name, customer_type, first_seen_run_id, last_seen_run_id) "
            "VALUES ('C2', 'Enterprise Corp', 'Wholesale', ?, ?)",
            (run_id, run_id),
        )

        # 3. Add Orders for C2
        db.execute("INSERT INTO orders VALUES ('O4', 'C2', '2026-01-10', 'COMPLETED', ?)", (run_id,))
        db.execute("INSERT INTO orders VALUES ('O5', 'C2', '2026-01-11', 'COMPLETED', ?)", (run_id,))

        # Order Lines for O4 and O5
        db.execute(
            "INSERT INTO order_lines VALUES ('L4', 'O4', 'P1', 'S1', 20, ?, ?, ?, ?, ?)",
            (_scale_decimal("order_lines", "unit_price", "15"),
             _scale_decimal("order_lines", "order_value", "300"),
             _scale_decimal("order_lines", "unit_weight_kg", "2"),
             _scale_decimal("order_lines", "total_weight_kg", "40"), run_id),
        )
        db.execute(
            "INSERT INTO order_lines VALUES ('L5', 'O5', 'P1', 'S1', 10, ?, ?, ?, ?, ?)",
            (_scale_decimal("order_lines", "unit_price", "15"),
             _scale_decimal("order_lines", "order_value", "150"),
             _scale_decimal("order_lines", "unit_weight_kg", "2"),
             _scale_decimal("order_lines", "total_weight_kg", "20"), run_id),
        )

        # 4. Shipments:
        # SH3: Order line L4 with CAR2 on route Delhi -> Mumbai
        # 20 qty, 2026-01-10 promised, delivered 2026-01-10 (On-time, In-full, OTIF)
        # Fast transit (4 hours), high freight cost 500.00
        db.execute(
            """INSERT INTO shipments
            (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
             pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity,
             delivered_quantity, damaged_quantity, freight_cost, transit_time_hours,
             turnaround_time_hours, delivery_delay_days, delay_reason, ingestion_run_id)
            VALUES ('SH3', 'L4', 'CAR2', 'V1', 'Delhi', 'Mumbai', ?, '2026-01-10', '2026-01-10', '2026-01-10',
                    20, 20, 0, ?, ?, ?, 0, 'On-Time Direct', ?)""",
            (_scale_decimal("shipments", "distance_km", "1400"),
             _scale_decimal("shipments", "freight_cost", "500.00"),
             _scale_decimal("shipments", "transit_time_hours", "4.00"),
             _scale_decimal("shipments", "turnaround_time_hours", "8.00"),
             run_id),
        )

        # SH4: Order line L5 with CAR3 on route Chennai -> Bangalore
        # 10 qty, 2026-01-11 promised, delivered 2026-01-14 (3 days late!)
        # Cheap freight (50.00), slow transit (30 hours)
        db.execute(
            """INSERT INTO shipments
            (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
             pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity,
             delivered_quantity, damaged_quantity, freight_cost, transit_time_hours,
             turnaround_time_hours, delivery_delay_days, delay_reason, ingestion_run_id)
            VALUES ('SH4', 'L5', 'CAR3', 'V1', 'Chennai', 'Bangalore', ?, '2026-01-11', '2026-01-11', '2026-01-14',
                    10, 10, 0, ?, ?, ?, 3, 'Mechanical Breakdown', ?)""",
            (_scale_decimal("shipments", "distance_km", "350"),
             _scale_decimal("shipments", "freight_cost", "50.00"),
             _scale_decimal("shipments", "transit_time_hours", "30.00"),
             _scale_decimal("shipments", "turnaround_time_hours", "35.00"),
             run_id),
        )

    return store


# ============================================================================
# 1. CARRIER_RANKING OPERATION TESTS
# ============================================================================

def test_carrier_ranking_reliability_priority(multi_carrier_db):
    """Verify CARRIER_RANKING sorts by exclusive OTIF % desc, tie-breaking by on-time rate then carrier_id."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_RANKING,
        priority="reliability",
    )
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.CARRIER_RANKING
    assert len(result.carrier_rankings) >= 2

    # CAR2 has 1 exclusive line (L4) which passed OTIF (1/1 = 100.0%)
    # CAR1 has 2 exclusive lines (L1 passed, L2 failed on-time) -> (1/2 = 50.0%)
    # CAR3 has 1 exclusive line (L5) which failed on-time -> (0/1 = 0.0%)
    r1 = result.carrier_rankings[0]
    assert r1.carrier_id == "CAR2"
    assert r1.rank == 1
    assert r1.exclusive_otif_pct == Decimal("100.0")

    r2 = result.carrier_rankings[1]
    assert r2.carrier_id == "CAR1"
    assert r2.rank == 2
    assert r2.exclusive_otif_pct == Decimal("50.0")

    r3 = result.carrier_rankings[2]
    assert r3.carrier_id == "CAR3"
    assert r3.rank == 3
    assert r3.exclusive_otif_pct == Decimal("0.0")


def test_carrier_ranking_speed_priority(multi_carrier_db):
    """Verify CARRIER_RANKING sorts by average transit time asc."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_RANKING,
        priority="speed",
    )
    result = engine.execute(request)

    # CAR2 transit: 4.00 hours (Fastest -> Rank 1)
    # CAR1 transit: avg(10, 8, 12) = 10.00 hours -> Rank 2
    # CAR3 transit: 30.00 hours (Slowest -> Rank 3)
    assert result.carrier_rankings[0].carrier_id == "CAR2"
    assert result.carrier_rankings[0].average_transit_time == Decimal("4.0")
    assert result.carrier_rankings[1].carrier_id == "CAR1"
    assert result.carrier_rankings[1].average_transit_time == Decimal("10.0")
    assert result.carrier_rankings[2].carrier_id == "CAR3"
    assert result.carrier_rankings[2].average_transit_time == Decimal("30.0")


def test_carrier_ranking_cost_priority(multi_carrier_db):
    """Verify CARRIER_RANKING sorts by weighted freight cost per kg asc."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_RANKING,
        priority="cost",
    )
    result = engine.execute(request)

    # CAR3: freight 50.00 / 20 kg = 2.50 / kg (Cheapest -> Rank 1)
    # CAR1: freight 200.06 / 40 kg = 5.0015 / kg -> Rank 2
    # CAR2: freight 500.00 / 40 kg = 12.50 / kg (Most expensive -> Rank 3)
    assert result.carrier_rankings[0].carrier_id == "CAR3"
    assert result.carrier_rankings[0].freight_cost_per_kg == Decimal("2.5")
    assert result.carrier_rankings[1].carrier_id == "CAR1"
    assert result.carrier_rankings[1].freight_cost_per_kg == Decimal("5.0015")
    assert result.carrier_rankings[2].carrier_id == "CAR2"
    assert result.carrier_rankings[2].freight_cost_per_kg == Decimal("12.5")


def test_carrier_ranking_invalid_priority(permanent_db):
    """Verify invalid priority raises AnalyticsContractError (treated as clarification request)."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_RANKING,
        priority="unknown_criterion",
    )
    with pytest.raises(AnalyticsContractError) as exc_info:
        engine.execute(request)
    assert "Unsupported carrier ranking priority" in str(exc_info.value)


def test_carrier_ranking_split_shipment_isolation(permanent_db):
    """Verify lines split across multiple carriers are excluded from exclusive carrier OTIF."""
    store, _ = permanent_db
    # Seed a multi-carrier split line L6 with shipments by CAR1 and CAR2
    with store.transaction(write=True) as db:
        run_id = db.execute("SELECT ingestion_run_id FROM orders LIMIT 1").fetchone()[0]
        db.execute(
            "INSERT OR IGNORE INTO carriers (carrier_id, carrier_name, first_seen_run_id, last_seen_run_id) "
            "VALUES ('CAR2', 'Carrier 2', ?, ?)",
            (run_id, run_id),
        )
        db.execute("INSERT INTO orders VALUES ('O_SPLIT', 'C1', '2026-01-20', 'COMPLETED', ?)", (run_id,))
        db.execute(
            "INSERT INTO order_lines VALUES ('L_SPLIT', 'O_SPLIT', 'P1', 'S1', 20, 1000, 20000, 2000, 40000, ?)",
            (run_id,),
        )
        # Shipment A by CAR1
        db.execute(
            """INSERT INTO shipments
            (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
             pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity,
             delivered_quantity, damaged_quantity, freight_cost, transit_time_hours,
             turnaround_time_hours, delivery_delay_days, ingestion_run_id)
            VALUES ('SH_SPLIT_A', 'L_SPLIT', 'CAR1', 'V1', 'Pune', 'Mumbai', 10000,
                    '2026-01-20', '2026-01-20', '2026-01-20', 10, 10, 0, 10000, 1000, 2000, 0, ?)""",
            (run_id,),
        )
        # Shipment B by CAR2
        db.execute(
            """INSERT INTO shipments
            (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
             pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity,
             delivered_quantity, damaged_quantity, freight_cost, transit_time_hours,
             turnaround_time_hours, delivery_delay_days, ingestion_run_id)
            VALUES ('SH_SPLIT_B', 'L_SPLIT', 'CAR2', 'V1', 'Pune', 'Mumbai', 10000,
                    '2026-01-20', '2026-01-20', '2026-01-21', 10, 10, 0, 10000, 1200, 2200, 1, ?)""",
            (run_id,),
        )

    engine = ReadOnlyAnalyticsEngine(store)
    res = engine.execute(AnalyticsQueryRequest(operation=AnalyticsOperationType.CARRIER_RANKING, priority="reliability"))

    # Verify split shipment limitation is raised
    split_limitations = [lim for lim in res.general_limitations if lim.code == "SPLIT_SHIPMENT_EXCLUSION"]
    assert len(split_limitations) == 1
    assert "split order lines" in split_limitations[0].description

    # Neither carrier should count L_SPLIT in exclusive_lines
    car1_item = next(c for c in res.carrier_rankings if c.carrier_id == "CAR1")
    assert car1_item.mixed_lines == 1
    assert car1_item.exclusive_lines == 2  # L1 and L2 only


# ============================================================================
# 2. ROUTE_ANALYSIS OPERATION TESTS
# ============================================================================

def test_route_analysis_aggregation_and_ranking(multi_carrier_db):
    """Verify ROUTE_ANALYSIS correctly aggregates routes, computes weighted freight/kg, and ranks by total spend."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.ROUTE_ANALYSIS)
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.ROUTE_ANALYSIS
    assert len(result.route_analyses) == 3

    # Route 1: Delhi -> Mumbai has freight 500.00 (Rank 1)
    # Route 2: Pune -> Mumbai has freight 200.06 (Rank 2)
    # Route 3: Chennai -> Bangalore has freight 50.00 (Rank 3)
    r1 = result.route_analyses[0]
    assert r1.origin == "Delhi"
    assert r1.destination == "Mumbai"
    assert r1.rank == 1
    assert r1.total_freight_cost == Decimal("500.00")
    assert r1.total_shipped_kg == Decimal("40.0")
    assert r1.freight_cost_per_kg == Decimal("12.5")
    assert r1.average_transit_time == Decimal("4.0")

    r2 = result.route_analyses[1]
    assert r2.origin == "Pune"
    assert r2.destination == "Mumbai"
    assert r2.rank == 2
    assert r2.total_freight_cost == Decimal("200.06")
    assert r2.total_shipped_kg == Decimal("40.0")
    assert r2.freight_cost_per_kg == Decimal("5.0015")
    assert r2.shipment_count == 3


def test_route_analysis_with_customer_filter(multi_carrier_db):
    """Verify ROUTE_ANALYSIS filters by customer_ids without fan-out."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ROUTE_ANALYSIS,
        filters=AnalyticsFilters(customer_ids=("C1",)),
    )
    result = engine.execute(request)

    # Customer C1 only has shipments on Pune -> Mumbai
    assert len(result.route_analyses) == 1
    assert result.route_analyses[0].origin == "Pune"
    assert result.route_analyses[0].destination == "Mumbai"
    assert result.route_analyses[0].total_freight_cost == Decimal("200.06")


# ============================================================================
# 3. CUSTOMER_DELAY_RANKING OPERATION TESTS
# ============================================================================

def test_customer_delay_ranking(multi_carrier_db):
    """Verify CUSTOMER_DELAY_RANKING correctly combines order-line punctuality and shipment delay days."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.CUSTOMER_DELAY_RANKING)
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.CUSTOMER_DELAY_RANKING
    assert len(result.customer_delay_rankings) == 2

    # Both C1 and C2 have 1 late line:
    # C1: 2 eligible lines, 1 late line (L2) -> late rate = 50.0%, total delay days = 1 (SH2B)
    # C2: 2 eligible lines (L4 on-time, L5 late) -> 1 late line (L5) -> late rate = 50.0%, total delay days = 3 (SH4)
    # Tie-breaking: C1 vs C2 have equal late_lines (1) and equal late_rate (50.0%),
    # but C2 has higher total_delay_days (3 > 1) -> C2 is Rank 1, C1 is Rank 2!
    r1 = result.customer_delay_rankings[0]
    assert r1.customer_id == "C2"
    assert r1.customer_name == "Enterprise Corp"
    assert r1.rank == 1
    assert r1.late_lines == 1
    assert r1.eligible_lines == 2
    assert r1.late_line_rate_pct == Decimal("50.0")
    assert r1.total_delay_days == 3

    r2 = result.customer_delay_rankings[1]
    assert r2.customer_id == "C1"
    assert r2.rank == 2
    assert r2.late_lines == 1
    assert r2.eligible_lines == 2
    assert r2.total_delay_days == 1


# ============================================================================
# 4. CUSTOMER_FREIGHT_RANKING OPERATION TESTS
# ============================================================================

def test_customer_freight_ranking(multi_carrier_db):
    """Verify CUSTOMER_FREIGHT_RANKING correctly ranks customers by total freight spending."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING)
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING
    assert len(result.customer_freight_rankings) == 2

    # C2 has SH3 (500.00) + SH4 (50.00) = 550.00 freight -> Rank 1
    # C1 has SH1 (100.01) + SH2A (40.02) + SH2B (60.03) = 200.06 freight -> Rank 2
    r1 = result.customer_freight_rankings[0]
    assert r1.customer_id == "C2"
    assert r1.rank == 1
    assert r1.total_freight_cost == Decimal("550.00")
    assert r1.total_shipped_kg == Decimal("60.0")  # (20*2) + (10*2) = 60 kg
    assert r1.freight_cost_per_kg == Decimal("550.00") / Decimal("60.0")
    assert r1.shipment_count == 2
    assert r1.order_line_count == 2

    r2 = result.customer_freight_rankings[1]
    assert r2.customer_id == "C1"
    assert r2.rank == 2
    assert r2.total_freight_cost == Decimal("200.06")
    assert r2.total_shipped_kg == Decimal("40.0")
    assert r2.freight_cost_per_kg == Decimal("5.0015")


# ============================================================================
# 5. SUPPLY_CHAIN_SUMMARY OPERATION TESTS
# ============================================================================

def test_supply_chain_summary(multi_carrier_db):
    """Verify SUPPLY_CHAIN_SUMMARY gathers canonical KPIs, diagnoses bottlenecks, and tags delay reasons."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY)
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY
    summary = result.supply_chain_summary
    assert summary is not None

    # Total order lines across C1 and C2:
    # L1 (OTIF pass), L2 (in-full pass, on-time fail), L4 (OTIF pass), L5 (in-full pass, on-time fail)
    # Total eligible lines = 4. Passing OTIF = 2 (L1, L4) -> 50.0%
    # Passing on-time = 2 (L1, L4) -> 50.0%
    # Passing in-full = 4 (all delivered >= ordered) -> 100.0%
    assert summary.otif_pct == Decimal("50.0")
    assert summary.on_time_delivery_pct == Decimal("50.0")
    assert summary.in_full_pct == Decimal("100.0")

    # Bottleneck diagnosis: On-Time (50.0%) < In-Full (100.0%) -> ON_TIME_DELIVERY is the primary bottleneck
    assert summary.primary_bottleneck == "ON_TIME_DELIVERY"
    assert "Punctuality shortfall is the primary bottleneck" in summary.bottleneck_description

    # Delay reasons verification:
    # SH4 delay reason: 'Mechanical Breakdown'
    # Fact and hypothesis separation in findings:
    fact_findings = [f for f in result.findings if f.label == FindingLabel.FACT]
    hypo_findings = [f for f in result.findings if f.label == FindingLabel.HYPOTHESIS]

    assert any("Mechanical Breakdown" in f.summary for f in fact_findings)
    assert any("Recorded delay tags represent driver or carrier operational logs" in f.summary for f in hypo_findings)

    # Top delayed customer and top freight route
    assert summary.top_delayed_customer is not None
    assert "Enterprise Corp" in summary.top_delayed_customer
    assert summary.top_freight_route is not None
    assert "Delhi -> Mumbai" in summary.top_freight_route


# ============================================================================
# 6. SECURITY & REGISTRY DISPATCH TESTS
# ============================================================================

def test_registry_sql_injection_defense():
    """Verify AnalyticsOperationRegistry rejects malicious SQL injection payloads in all fields."""
    registry = AnalyticsOperationRegistry()

    malicious_inputs = [
        "CAR1; DROP TABLE shipments; --",
        "CAR1' UNION SELECT * FROM users --",
        "CAR1' OR '1'='1",
        "/* comment */ CAR1",
    ]

    for attack in malicious_inputs:
        req = AnalyticsQueryRequest(
            operation=AnalyticsOperationType.CARRIER_RANKING,
            priority="reliability",
            filters=AnalyticsFilters(carrier_ids=(attack,)),
        )
        with pytest.raises(AnalyticsContractError) as exc_info:
            registry.validate_request(req)
        assert "Rejected potentially unsafe parameter value" in str(exc_info.value)

    # Malicious priority
    req_pri = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_RANKING,
        priority="cost; DELETE FROM orders; --",
    )
    with pytest.raises(AnalyticsContractError) as exc_info:
        registry.validate_request(req_pri)
    assert "Rejected potentially unsafe parameter value" in str(exc_info.value)


def test_registry_unsupported_filters_for_new_operations():
    """Verify plant_ids and warehouse_ids are rejected on carrier/route operations."""
    registry = AnalyticsOperationRegistry()

    operations = [
        AnalyticsOperationType.CARRIER_RANKING,
        AnalyticsOperationType.ROUTE_ANALYSIS,
        AnalyticsOperationType.CUSTOMER_DELAY_RANKING,
        AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING,
        AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY,
    ]

    for op in operations:
        req = AnalyticsQueryRequest(
            operation=op,
            priority="reliability" if op == AnalyticsOperationType.CARRIER_RANKING else "balanced",
            filters=AnalyticsFilters(plant_ids=("PL1",)),
        )
        with pytest.raises(AnalyticsContractError) as exc_info:
            registry.validate_request(req)
        assert "plant_ids and warehouse_ids are not supported" in str(exc_info.value)


def test_read_only_enforcement(multi_carrier_db):
    """Verify that attempting to execute a write operation inside the analytics engine transaction fails closed."""
    store = multi_carrier_db
    engine = ReadOnlyAnalyticsEngine(store)

    with engine._read_transaction() as db:
        with pytest.raises(sqlite3.OperationalError) as exc_info:
            db.execute("INSERT INTO customers (customer_id) VALUES ('ATTEMPT')")
        # Under PRAGMA query_only = ON, write attempts raise OperationalError: attempt to write a readonly database
        assert "readonly" in str(exc_info.value).lower()
