"""Tests for code-generated evidence IDs, EvidenceBuilder, and EvidenceStore (PRD §16.2 & §16.5)."""
from datetime import date
from decimal import Decimal
import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    BreakdownDimension,
    CorrectiveActionItem,
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    EvidenceKind,
    FindingLabel,
    SegmentDecomposition,
    SupportingEvidence,
)
from supply_chain_analytics.chatbot.evidence import (
    EvidenceBuilder,
    EvidenceStore,
    TurnEvidenceRecord,
)
from supply_chain_analytics.chatbot.executor import (
    PlanExecutionResult,
    ToolExecutionResult,
)
from supply_chain_analytics.chatbot.gateway import TurnContext


def test_evidence_id_sequential_generation() -> None:
    """Evidence IDs must be sequential strings (E1, E2, ...) generated deterministically by code."""
    turn = TurnContext(turn_id="turn_test_001")
    step_res = ToolExecutionResult(
        tool="kpi_value",
        args={"kpi_key": "otif_pct"},
        status="SUCCESS",
        items=(
            AnalyticsEvidenceItem(
                metric_name="OTIF %",
                calculated_value=Decimal("94.50"),
                unit="%",
                date_basis="promised_delivery_date",
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
                supporting_evidence=SupportingEvidence(eligible_rows=100, excluded_rows=2),
            ),
            AnalyticsEvidenceItem(
                metric_name="On-Time Delivery %",
                calculated_value=Decimal("96.00"),
                unit="%",
                date_basis="promised_delivery_date",
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
                supporting_evidence=SupportingEvidence(eligible_rows=100, excluded_rows=2),
            ),
        ),
    )
    exec_result = PlanExecutionResult(
        is_success=True,
        step_results=(step_res,),
    )

    builder = EvidenceBuilder()
    store = builder.build(exec_result, turn_context=turn)

    assert isinstance(store, EvidenceStore)
    assert len(store) == 2
    assert store.evidence_ids == ("E1", "E2")

    e1 = store.get("E1")
    assert e1 is not None
    assert e1.evidence_id == "E1"
    assert e1.turn_id == "turn_test_001"
    assert e1.source_step == 0
    assert e1.source_tool == "kpi_value"
    assert e1.metric_name == "OTIF %"
    assert e1.value == Decimal("94.50")
    assert e1.unit == "%"
    assert e1.period_start == date(2026, 1, 1)
    assert e1.period_end == date(2026, 1, 31)
    assert e1.is_supported is True

    e2 = store.get("E2")
    assert e2 is not None
    assert e2.evidence_id == "E2"
    assert e2.metric_name == "On-Time Delivery %"
    assert e2.value == Decimal("96.00")


def test_evidence_store_lookups_and_serialization() -> None:
    """EvidenceStore provides lookups by ID, KPI, and compact representation within size bounds."""
    turn = TurnContext(turn_id="turn_test_002")
    step_res = ToolExecutionResult(
        tool="kpi_value",
        args={"kpi_key": "damage_pct"},
        status="SUCCESS",
        items=(
            AnalyticsEvidenceItem(
                metric_name="Damage %",
                calculated_value=Decimal("1.25"),
                unit="%",
                date_basis="actual_delivery_date",
                period_start=date(2026, 2, 1),
                period_end=date(2026, 2, 28),
            ),
        ),
    )
    exec_result = PlanExecutionResult(is_success=True, step_results=(step_res,))
    builder = EvidenceBuilder()
    store = builder.build(exec_result, turn_context=turn)

    assert store.has_evidence is True
    assert store.get("E1") is not None
    assert store.get("E99") is None

    # Serialization for LLM context
    prompt_payload = store.format_for_context()
    assert "E1" in prompt_payload
    assert "Damage %" in prompt_payload
    assert "1.25" in prompt_payload
    assert store.total_bytes <= 16384


