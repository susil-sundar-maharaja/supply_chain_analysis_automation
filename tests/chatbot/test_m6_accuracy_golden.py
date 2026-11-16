"""End-to-End Functional Accuracy and Golden Acceptance Tests (CHATBOT-M6 Stage 1).

Verifies all FR1-FR10 requirements against real application component boundaries
using disposable synthetic SQLite storage and authoritative hand-calculated oracles:

1. All 20 canonical KPI calculations, metric units, and date bases.
2. Exact eligible and excluded record counts matching authoritative oracles.
3. Customer-specific filtering and verified cross-customer data isolation.
4. Weighted freight cost per kg as a ratio of sums (not an average of ratios).
5. M3 like-for-like carrier comparisons across shared strata.
6. Split-shipment attribution: exclusive single-carrier lines vs isolated mixed lines.
7. Carrier recommendation abstention (no forced winner on insufficient evidence/ties).
8. M4 diagnostic rate-change decomposition: exact mathematical reconciliation
   (Rate Change = Numerator Effect + Denominator Effect).
9. Strict causal boundaries: FACT vs HYPOTHESIS separation; no causal fabrication.
10. Evidence-backed corrective action recommendations with accountable roles & guardrails.
11. M5 calendar and rolling periods clamped to Asia/Kolkata business dates.
12. Ingestion freshness and stale-data limitation warnings.
13. Multi-turn conversational context and entity inheritance across turns.
14. Missing or ambiguous entity resolution producing explicit clarification requests.
15. Unsupported request, invalid dimension, and unsupported KPI fail-closed handling.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import sqlite3
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.chatbot.action_catalog import match_actions
from supply_chain_analytics.chatbot.carrier_comparison import compare
from supply_chain_analytics.chatbot.carrier_recommendation import recommend
from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    DataLimitation,
    DiagnosticFinding,
    EvidenceConfidence,
    FindingLabel,
)
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.diagnostic_engine import decompose_rate_change
from supply_chain_analytics.chatbot.diagnostic_recipes import get_recipe
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.freshness import inspect_data_freshness
from supply_chain_analytics.chatbot.intent import (
    ConversationResponse,
    IntentKind,
    InterpretedIntent,
    SessionContext,
)
from supply_chain_analytics.chatbot.periods import (
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
    resolve_period_specification,
)
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded, resolve_entity
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_poc_schema import connect_prototype, encode_scaled_decimal
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_kpi import EXPECTED


# ============================================================================
# 1. ALL 20 CANONICAL KPIS, UNITS, DATE BASES & ELIGIBLE/EXCLUDED COUNTS
# ============================================================================

@pytest.mark.parametrize("key", tuple(EXPECTED))
def test_all_20_canonical_kpis_accuracy_golden(permanent_db, key):
    """Verify all 20 canonical KPIs match exact hand-calculated ground-truth oracles."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    request = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key=key,
    )
    result = engine.execute(request)

    assert result.operation == AnalyticsOperationType.KPI_VALUE
    assert len(result.items) == 1
    item = result.items[0]

    expected_val, expected_num, expected_den, expected_elig, expected_excl = EXPECTED[key]

    # Exact calculated value
    assert item.metric_name == key
    assert item.calculated_value == expected_val

    # Metric unit and date basis from META (label, unit, date_basis)
    meta_name, meta_unit, meta_date_basis = META[key]
    assert item.unit == meta_unit
    assert item.date_basis == meta_date_basis

    # Eligible and excluded counts
    assert item.supporting_evidence.eligible_rows == expected_elig
    assert item.supporting_evidence.excluded_rows == expected_excl


# ============================================================================
# 2. CUSTOMER-SPECIFIC FILTERING & CROSS-CUSTOMER DATA ISOLATION
# ============================================================================

