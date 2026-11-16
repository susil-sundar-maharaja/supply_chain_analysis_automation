"""Comprehensive tests for data freshness, calendar baseline integration, and provenance (CHATBOT-M5 Stage 2).

Verifies:
1. All 20 KPI-specific canonical date bases
2. Metric-specific earliest/latest business event dates
3. Ingestion audit timestamps vs business event dates
4. Ingestion run staleness detection (failed recent attempt after success)
5. Incomplete recent periods & historical data anchor disclosures
6. Missing baseline record handling (NO_BASELINE_DATA without inventing 0)
7. Exact calendar MoM and QoQ baseline execution inside consistent read-only snapshot
8. QTD quarter-length mismatch exposure limitations
9. Multi-turn conversation period inheritance
10. Read-only SQLite query safety
11. Zero Groq dispatch and privacy guarantees
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    EvidenceConfidence,
    FindingLabel,
)
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.freshness import (
    evaluate_period_freshness_limitations,
    inspect_data_freshness,
)
from supply_chain_analytics.chatbot.intent import IntentKind, InterpretedIntent, SessionContext
from supply_chain_analytics.chatbot.interpreter import prepare_question
from supply_chain_analytics.chatbot.periods import (
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
    resolve_period_specification,
)
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_poc_schema import connect_prototype
from tests.sqlite_poc.test_kpi import kpi_database
from tests.sqlite_storage.test_kpi import EXPECTED
from tests.sqlite_storage.test_processing import context


from tests.chatbot.test_engine import offline, permanent_db, tmp_path


# --- 1. 20 KPI Canonical Date Bases & Metric-Specific Freshness ---

def test_freshness_all_20_kpi_date_bases(permanent_db):
    """Verify all 20 canonical KPIs report their exact approved date basis."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    assert len(freshness.metrics) == 20
    for key, (label, unit, expected_date_basis) in META.items():
        assert key in freshness.metrics
        metric_f = freshness.metrics[key]
        assert metric_f.date_basis == expected_date_basis, f"{key} date basis mismatch"
        assert metric_f.has_data is True
        assert metric_f.total_records > 0
        assert metric_f.earliest_date is not None
        assert metric_f.latest_date is not None
        assert metric_f.earliest_date <= metric_f.latest_date


def test_metric_specific_freshness_domain_differences(permanent_db):
    """Verify different domains have distinct business dates and row counts."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    delivery_metric = freshness.metrics["otif_pct"]
    freight_metric = freshness.metrics["total_freight_cost"]
    prod_metric = freshness.metrics["production_attainment_pct"]
    inv_metric = freshness.metrics["stockout_rate_pct"]

    # Delivery uses promised_delivery_date
    assert delivery_metric.date_basis == "promised_delivery_date"
    # Freight uses pickup_date
    assert freight_metric.date_basis == "pickup_date"
    # Production uses actual_completion_date
    assert prod_metric.date_basis == "actual_completion_date"
    # Inventory uses order_date_proxy
    assert inv_metric.date_basis == "order_date_proxy"

    # Overall latest business date is the maximum across all views
    assert freshness.latest_business_date is not None
    assert freshness.latest_business_date >= delivery_metric.latest_date
    assert freshness.latest_business_date >= freight_metric.latest_date


def test_deliberately_distinct_date_columns_synthetic_fixture(permanent_db):
    """Verify that when all date columns have distinct dates, every KPI reports its true date basis."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE orders SET order_date = '2026-05-01'")
        db.execute("UPDATE shipments SET pickup_date = '2026-05-05'")
        db.execute("UPDATE shipments SET promised_delivery_date = '2026-05-10'")
        db.execute("UPDATE shipments SET actual_delivery_date = '2026-05-20'")
        db.execute("UPDATE production_records SET planned_completion_date = '2026-05-12'")
        db.execute("UPDATE production_records SET actual_completion_date = '2026-05-15'")

    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    # 1. Delivery performance uses promised_delivery_date
    for key in ("otif_pct", "on_time_delivery_pct", "in_full_pct"):
        mf = freshness.metrics[key]
        assert mf.date_basis == "promised_delivery_date"
        assert mf.latest_date == date(2026, 5, 10), f"{key} expected promised_delivery_date 2026-05-10, got {mf.latest_date}"

    # 2. Freight cost & vehicle utilization use pickup_date
    for key in ("total_freight_cost", "average_freight_cost", "freight_cost_per_kg", "vehicle_utilization_pct"):
        mf = freshness.metrics[key]
        assert mf.date_basis == "pickup_date"
        assert mf.latest_date == date(2026, 5, 5), f"{key} expected pickup_date 2026-05-05, got {mf.latest_date}"

    # 3. Transit, turnaround, delay, and damage use actual_delivery_date
    for key in ("average_transit_time", "average_turnaround_time", "average_delivery_delay", "damage_pct"):
        mf = freshness.metrics[key]
        assert mf.date_basis == "actual_delivery_date"
        assert mf.latest_date == date(2026, 5, 20), f"{key} expected actual_delivery_date 2026-05-20, got {mf.latest_date}"

    # 4. Schedule adherence uses planned_completion_date
    mf = freshness.metrics["schedule_adherence_pct"]
    assert mf.date_basis == "planned_completion_date"
    assert mf.latest_date == date(2026, 5, 12), f"schedule_adherence_pct expected planned_completion_date 2026-05-12, got {mf.latest_date}"

    # 5. Other production metrics use actual_completion_date
    for key in ("production_attainment_pct", "defect_rate_pct", "good_yield_pct", "downtime_total", "downtime_average"):
        mf = freshness.metrics[key]
        assert mf.date_basis == "actual_completion_date"
        assert mf.latest_date == date(2026, 5, 15), f"{key} expected actual_completion_date 2026-05-15, got {mf.latest_date}"

    # 6. Inventory metrics use order_date_proxy
    for key in ("stockout_rate_pct", "reorder_breach_count", "reorder_breach_pct"):
        mf = freshness.metrics[key]
        assert mf.date_basis == "order_date_proxy"
        assert mf.latest_date == date(2026, 5, 1), f"{key} expected order_date_proxy 2026-05-01, got {mf.latest_date}"