from supply_chain_analytics.chatbot.action_catalog import match_actions
from supply_chain_analytics.chatbot.contracts import (
    AnalyticsOperationType,
    AnalyticsQueryResult,
    BreakdownDimension,
    CorrectiveActionItem,
    DecompositionResult,
    DiagnosticFinding,
    FindingLabel,
    SegmentDecomposition,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.chatbot.evidence import (
    CandidateClaim,
    EvidenceValidationInput,
    EvidenceValidationResult,
    EvidenceValidator,
)


def test_diagnose_kpi_extraction_and_action_catalog_wiring() -> None:
    """EvidenceBuilder extracts facts, decompositions, and action_catalog items with correct support status."""
    turn = TurnContext(turn_id="turn_diag_001")

    # Diagnostic findings: one FACT, one HYPOTHESIS
    fact_finding = DiagnosticFinding(
        label=FindingLabel.FACT,
        summary="OTIF dropped by -6.20 percentage points vs baseline.",
        metric_name="otif_pct",
        date_basis="promised_delivery_date",
        evidence_ids=("hist_1",),
        eligible_rows=150,
    )
    hypothesis_finding = DiagnosticFinding(
        label=FindingLabel.HYPOTHESIS,
        summary="Carrier split lines might have contributed to transit delays.",
        metric_name="otif_pct",
        date_basis="promised_delivery_date",
        evidence_ids=("hist_2",),
        eligible_rows=40,
    )

    # Segment decomposition
    decomp = DecompositionResult(
        kpi_key="otif_pct",
        dimension=BreakdownDimension.CARRIER,
        current_value=Decimal("88.00"),
        baseline_value=Decimal("94.20"),
        total_change=Decimal("-6.20"),
        segments=(
            SegmentDecomposition(
                segment_value="FastFreight",
                current_numerator=Decimal(80),
                current_denominator=Decimal(100),
                baseline_numerator=Decimal(90),
                baseline_denominator=Decimal(100),
                current_rate=Decimal("80.00"),
                baseline_rate=Decimal("90.00"),
                rate_change=Decimal("-10.00"),
                numerator_effect=Decimal("-6.00"),
                denominator_effect=Decimal("0.00"),
                total_effect=Decimal("-6.00"),
            ),
        ),
        sum_numerator_effects=Decimal("-6.00"),
        sum_denominator_effects=Decimal("0.00"),
        reconciled_change=Decimal("-6.00"),
        reconciliation_discrepancy=Decimal("0.00"),
        is_reconciled=True,
    )

    # Corrective action directly from action_catalog
    actions = match_actions(
        kpi_key="otif_pct",
        delta=Decimal("-6.20"),
        findings=[fact_finding],
        decomposition=decomp,
        sample_size=150,
    )
    assert len(actions) > 0

    query_res = AnalyticsQueryResult(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        filters_applied=AnalyticsFilters(),
        items=(),
        findings=(fact_finding, hypothesis_finding),
        decomposition=decomp,
        actions=actions,
    )

    step_res = ToolExecutionResult(
        tool="diagnose_kpi",
        args={"kpi_key": "otif_pct", "dimension": "carrier"},
        status="SUCCESS",
        raw_payload=query_res,
    )

    exec_result = PlanExecutionResult(is_success=True, step_results=(step_res,))
    builder = EvidenceBuilder()
    store = builder.build(exec_result, turn_context=turn)

    # 4 items generated: FACT finding, HYPOTHESIS finding, 1 decomposition segment, >=1 actions
    assert len(store) >= 4

    # Verify FACT finding: is_supported must be True
    e1 = store.get("E1")
    assert e1 is not None
    assert e1.evidence_kind == "FACT"
    assert e1.is_supported is True
    assert "dropped by -6.20" in str(e1.value)

    # Verify HYPOTHESIS finding: is_supported must be False
    e2 = store.get("E2")
    assert e2 is not None
    assert e2.evidence_kind == "HYPOTHESIS"
    assert e2.is_supported is False

    # Verify Decomposition segment: is_supported must be True
    e3 = store.get("E3")
    assert e3 is not None
    assert e3.evidence_kind == "DECOMPOSITION"
    assert e3.is_supported is True
    assert e3.dimension_value == "FastFreight"

    # Verify Action item: kind must be RECOMMENDATION, is_supported must be True
    e4 = store.get("E4")
    assert e4 is not None
    assert e4.evidence_kind == "RECOMMENDATION"
    assert e4.is_supported is True
    assert "action_id" in e4.details


def test_evidence_validator_valid_claims_pass() -> None:
    """Claims citing existing, valid evidence matching entity and period pass validation."""
    turn = TurnContext(turn_id="turn_val_001")
    step_res = ToolExecutionResult(
        tool="kpi_value",
        args={"kpi_key": "damage_pct", "customer": "Acme Corp"},
        status="SUCCESS",
        items=(
            AnalyticsEvidenceItem(
                metric_name="Damage %",
                calculated_value=Decimal("1.20"),
                unit="%",
                date_basis="actual_delivery_date",
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
            ),
        ),
    )
    exec_result = PlanExecutionResult(is_success=True, step_results=(step_res,))
    store = EvidenceBuilder().build(exec_result, turn_context=turn)

    claim = CandidateClaim(
        claim_id="C1",
        evidence_ids=("E1",),
        kpi_key="damage_pct",
        entity_mentions=("Acme Corp",),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
    )

    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(
            claims=[claim],
            evidence_store=store,
            turn_context=turn,
            expected_entities={"customer": "Acme Corp"},
            expected_period_start=date(2026, 1, 1),
            expected_period_end=date(2026, 1, 31),
        )
    )

    assert result.is_valid is True
    assert len(result.validated_claims) == 1
    assert len(result.rejected_claims) == 0
    assert len(result.error_codes) == 0