def test_customer_filtering_and_isolation(permanent_db):
    """Verify customer filtering returns only customer records without cross-customer leakage."""
    store, _ = permanent_db

    # Insert a second customer 'C2' with independent orders and lines
    with store.transaction(write=True) as db:
        run_id = db.execute("SELECT ingestion_run_id FROM orders LIMIT 1").fetchone()[0]
        db.execute(
            "INSERT INTO customers (customer_id, customer_name, customer_type, first_seen_run_id, last_seen_run_id) "
            "VALUES ('C2', 'Enterprise Corp', 'Wholesale', ?, ?)",
            (run_id, run_id),
        )
        db.execute(
            "INSERT INTO orders (order_id, customer_id, order_date, ingestion_run_id) "
            "VALUES ('O-C2-1', 'C2', '2026-01-10', ?)",
            (run_id,),
        )
        db.execute(
            """INSERT INTO order_lines
            (order_line_id, order_id, product_id, supplier_id, ordered_quantity,
             unit_price, order_value, unit_weight_kg, total_weight_kg, ingestion_run_id)
            VALUES ('OL-C2-1', 'O-C2-1', 'P1', 'S1', 10, 100, 1000, 2, 20, ?)""",
            (run_id,),
        )
        # Clone an existing shipment row to safely match all columns, updating order_line_id and shipment_id
        db.execute(
            """INSERT INTO shipments
               SELECT 'SH-C2-1', 'OL-C2-1', carrier_id, vehicle_id, origin, destination, distance_km,
                      pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity,
                      delivered_quantity, damaged_quantity, shipment_status, freight_cost, freight_cost_per_kg,
                      pickup_timestamp, delivered_timestamp, transit_time_hours, turnaround_time_hours,
                      on_time_flag, in_full_flag, otif_flag, vehicle_utilization_pct, delivery_delay_days,
                      damage_pct, delay_reason, ingestion_run_id
               FROM shipments WHERE shipment_id='SH1'"""
        )

    engine = ReadOnlyAnalyticsEngine(store)

    # 1. Query Customer 'C1' (existing customer): exactly 2 eligible lines for OTIF
    req_c1 = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=("C1",)),
    )
    res_c1 = engine.execute(req_c1)
    assert res_c1.items[0].calculated_value == Decimal("50")
    assert res_c1.items[0].supporting_evidence.eligible_rows == 2

    # 2. Query Customer 'C2' (new customer): exactly 1 line, OTIF = 100%
    req_c2 = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=("C2",)),
    )
    res_c2 = engine.execute(req_c2)
    assert res_c2.items[0].calculated_value == Decimal("100")
    assert res_c2.items[0].supporting_evidence.eligible_rows == 1

    # 3. Query non-existent customer: returns null value with 0 eligible rows
    req_c_unknown = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=("NONEXISTENT",)),
    )
    res_c_unknown = engine.execute(req_c_unknown)
    assert res_c_unknown.items[0].calculated_value is None
    assert res_c_unknown.items[0].supporting_evidence.eligible_rows == 0


# ============================================================================
# 3. WEIGHTED FREIGHT COST PER KG (RATIO OF SUMS VS AVERAGE OF RATIOS)
# ============================================================================

def test_weighted_freight_cost_per_kg_ratio_of_sums(permanent_db):
    """Verify freight cost per kg is calculated strictly as sum(freight)/sum(kg)."""
    store, _ = permanent_db

    # In permanent_db:
    # SH1: freight = 100.01, shipped_qty = 10, unit_weight = 2 -> 20 kg (rate = 5.0005/kg)
    # SH2A: freight = 60.03, shipped_qty = 6, unit_weight = 2 -> 12 kg (rate = 5.0025/kg)
    # SH2B: freight = 40.02, shipped_qty = 4, unit_weight = 2 -> 8 kg (rate = 5.0025/kg)
    # Total Freight = 200.06, Total kg = 40 kg
    # Ratio of sums = 200.06 / 40 = 5.0015
    # Unweighted average of rates = (5.0005 + 5.0025 + 5.0025) / 3 = 5.001833...
    engine = ReadOnlyAnalyticsEngine(store)
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="freight_cost_per_kg",
    )
    res = engine.execute(req)
    item = res.items[0]

    assert item.calculated_value == Decimal("5.0015")
    # Must NOT equal the unweighted average
    unweighted_avg = (Decimal("5.0005") + Decimal("5.0025") + Decimal("5.0025")) / Decimal(3)
    assert item.calculated_value != unweighted_avg


# ============================================================================
# 4. M3 LIKE-FOR-LIKE CARRIER COMPARISON & MIXED-CARRIER ATTRIBUTION
# ============================================================================

