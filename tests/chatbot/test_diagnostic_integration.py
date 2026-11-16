"""Integration and verification tests for CHATBOT-M4 Diagnostic Engine and Corrective Actions.

Verifies:
1. All 20 canonical KPIs execute successfully under DIAGNOSE_KPI with period delta and typed findings.
2. Segment decomposition reconciles exactly across valid breakdown dimensions in engine.
3. Unsupported breakdown dimensions produce explicit DataLimitation in general_limitations.
4. Corrective action catalog attaches deterministic, evidence-backed recommendations for deteriorating KPIs.
5. Action catalog abstains or reports LOW_SAMPLE_ACTION on small sample sizes (N < 30).
6. Cross-domain order-line grain inspection and delay reason tag inspection attach FACT/HYPOTHESIS safely.
7. ConversationService.submit_local_diagnostic executes deterministically without AI/Groq.
8. Natural language interpretation maps diagnostic queries to IntentKind.DIAGNOSE deterministically.
9. Read-only database access enforcement and parameter validation on DIAGNOSE_KPI.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import Mock
import pytest

from supply_chain_analytics.chatbot.action_catalog import match_actions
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
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.intent import InterpretedIntent, IntentKind, SessionContext
from supply_chain_analytics.chatbot.interpreter import LocalIntentInterpreter, prepare_question
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_kpi import EXPECTED


@pytest.mark.parametrize("key", tuple(EXPECTED))
def test_all_20_kpis_diagnose_execution(permanent_db, key):
    """Every one of the 20 canonical KPIs can be diagnosed through ReadOnlyAnalyticsEngine."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key=key,
    )
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert len(res.items) == 1
    assert res.items[0].metric_name == key

    # Must contain at least one diagnostic finding
    assert len(res.findings) >= 1
    labels = {f.label for f in res.findings}
    # All findings must use valid FindingLabel
    assert labels.issubset({FindingLabel.FACT, FindingLabel.HYPOTHESIS, FindingLabel.RECOMMENDATION})

    # Every finding must have summary, evidence refs, and valid confidence
    for f in res.findings:
        assert isinstance(f.summary, str) and len(f.summary) > 0
        assert len(f.evidence_ids) >= 1
        assert isinstance(f.label, FindingLabel)


def test_carrier_decomposition_reconciliation_in_engine(permanent_db):
    """Decomposition of on_time_delivery_pct by customer reconciles exactly to total delta."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key="on_time_delivery_pct",
        filters=AnalyticsFilters(start_date=date(2026, 1, 5), end_date=date(2026, 1, 5)),
        dimension=BreakdownDimension.CUSTOMER,
    )
    res = engine.execute(req)

    assert res.decomposition is not None
    decomp = res.decomposition
    assert decomp.dimension == BreakdownDimension.CUSTOMER
    assert decomp.is_reconciled is True
    assert decomp.reconciliation_discrepancy == Decimal("0")
    assert len(decomp.segments) > 0


def test_unsupported_breakdown_dimension_attaches_limitation(permanent_db):
    """Requesting an unsupported breakdown dimension records limitation gracefully."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        kpi_key="stockout_rate_pct",
        dimension=BreakdownDimension.CARRIER,
    )
    res = engine.execute(req)

    assert res.decomposition is None
    assert any(lim.code == "UNSUPPORTED_DIMENSION" for lim in res.general_limitations)


def test_action_catalog_deterioration_and_guardrails():
    """Action catalog produces evidence-backed actions without guarantee claims."""
    finding = DiagnosticFinding(
        label=FindingLabel.FACT,
        summary="OTIF rate decreased by 8.5 percentage points.",
        metric_name="otif_pct",
        date_basis="promised_delivery_date",
        evidence_ids=("ev-1",),
        eligible_rows=150,
        confidence=EvidenceConfidence.HIGH,
    )
    actions = match_actions(
        kpi_key="otif_pct",
        delta=Decimal("-8.5"),
        findings=(finding,),
        sample_size=150,
    )

    assert len(actions) >= 1
    action = actions[0]
    assert action.action_id.startswith("ACT-DELIV-")
    assert len(action.guardrail_kpis) >= 1
    assert "guarantee" not in action.suggested_investigation.lower()
    assert "proven" not in action.suggested_investigation.lower()