def test_evidence_validator_unknown_evidence_id() -> None:
    """Citing an unknown evidence ID fails validation with UNKNOWN_EVIDENCE_ID."""
    turn = TurnContext(turn_id="turn_val_002")
    exec_result = PlanExecutionResult(is_success=True, step_results=())
    store = EvidenceBuilder().build(exec_result, turn_context=turn)

    claim = CandidateClaim(claim_id="C1", evidence_ids=("E99",))
    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[claim], evidence_store=store, turn_context=turn)
    )

    assert result.is_valid is False
    assert len(result.rejected_claims) == 1
    assert "UNKNOWN_EVIDENCE_ID" in result.error_codes
    assert "E99" in (result.feedback_for_model or "")


def test_evidence_validator_cross_turn_leak() -> None:
    """Citing evidence from another turn is rejected with CROSS_TURN_EVIDENCE_LEAK."""
    turn_1 = TurnContext(turn_id="turn_prev_100")
    turn_2 = TurnContext(turn_id="turn_curr_200")

    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn_1.turn_id,  # Owned by prior turn!
        source_step=0,
        source_tool="kpi_value",
        metric_name="OTIF %",
        value=Decimal("90.0"),
        unit="%",
    )
    store = EvidenceStore(records=(rec,))

    claim = CandidateClaim(claim_id="C1", evidence_ids=("E1",))
    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[claim], evidence_store=store, turn_context=turn_2)
    )

    assert result.is_valid is False
    assert "CROSS_TURN_EVIDENCE_LEAK" in result.error_codes


def test_evidence_validator_entity_and_period_mismatch() -> None:
    """Entity or period mismatch between claim/question and evidence is rejected."""
    turn = TurnContext(turn_id="turn_val_003")
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn.turn_id,
        source_step=0,
        source_tool="kpi_value",
        metric_name="Damage %",
        value=Decimal("1.5"),
        unit="%",
        filters={"customer": "Beta Industries"},
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
    )
    store = EvidenceStore(records=(rec,))

    # Question asked for Acme Corp, but evidence is for Beta Industries
    claim = CandidateClaim(claim_id="C1", evidence_ids=("E1",), entity_mentions=("Acme Corp",))
    validator = EvidenceValidator()
    res_entity = validator.validate(
        EvidenceValidationInput(
            claims=[claim],
            evidence_store=store,
            turn_context=turn,
            expected_entities={"customer": "Acme Corp"},
        )
    )
    assert res_entity.is_valid is False
    assert "ENTITY_MISMATCH" in res_entity.error_codes

    # Period mismatch: asked for Feb 2026, evidence is Jan 2026
    claim_period = CandidateClaim(
        claim_id="C2",
        evidence_ids=("E1",),
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
    )
    res_period = validator.validate(
        EvidenceValidationInput(
            claims=[claim_period],
            evidence_store=store,
            turn_context=turn,
            expected_period_start=date(2026, 2, 1),
            expected_period_end=date(2026, 2, 28),
        )
    )
    assert res_period.is_valid is False
    assert "PERIOD_MISMATCH" in res_period.error_codes