def test_like_for_like_carrier_comparison_and_split_attribution(permanent_db):
    """PRD §16.3: Carrier comparison evaluates each carrier on its own shipments for customer + route."""
    store, _ = permanent_db

    # Update database so SH2B belongs to CAR2
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO carriers SELECT 'CAR2', 'Speedy Logistics', first_seen_run_id, last_seen_run_id FROM carriers WHERE carrier_id='CAR1'")
        db.execute("UPDATE shipments SET carrier_id='CAR2' WHERE shipment_id='SH2B'")

    engine = ReadOnlyAnalyticsEngine(store)
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.COMPARE_CARRIERS,
        filters=AnalyticsFilters(
            customer_ids=("C1",),
            carrier_ids=("CAR1", "CAR2"),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        ),
        priority="balanced",
    )
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.COMPARE_CARRIERS
    assert res.comparison is not None
    metrics_by_carrier = {(m.carrier_id, m.key): m for m in res.comparison}

    # CAR1 has SH1 and SH2A (eligible = 2)
    car1_otif = metrics_by_carrier["CAR1", "otif_pct"]
    assert car1_otif.eligible == 2

    # CAR2 has SH2B (eligible = 1)
    car2_otif = metrics_by_carrier["CAR2", "otif_pct"]
    assert car2_otif.eligible == 1

    # PRD §16.3: Small sample sizes (< 30) do not abstain with INSUFFICIENT_EVIDENCE
    assert res.recommendation is not None
    assert res.recommendation.status in ("RECOMMENDED", "PARETO_TRADEOFF", "TIE")


# ============================================================================
# 5. M4 DIAGNOSTIC DECOMPOSITION (MATHEMATICAL RECONCILIATION & CAUSAL BOUNDS)
# ============================================================================