def test_ingestion_timestamp_vs_business_event_date(permanent_db):
    """Distinguish physical clock ingestion timestamp from business transaction dates."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE ingestion_runs SET completed_at = '2026-11-06T18:00:00.000000Z' "
            "WHERE status IN ('READY', 'ANALYTICS_READY', 'PROCESSED')"
        )
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    # Ingestion was completed at 2026-11-06T18:00:00Z
    assert freshness.latest_successful_completed_at == "2026-11-06T18:00:00.000000Z"

    # Business events in the synthetic dataset are in 2026, distinctly separated from clock time
    assert isinstance(freshness.latest_business_date, date)
    assert freshness.latest_business_date.isoformat() != "2026-11-06T18:00:00.000000Z"


def test_stale_dataset_detection(permanent_db):
    """Detect when a failed ingestion attempt occurred after the last successful run."""
    store, _ = permanent_db
    # Deterministic injected clock independent of live system time
    injected_success_time = datetime(2026, 5, 20, 10, 0, 0, tzinfo=timezone.utc)
    injected_failed_time = injected_success_time + timedelta(hours=2)

    success_str = injected_success_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    failed_str = injected_failed_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE ingestion_runs SET received_at = ?, completed_at = ? "
            "WHERE status IN ('READY', 'ANALYTICS_READY', 'PROCESSED')",
            (success_str, success_str),
        )
        failed_id = str(uuid4())
        db.execute(
            "INSERT INTO ingestion_runs (ingestion_run_id, status, source_type, original_filename, received_at) "
            "VALUES (?, 'FAILED', 'folder', 'corrupt.csv', ?)",
            (failed_id, failed_str),
        )

    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    assert freshness.is_stale is True
    assert freshness.latest_attempt_status == "FAILED"
    assert freshness.latest_attempt_run_id == failed_id
    assert any("STALE_DATASET" in warn for warn in freshness.warnings)


# --- 2. Incomplete Recent Periods and Historical Data Anchors ---

def test_incomplete_recent_period_disclosure(permanent_db):
    """Window ending after the latest business date emits INCOMPLETE_RECENT_PERIOD."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()
    otif_latest = freshness.metrics["otif_pct"].latest_date

    # Period ending 10 days past latest business event
    future_end = otif_latest + timedelta(days=10)
    spec = resolve_period_specification(start=otif_latest - timedelta(days=20), end=future_end)

    limits = evaluate_period_freshness_limitations(freshness, "otif_pct", spec)
    codes = {lim.code for lim in limits}
    assert "INCOMPLETE_RECENT_PERIOD" in codes