def test_evidence_validator_causal_support_guardrail() -> None:
    """Definitive causal claims cannot cite hypothetical or unsupported findings."""
    turn = TurnContext(turn_id="turn_val_004")
    # Hypothesis finding is_supported=False
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn.turn_id,
        source_step=0,
        source_tool="diagnose_kpi",
        metric_name="OTIF %",
        value="Split lines might explain delay",
        unit="",
        evidence_kind="HYPOTHESIS",
        is_supported=False,
    )
    store = EvidenceStore(records=(rec,))

    # Claim makes definitive causal assertion
    causal_claim = CandidateClaim(
        claim_id="C1",
        evidence_ids=("E1",),
        claim_type="CAUSE",
        is_causal=True,
    )

    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[causal_claim], evidence_store=store, turn_context=turn)
    )

    assert result.is_valid is False
    assert "UNSUPPORTED_CAUSAL_CLAIM" in result.error_codes
    assert "hypothetical" in (result.feedback_for_model or "").lower() or "supported" in (result.feedback_for_model or "").lower()


def test_evidence_validator_action_catalog_enforcement() -> None:
    """Action claims must cite verified recommendations from action_catalog."""
    turn = TurnContext(turn_id="turn_val_005")
    # Metric record, NOT an action recommendation
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn.turn_id,
        source_step=0,
        source_tool="kpi_value",
        metric_name="OTIF %",
        value=Decimal("85.0"),
        unit="%",
        evidence_kind="METRIC",
    )
    store = EvidenceStore(records=(rec,))

    action_claim = CandidateClaim(
        claim_id="C1",
        evidence_ids=("E1",),
        claim_type="ACTION",
    )

    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[action_claim], evidence_store=store, turn_context=turn)
    )

    assert result.is_valid is False
    assert "UNAUTHORIZED_ACTION" in result.error_codes


def test_evidence_validator_partial_partitioning_and_data_limitation() -> None:
    """Valid claims pass while rejected claims generate DataLimitation ('information not available in data')."""
    turn = TurnContext(turn_id="turn_val_006")
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn.turn_id,
        source_step=0,
        source_tool="kpi_value",
        metric_name="OTIF %",
        value=Decimal("95.0"),
        unit="%",
        kpi_key="otif_pct",
    )
    store = EvidenceStore(records=(rec,))

    valid_claim = CandidateClaim(claim_id="C1", evidence_ids=("E1",), kpi_key="otif_pct")
    invalid_claim = CandidateClaim(claim_id="C2", evidence_ids=("E99",), kpi_key="damage_pct")

    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[valid_claim, invalid_claim], evidence_store=store, turn_context=turn)
    )

    assert result.is_valid is False
    assert len(result.validated_claims) == 1
    assert result.validated_claims[0].claim_id == "C1"
    assert len(result.rejected_claims) == 1
    assert result.rejected_claims[0][0].claim_id == "C2"

    # Limitations should contain MISSING_EVIDENCE indicating info not available
    limitation_codes = [lim.code for lim in result.limitations]
    assert "MISSING_EVIDENCE" in limitation_codes
    assert any("not available in data" in lim.impact.lower() for lim in result.limitations)


from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.diagnostic_recipes import DIAGNOSTIC_RECIPES
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_kpi import EXPECTED


def test_evidence_builder_truncation_when_exceeding_16kb() -> None:
    """When evidence exceeds 16 KB, records are truncated and TRUNCATED_EVIDENCE_SIZE limitation is attached."""
    turn = TurnContext(turn_id="turn_trunc_001")
    # Generate 500 items to easily exceed 16 KB
    large_items = tuple(
        AnalyticsEvidenceItem(
            metric_name=f"Metric_{i}" * 5,
            calculated_value=Decimal(f"{i}.12345"),
            unit="units",
            date_basis="promised_delivery_date",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
        )
        for i in range(500)
    )
    step_res = ToolExecutionResult(
        tool="kpi_value",
        args={"kpi_key": "damage_pct"},
        status="SUCCESS",
        items=large_items,
    )
    exec_result = PlanExecutionResult(is_success=True, step_results=(step_res,))
    builder = EvidenceBuilder()
    store = builder.build(exec_result, turn_context=turn)

    assert store.total_bytes <= 16384
    assert len(store) < 500
    lim_codes = [lim.code for lim in store.limitations]
    assert "TRUNCATED_EVIDENCE_SIZE" in lim_codes