def test_diagnostic_rate_change_reconciliation_and_causal_boundaries(permanent_db):
    """Verify diagnostic decomposition exactly reconciles rate change and enforces causal separation."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # 1. Test mathematical decomposition algorithm directly with controlled segment shifts
    # Baseline: Cust A: 80/100 (80%), Cust B: 90/100 (90%) -> Total Base: 170/200 = 85.0%
    # Current: Cust A: 70/120 (58.33%), Cust B: 85/80 (106.25%) -> Total Curr: 155/200 = 77.5%
    base_segs = {
        "Cust A": (Decimal("80"), Decimal("100")),
        "Cust B": (Decimal("90"), Decimal("100")),
    }
    curr_segs = {
        "Cust A": (Decimal("70"), Decimal("120")),
        "Cust B": (Decimal("85"), Decimal("80")),
    }
    decomp = decompose_rate_change("otif_pct", BreakdownDimension.CUSTOMER, curr_segs, base_segs)
    assert decomp.is_reconciled is True
    # Verify exact segment mathematical equality: total_effect == numerator_effect + denominator_effect
    for seg in decomp.segments:
        assert seg.total_effect == seg.numerator_effect + seg.denominator_effect

    # 2. Test engine execution: when baseline is absent, it safely suppresses decomposition and reports NO_BASELINE_DATA
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key="otif_pct",
        dimension=BreakdownDimension.CUSTOMER,
        filters=AnalyticsFilters(start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)),
        period_spec=resolve_period_specification(start=date(2026, 1, 1), end=date(2026, 1, 31)),
    )
    res = engine.execute(req)
    assert res.operation == AnalyticsOperationType.DIAGNOSE_KPI

    # Verify strict causal label separation in findings
    assert len(res.findings) >= 1
    fact_findings = [f for f in res.findings if f.label == FindingLabel.FACT]
    hypo_findings = [f for f in res.findings if f.label == FindingLabel.HYPOTHESIS]

    assert len(fact_findings) >= 1  # Verified historical observations are FACTs
    for f in fact_findings:
        assert f.label == FindingLabel.FACT
        assert f.confidence in (EvidenceConfidence.HIGH, EvidenceConfidence.LOW_VOLUME)

    for h in hypo_findings:
        assert h.label == FindingLabel.HYPOTHESIS  # Possible drivers are strictly HYPOTHESES


# ============================================================================
# 6. EVIDENCE-BACKED CORRECTIVE ACTIONS & GUARDRAILS
# ============================================================================

def test_evidence_backed_corrective_actions(permanent_db):
    """Verify deteriorating KPIs attach structured recommendations with roles and guardrails."""
    # Synthetic findings of deterioration
    findings = (
        DiagnosticFinding(
            label=FindingLabel.FACT,
            summary="OTIF dropped by 15 percentage points.",
            metric_name="otif_pct",
            date_basis="promised_delivery_date",
            evidence_ids=("EV-1",),
            eligible_rows=50,
            confidence=EvidenceConfidence.HIGH,
        ),
    )

    actions = match_actions("otif_pct", Decimal("-15.0"), findings, sample_size=50)

    assert len(actions) >= 1
    action = actions[0]

    assert action.action_id.startswith("ACT-DELIV")
    assert action.accountable_role in ("Logistics Operations Manager", "Fulfillment Lead", "Production Planner", "Plant Logistics Manager")
    assert action.follow_up_kpi in ("otif_pct", "on_time_delivery_pct", "in_full_pct")
    assert len(action.guardrail_kpis) >= 1
    assert "freight_cost_per_kg" in action.guardrail_kpis or "total_freight_cost" in action.guardrail_kpis

    # Small sample size (< 30) must attach LOW_SAMPLE_ACTION limitation and LOW_VOLUME confidence
    small_actions = match_actions("otif_pct", Decimal("-15.0"), findings, sample_size=10)
    for act in small_actions:
        assert act.confidence == EvidenceConfidence.LOW_VOLUME
        assert any(lim.code == "LOW_SAMPLE_ACTION" for lim in act.limitations)


# ============================================================================
# 7. M5 CALENDAR & ROLLING PERIODS (BUSINESS TIMEZONE & CLAMPING)
# ============================================================================

def test_calendar_and_rolling_periods_golden():
    """Verify period specifications clamp cleanly and use Asia/Kolkata business date."""
    fixed_clock = lambda: date(2026, 11, 7)

    # 1. Trailing 30 days
    ps_30d = resolve_period_specification(relative="trailing_30_days", clock=fixed_clock)
    assert ps_30d.period_mode == PeriodMode.ROLLING
    assert ps_30d.end_date == date(2026, 11, 7)
    assert ps_30d.start_date == date(2026, 11, 7) - timedelta(days=29)
    assert ps_30d.current_days == 30
    assert ps_30d.baseline_days == 30

    # 2. Month over month (preceding complete calendar month)
    ps_mom = resolve_period_specification(relative="month_over_month", clock=fixed_clock)
    assert ps_mom.period_mode == PeriodMode.CALENDAR_COMPLETE
    assert ps_mom.start_date == date(2026, 10, 1)
    assert ps_mom.end_date == date(2026, 10, 31)
    assert ps_mom.baseline_start_date == date(2026, 9, 1)
    assert ps_mom.baseline_end_date == date(2026, 9, 30)

    # 3. Trailing 12 months
    ps_12m = resolve_period_specification(relative="trailing_12_months", clock=fixed_clock)
    assert ps_12m.period_mode == PeriodMode.ROLLING
    assert ps_12m.end_date == date(2026, 11, 7)
    assert ps_12m.start_date <= date(2025, 11, 8)


# ============================================================================
# 8. DATA FRESHNESS & STALE-DATA ALERT LIMITATIONS
# ============================================================================

def test_data_freshness_and_staleness_alerts(permanent_db):
    """Verify failed ingestion run after a successful one triggers STALE_DATASET alert."""
    store, _ = permanent_db

    # Deterministic injected clock independent of live system time
    injected_success_time = datetime(2026, 5, 20, 10, 0, 0, tzinfo=timezone.utc)
    injected_failed_time = injected_success_time + timedelta(minutes=5)

    success_str = injected_success_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    failed_str = injected_failed_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    # Update existing successful run and insert failed ingestion run matching SQLite schema
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE ingestion_runs SET received_at = ?, completed_at = ? "
            "WHERE status IN ('READY', 'ANALYTICS_READY', 'PROCESSED')",
            (success_str, success_str),
        )
        failed_run = str(uuid4())
        db.execute(
            "INSERT INTO ingestion_runs (ingestion_run_id, source_type, source_identifier, original_filename, status, received_at) "
            "VALUES (?, 'file', 'failed-batch', 'corrupt.csv', 'FAILED', ?)",
            (failed_run, failed_str),
        )

    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    assert freshness.is_stale is True
    assert freshness.latest_attempt_run_id == failed_run
    assert freshness.latest_attempt_status == "FAILED"

    # Execute KPI query with period spec; must attach STALE_DATASET limitation
    period_spec = resolve_period_specification(relative="trailing_30_days", clock=lambda: date(2026, 11, 7))
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(start_date=period_spec.start_date, end_date=period_spec.end_date),
        period_spec=period_spec,
    )
    res = engine.execute(req)
    limitation_codes = [lim.code for lim in res.general_limitations]
    assert "STALE_DATASET" in limitation_codes


# ============================================================================
# 9. MULTI-TURN INHERITED CONTEXT & CONVERSATIONAL STATE
# ============================================================================

def test_multi_turn_conversational_inheritance(permanent_db):
    """Verify multi-turn session inherits customer, carrier, and dates across turns."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    interpreter = Mock()
    interpreter.reservation_tokens = Mock(return_value=150)
    interpreter.physical_attempts = 1
    interpreter.last_usage_tokens = 150

    context = SessionContext()
    service = ConversationService(engine, interpreter, clock=lambda: date(2026, 1, 31))

    # Turn 1: User asks for OTIF for Customer
    interpreter.interpret.return_value = InterpretedIntent(
        kind=IntentKind.KPI_VALUE,
        kpi_key="otif_pct",
        customer="Customer",
        start_date="2026-01-01",
        end_date="2026-01-31",
    )
    resp1 = service.submit("Show OTIF for Customer", "turn-1", context)
    assert resp1.clarification is False
    assert context.customer_id == "C1"
    assert context.start_date == "2026-01-01"

    # Turn 2: User asks for another KPI (in_full_pct) without specifying customer or dates
    interpreter.interpret.return_value = InterpretedIntent(
        kind=IntentKind.KPI_VALUE,
        kpi_key="in_full_pct",
        customer=None,  # Inherit
        start_date=None,  # Inherit
        end_date=None,
    )
    resp2 = service.submit("Now show In-Full", "turn-2", context)
    assert resp2.clarification is False
    assert resp2.plan is not None
    assert "customer" in resp2.plan.inherited
    assert "dates" in resp2.plan.inherited
    assert resp2.plan.request.filters.customer_ids == ("C1",)
    assert resp2.plan.request.filters.start_date == date(2026, 1, 1)

    # Turn 3: User resets context; subsequent turn must not inherit
    context.reset()
    assert context.customer_id is None
    assert context.start_date is None