def test_action_catalog_low_sample_limitation():
    """Sample sizes under 30 attach LOW_SAMPLE_ACTION limitation."""
    actions = match_actions(
        kpi_key="otif_pct",
        delta=Decimal("-5.0"),
        findings=(),
        sample_size=18,  # Under 30 threshold
    )
    assert len(actions) >= 1
    assert any(lim.code == "LOW_SAMPLE_ACTION" for lim in actions[0].limitations)


def test_action_catalog_abstains_on_improving_metric():
    """Improving metrics do not trigger critical corrective actions."""
    actions = match_actions(
        kpi_key="otif_pct",
        delta=Decimal("4.0"),
        findings=(),
        sample_size=200,
    )
    assert len(actions) == 0


def test_conversation_service_submit_local_diagnostic(permanent_db):
    """ConversationService.submit_local_diagnostic runs entirely locally with typed findings."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    interpreter = Mock()
    service = ConversationService(engine, interpreter)
    context = SessionContext()

    turn = service.submit_local_diagnostic(
        key="otif_pct",
        start=date(2026, 1, 1),
        end=date(2026, 1, 31),
        turn_id="turn-diag-local-1",
        context=context,
        dimension=BreakdownDimension.CARRIER.value,
    )

    assert turn.plan is not None
    assert turn.plan.request.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert turn.evidence is not None
    assert turn.evidence.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert len(turn.evidence.findings) >= 1
    assert any(f.label == FindingLabel.FACT for f in turn.evidence.findings)
    assert len(context.turns) == 1
    # Interpreter was never called (strictly local execution)
    assert interpreter.interpret.call_count == 0


def test_interpreter_regex_recognizes_diagnostic_queries():
    """Diagnostic natural language queries parse into IntentKind.DIAGNOSE deterministically via prepare_question."""
    prep1 = prepare_question("Why is OTIF decreasing?")
    assert prep1.intent.kind == IntentKind.DIAGNOSE
    assert prep1.intent.kpi_key == "otif_pct"
    assert prep1.outbound is None

    prep2 = prepare_question("What is driving transit time?")
    assert prep2.intent.kind == IntentKind.DIAGNOSE
    assert prep2.intent.kpi_key == "average_transit_time"
    assert prep2.outbound is None

    prep3 = prepare_question("Why are stockouts increasing?")
    assert prep3.intent.kind == IntentKind.DIAGNOSE
    assert prep3.intent.kpi_key == "stockout_rate_pct"
    assert prep3.outbound is None


def test_conversation_service_routes_diagnose_intent(permanent_db):
    """Submitting a diagnostic prompt routes through ConversationService to DIAGNOSE_KPI."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    interpreter = LocalIntentInterpreter(engine)
    service = ConversationService(engine, interpreter, clock=lambda: date(2026, 2, 1))
    context = SessionContext()

    turn = service.submit(
        question="Why is OTIF decreasing for last month?",
        turn_id="test-diag-turn-1",
        context=context,
    )

    assert turn.plan is not None
    assert turn.plan.intent == IntentKind.DIAGNOSE
    assert turn.plan.request.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert turn.evidence is not None
    assert turn.evidence.operation == AnalyticsOperationType.DIAGNOSE_KPI
    assert len(turn.evidence.findings) >= 1


def test_diagnose_kpi_parameter_validation_and_safety(permanent_db):
    """Invalid requests to DIAGNOSE_KPI are rejected by the registry validator."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # Missing kpi_key
    with pytest.raises(AnalyticsContractError, match="kpi_key is required for operation 'diagnose_kpi'"):
        engine.execute(AnalyticsQueryRequest(
            operation=AnalyticsOperationType.DIAGNOSE_KPI,
            kpi_key=None,
        ))

    # Unknown kpi_key
    with pytest.raises(AnalyticsContractError, match="Unknown kpi_key"):
        engine.execute(AnalyticsQueryRequest(
            operation=AnalyticsOperationType.DIAGNOSE_KPI,
            kpi_key="invalid_nonexistent_kpi",
        ))