def test_all_20_kpis_diagnostic_wiring_in_evidence_builder(permanent_db) -> None:
    """All 20 canonical KPIs execute diagnosis and produce valid evidence records through EvidenceBuilder."""
    store_db, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store_db)
    builder = EvidenceBuilder()
    turn = TurnContext(turn_id="turn_all_20_diag")

    for kpi_key in EXPECTED:
        query_req = AnalyticsQueryRequest(
            operation=AnalyticsOperationType.DIAGNOSE_KPI,
            kpi_key=kpi_key,
        )
        query_res = engine.execute(query_req)
        assert query_res.operation == AnalyticsOperationType.DIAGNOSE_KPI

        step_res = ToolExecutionResult(
            tool="diagnose_kpi",
            args={"kpi_key": kpi_key},
            status="SUCCESS",
            items=query_res.items,
            limitations=query_res.general_limitations,
            raw_payload=query_res,
        )
        plan_res = PlanExecutionResult(is_success=True, step_results=(step_res,))
        evidence_store = builder.build(plan_res, turn_context=turn)

        assert evidence_store.has_evidence is True
        assert len(evidence_store) >= 1
        # Every record must have evidence_id starting with 'E'
        for rec in evidence_store:
            assert rec.evidence_id.startswith("E")
            assert rec.turn_id == "turn_all_20_diag"
            assert rec.source_tool == "diagnose_kpi"
            # Root item or fact finding must be supported
            if rec.evidence_kind in ("METRIC", "FACT"):
                assert rec.is_supported is True


def test_evidence_validator_kpi_mismatch() -> None:
    """Claim specifying a KPI different from evidence KPI is rejected with KPI_MISMATCH."""
    turn = TurnContext(turn_id="turn_val_kpi_001")
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id=turn.turn_id,
        source_step=0,
        source_tool="kpi_value",
        metric_name="OTIF %",
        value=Decimal("92.5"),
        unit="%",
        kpi_key="otif_pct",
    )
    store = EvidenceStore(records=(rec,))

    # Claim states it's about damage_pct, but E1 is otif_pct
    claim = CandidateClaim(
        claim_id="C1",
        evidence_ids=("E1",),
        kpi_key="damage_pct",
    )
    validator = EvidenceValidator()
    result = validator.validate(
        EvidenceValidationInput(claims=[claim], evidence_store=store, turn_context=turn)
    )

    assert result.is_valid is False
    assert "KPI_MISMATCH" in result.error_codes
    assert "KPI 'damage_pct' does not match evidence KPI 'otif_pct'" in (result.feedback_for_model or "")


# --- AGENT-FIX-P1B follow-up P1-02: wrong-scope (unfiltered) evidence for an entity question ---

def _scope_record(tool="kpi_value", filters=None, dimension=None, dimension_value=None):
    return TurnEvidenceRecord(
        evidence_id="E1",
        turn_id="turn_scope",
        source_step=0,
        source_tool=tool,
        metric_name="OTIF Rate",
        value=Decimal("90.0"),
        unit="%",
        kpi_key="otif_pct",
        filters=filters if filters is not None else {},
        dimension=dimension,
        dimension_value=dimension_value,
    )


def _scope_validate(rec, expected):
    turn = TurnContext(turn_id="turn_scope")
    return EvidenceValidator().validate(
        EvidenceValidationInput(
            claims=[CandidateClaim(claim_id="C1", evidence_ids=("E1",))],
            evidence_store=EvidenceStore(records=(rec,)),
            turn_context=turn,
            expected_entities=expected,
        )
    )