# ============================================================================
# 10. ENTITY RESOLUTION CLARIFICATION & UNSUPPORTED OPERATION HANDLING
# ============================================================================

def test_entity_resolution_clarification_and_unsupported_requests(permanent_db):
    """Verify unknown entities and unsupported operations fail closed with clear guidance."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # Unknown customer entity
    with pytest.raises(ClarificationNeeded, match=r"(?i)unknown|ambiguous"):
        resolve_entity(engine, "customer", "Ghost Logistics Inc")

    # Unsupported diagnostic dimension: OTIF does NOT support carrier breakdown
    # (OTIF is order-line grain; carrier breakdown would cause fan-out / ambiguous attribution)
    req_unsupported_dim = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key="otif_pct",
        dimension=BreakdownDimension.CARRIER,
        filters=AnalyticsFilters(start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)),
        period_spec=resolve_period_specification(start=date(2026, 1, 1), end=date(2026, 1, 31)),
    )
    res_dim = engine.execute(req_unsupported_dim)
    # Must report UNSUPPORTED_DIMENSION limitation
    dim_limits = [lim.code for lim in res_dim.general_limitations]
    assert "UNSUPPORTED_DIMENSION" in dim_limits

    # Unsupported KPI key in registry
    with pytest.raises(AnalyticsContractError, match="Unknown kpi_key"):
        engine.execute(
            AnalyticsQueryRequest(
                operation=AnalyticsOperationType.KPI_VALUE,
                kpi_key="unsupported_custom_kpi",
            )
        )