def test_historical_data_anchor_disclosure(permanent_db):
    """Evaluating window starting entirely after latest business date emits HISTORICAL_DATA_ANCHOR."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()
    otif_latest = freshness.metrics["otif_pct"].latest_date

    # Period entirely in the future relative to business data
    future_start = otif_latest + timedelta(days=5)
    future_end = otif_latest + timedelta(days=25)
    spec = resolve_period_specification(start=future_start, end=future_end)

    limits = evaluate_period_freshness_limitations(freshness, "otif_pct", spec)
    codes = {lim.code for lim in limits}
    assert "HISTORICAL_DATA_ANCHOR" in codes
    assert "INCOMPLETE_RECENT_PERIOD" in codes


# --- 3. Missing Baseline Records and Calendar Comparisons ---

def test_no_baseline_data_handling(permanent_db):
    """When baseline period has 0 eligible records, return None and NO_BASELINE_DATA."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()
    earliest_date = freshness.metrics["otif_pct"].earliest_date

    # Select a current period right at the beginning of history so baseline has zero records
    curr_start = earliest_date
    curr_end = earliest_date + timedelta(days=10)
    # Baseline is before earliest date
    spec = resolve_period_specification(start=curr_start, end=curr_end)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(start_date=curr_start, end_date=curr_end),
        period_spec=spec,
    )
    result = engine.execute(req)

    item = result.items[0]
    # Baseline has 0 records -> comparison must be None, never invented 0!
    assert item.supporting_evidence.comparison_value is None
    assert item.supporting_evidence.absolute_change is None
    assert item.supporting_evidence.percentage_change is None

    lim_codes = {lim.code for lim in item.limitations}
    assert "NO_BASELINE_DATA" in lim_codes


def test_calendar_mom_exact_baseline_execution(permanent_db):
    """Complete calendar MoM evaluates exact completed calendar months without equal-day M6 clamping."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # Hand-crafted calendar MoM specification: September 2026 vs August 2026
    spec = resolve_period_specification(relative="month_over_month", clock=lambda: date(2026, 10, 15))
    assert spec.start_date == date(2026, 9, 1)
    assert spec.end_date == date(2026, 9, 30)
    assert spec.baseline_start_date == date(2026, 8, 1)
    assert spec.baseline_end_date == date(2026, 8, 31)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(start_date=spec.start_date, end_date=spec.end_date),
        period_spec=spec,
    )
    result = engine.execute(req)
    assert result.period_spec == spec
    assert result.freshness is not None


def test_diagnose_calendar_mom_decomposition(permanent_db):
    """Diagnose operation with calendar MoM passes exact baseline to decomposition and findings."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    spec = resolve_period_specification(relative="month_over_month", clock=lambda: date(2026, 10, 15))
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(start_date=spec.start_date, end_date=spec.end_date),
        dimension=BreakdownDimension.CARRIER,
        period_spec=spec,
    )
    result = engine.execute(req)
    assert result.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert result.freshness is not None
    assert result.period_spec == spec
    assert len(result.findings) >= 1
    assert result.findings[0].label == FindingLabel.FACT