@pytest.mark.parametrize("filters", [{}, {"kpi_key": "otif_pct"}, {"customer": None}])
def test_evidence_validator_rejects_unscoped_evidence_when_customer_expected(filters) -> None:
    res = _scope_validate(_scope_record(filters=filters), {"customer": "C1"})
    assert res.is_valid is False
    assert res.error_codes == ("ENTITY_MISMATCH",)
    assert "C1" not in (res.feedback_for_model or "")


def test_evidence_validator_unscoped_evidence_valid_without_expected_entity() -> None:
    assert _scope_validate(_scope_record(), {}).is_valid is True


def test_evidence_validator_customer_scoped_evidence_matches_expected_customer() -> None:
    assert _scope_validate(_scope_record(filters={"customer": "C1"}), {"customer": "C1"}).is_valid is True


@pytest.mark.parametrize("tool", ["entity_lookup", "data_freshness"])
def test_evidence_validator_exempts_tools_where_customer_filter_is_not_applicable(tool) -> None:
    assert _scope_validate(_scope_record(tool=tool), {"customer": "C1"}).is_valid is True


@pytest.mark.parametrize(
    ("tool", "dimension"),
    [("customer_delay_ranking", "customer"), ("customer_freight_ranking", "customer"), ("kpi_breakdown", "customer")],
)
def test_evidence_validator_customer_row_must_be_the_expected_customer(tool, dimension) -> None:
    matching = _scope_record(tool=tool, dimension=dimension, dimension_value="C1")
    other = _scope_record(tool=tool, dimension=dimension, dimension_value="C2")
    assert _scope_validate(matching, {"customer": "C1"}).is_valid is True
    res = _scope_validate(other, {"customer": "C1"})
    assert res.is_valid is False
    assert res.error_codes == ("ENTITY_MISMATCH",)
    assert "C1" not in (res.feedback_for_model or "") and "C2" not in (res.feedback_for_model or "")


def test_evidence_validator_customer_row_without_dimension_value_is_rejected() -> None:
    rec = _scope_record(tool="customer_delay_ranking", dimension="customer", dimension_value=None)
    assert _scope_validate(rec, {"customer": "C1"}).error_codes == ("ENTITY_MISMATCH",)


# --- AGENT-FIX-P1B P1-04: a customer/carrier filter only scopes tools that honour it ---

def test_evidence_validator_ignores_customer_filter_on_customer_ranking_tool() -> None:
    rec = _scope_record(tool="customer_delay_ranking", filters={"customer": "C1"}, dimension="customer", dimension_value="C2")
    res = _scope_validate(rec, {"customer": "C1"})
    assert res.error_codes == ("ENTITY_MISMATCH",)
    assert "C1" not in (res.feedback_for_model or "") and "C2" not in (res.feedback_for_model or "")


def test_evidence_validator_customer_ranking_row_matching_expected_valid_despite_filter() -> None:
    rec = _scope_record(tool="customer_delay_ranking", filters={"customer": "C1"}, dimension="customer", dimension_value="C1")
    assert _scope_validate(rec, {"customer": "C1"}).is_valid is True


def test_evidence_validator_ignores_customer_filter_on_non_scopable_tool() -> None:
    rec = _scope_record(tool="supply_chain_summary", filters={"customer": "C1"})
    assert _scope_validate(rec, {"customer": "C1"}).error_codes == ("ENTITY_MISMATCH",)


def test_evidence_validator_scopable_tool_with_matching_customer_filter_valid() -> None:
    assert _scope_validate(_scope_record(tool="kpi_trend", filters={"customer": "C1"}), {"customer": "C1"}).is_valid is True


def test_evidence_validator_scopable_tool_with_conflicting_customer_filter_rejected() -> None:
    res = _scope_validate(_scope_record(tool="kpi_trend", filters={"customer": "C2"}), {"customer": "C1"})
    assert res.error_codes == ("ENTITY_MISMATCH",)


def test_evidence_validator_ignores_carrier_filter_on_tool_without_carrier_argument() -> None:
    rec = _scope_record(tool="route_analysis", filters={"carriers": ["K1"]})
    assert _scope_validate(rec, {"carrier": "K1"}).error_codes == ("ENTITY_MISMATCH",)