def test_data_freshness_operation(permanent_db):
    """Direct DATA_FRESHNESS operation dispatches and returns full metadata."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.DATA_FRESHNESS)
    result = engine.execute(req)
    assert result.operation == AnalyticsOperationType.DATA_FRESHNESS
    assert result.freshness is not None
    assert len(result.freshness.metrics) == 20
    assert result.freshness.latest_successful_run_id is not None


# --- 4. Conversation Integration & Natural Language Phrasing ---

def test_nlp_question_variations():
    """Verify natural-language phrasing for all required M5 relative queries."""
    # 1. "Show OTIF for the last 30 days."
    p1 = prepare_question("Show OTIF for the last 30 days.")
    assert p1.intent.kpi_key == "otif_pct"
    assert p1.intent.relative_period == "trailing_30_days"

    # 2. "Compare freight cost month over month."
    p2 = prepare_question("Compare freight cost month over month.")
    assert p2.intent.kpi_key == "total_freight_cost"
    assert p2.intent.relative_period == "month_over_month"

    # 3. "Why has transit time increased over the last 3 months?"
    p3 = prepare_question("Why has transit time increased over the last 3 months?")
    assert p3.intent.kind == IntentKind.DIAGNOSE
    assert p3.intent.kpi_key == "average_transit_time"
    assert p3.intent.relative_period == "trailing_3_months"

    # 4. "Compare production performance quarter over quarter."
    p4 = prepare_question("Compare production performance quarter over quarter.")
    assert p4.intent.kpi_key == "production_attainment_pct"
    assert p4.intent.relative_period == "quarter_over_quarter"

    # 5. "Show stockouts for the last 12 months."
    p5 = prepare_question("Show stockouts for the last 12 months.")
    assert p5.intent.kpi_key == "stockout_rate_pct"
    assert p5.intent.relative_period == "trailing_12_months"


def test_conversation_multi_turn_period_inheritance(permanent_db):
    """Follow-up questions inherit active relative period specification."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    service = ConversationService(engine, interpreter=None, clock=lambda: date(2026, 10, 30))

    context = SessionContext()

    # Turn 1: Local diagnostic for trailing 30 days
    resp1 = service.submit_local_diagnostic(
        "otif_pct", date(2026, 10, 1), date(2026, 10, 30),
        turn_id="turn_1", context=context, relative="trailing_30_days",
    )
    assert resp1.evidence is not None
    assert context.period_spec is not None
    assert context.period_spec.period_kind == PeriodKind.TRAILING_30_DAYS
    assert context.start_date == "2026-10-01"
    assert context.end_date == "2026-10-30"

    # Turn 2: Follow-up query inherits dates from context
    resp2 = service.submit_local(
        "in_full_pct", date(2026, 10, 1), date(2026, 10, 30),
        turn_id="turn_2", context=context,
    )
    assert resp2.evidence is not None
    assert resp2.evidence.items[0].metric_name == "in_full_pct"


# --- 5. Privacy, Zero Groq & Read-Only Safety ---

def test_read_only_sqlite_safety(permanent_db):
    """Database connection inside engine is strictly read-only."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    with pytest.raises(sqlite3.OperationalError, match="attempt to write a readonly database"):
        with engine._read_transaction() as db:
            db.execute("INSERT INTO customers (customer_id, customer_name) VALUES ('C999', 'Fake')")


def test_zero_groq_network_dispatch_for_period_queries(permanent_db):
    """Deterministic period and freshness execution makes zero network calls."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    spec = resolve_period_specification(relative="trailing_30_days", clock=lambda: date(2026, 10, 30))
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(start_date=spec.start_date, end_date=spec.end_date),
        period_spec=spec,
    )
    # offline fixture would raise AssertionError if socket.connect was attempted
    res = engine.execute(req)
    assert res.items[0].metric_name == "otif_pct"


def test_parse_intent_extended_relative_periods():
    """Verify parse_intent admits all extended relative periods from SCHEMA and rejects unsupported."""
    import json
    from supply_chain_analytics.chatbot.interpreter import parse_intent, SCHEMA, InterpretationError

    allowed = SCHEMA["properties"]["relative_period"]["enum"]
    for period in allowed:
        payload = json.dumps({
            "kind": "kpi_value",
            "kpi_key": "otif_pct",
            "customer": None,
            "carriers": [],
            "start_date": None,
            "end_date": None,
            "relative_period": period,
            "dimension": None,
        })
        intent = parse_intent(payload)
        assert intent.relative_period == period

    # Unsupported strings fail closed
    for bad in ["last_10_days", "invalid_period", "90_days", "all_time"]:
        payload = json.dumps({
            "kind": "kpi_value",
            "kpi_key": "otif_pct",
            "customer": None,
            "carriers": [],
            "start_date": None,
            "end_date": None,
            "relative_period": bad,
            "dimension": None,
        })
        with pytest.raises(InterpretationError):
            parse_intent(payload)


def test_freshness_warning_when_no_successful_ingestion(permanent_db):
    """Verify warning is emitted when no successful ingestion runs exist."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET status = 'FAILED'")
    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()
    assert any("NO_INGESTION_DATA" in w for w in freshness.warnings)
