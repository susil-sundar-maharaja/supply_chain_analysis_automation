"""Tests for AGENT-M4 PlanExecutor, Tool Contracts, Step Caps, and Size Bounds."""
from __future__ import annotations

import pytest

from supply_chain_analytics.chatbot.executor import (
    PlanExecutionInput,
    PlanExecutor,
    TOOL_ALLOWLIST,
    TOOL_REGISTRY,
)
from supply_chain_analytics.chatbot.gateway import (
    ToolBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.intent import IntentKind
from supply_chain_analytics.chatbot.planner import (
    PlanStep,
    PlannerInterpretation,
    PlannerPlan,
)
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401




def test_turn_context_tool_step_budget_enforcement() -> None:
    tracker = TurnContext(turn_id="turn-exec-1", max_tool_steps=8)
    assert tracker.max_tool_steps == 8
    assert tracker.tool_step_count == 0

    for _ in range(8):
        tracker.record_tool_step()
    assert tracker.tool_step_count == 8

    # 9th tool step must raise ToolBudgetExceededError
    with pytest.raises(ToolBudgetExceededError, match="hard cap of 8 tool steps"):
        tracker.record_tool_step()


def test_tool_registry_allowlist_contains_only_approved_tools() -> None:
    expected_tools = {
        "kpi_value",
        "kpi_bundle",
        "kpi_trend",
        "kpi_breakdown",
        "all_kpi_trends",
        "carrier_metrics",
        "entity_lookup",
        "compare_carriers",
        "diagnose_kpi",
        "data_freshness",
        "carrier_ranking",
        "route_analysis",
        "customer_delay_ranking",
        "customer_freight_ranking",
        "supply_chain_summary",
        "recommend_carrier",
        "compare_periods",
    }
    assert TOOL_ALLOWLIST == expected_tools
    assert set(TOOL_REGISTRY.keys()) == expected_tools
    # Strict safety invariant: no SQL or write tools
    assert "sql" not in TOOL_ALLOWLIST
    assert "raw_query" not in TOOL_ALLOWLIST
    assert "write_database" not in TOOL_ALLOWLIST


def test_plan_executor_rejects_unknown_tool_with_llm_fault() -> None:
    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.UNSUPPORTED,
            entities={},
        ),
        plan=(PlanStep(tool="arbitrary_unapproved_tool", args={}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-2"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "UNKNOWN_TOOL"
    assert "arbitrary_unapproved_tool" in (result.error_message or "")
    assert result.feedback_for_model is not None


def test_plan_executor_enforces_plan_step_cap_5() -> None:
    executor = PlanExecutor()
    six_steps = tuple(
        PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct"}) for _ in range(6)
    )
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=six_steps,
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-3"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "PLAN_STEP_LIMIT_EXCEEDED"
    assert "5" in (result.error_message or "")


def test_plan_executor_enforces_turn_tool_step_cap_8() -> None:
    executor = PlanExecutor()
    # Simulate a turn that already consumed 6 tool steps
    turn_ctx = TurnContext(turn_id="turn-exec-4", max_tool_steps=8, tool_step_count=6)
    # A plan with 3 steps would exceed the 8-step turn hard cap (6 + 3 = 9 > 8)
    three_steps = tuple(
        PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct"}) for _ in range(3)
    )
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=three_steps,
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=turn_ctx,
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "TURN_TOOL_BUDGET_EXCEEDED"
    assert "8" in (result.error_message or "")


def test_token_translation_resolves_tokens_to_database_ids() -> None:
    catalog = TokenCatalog()
    catalog.register_customer("C-01", "Acme Corp")
    catalog.register_carrier("CAR-01", "Apex Transit")

    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"customer": "CUST_1", "carriers": ["CARR_1"]},
        ),
        plan=(
            PlanStep(
                tool="kpi_value",
                args={"kpi_key": "otif_pct", "customer": "CUST_1", "carriers": ["CARR_1"]},
            ),
        ),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=catalog,
        turn_context=TurnContext(turn_id="turn-exec-5"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is True
    assert len(result.step_results) == 1
    step_res = result.step_results[0]
    # Tokens must be resolved to database IDs in args passed to tool
    assert step_res.args["customer"] == "C-01"
    assert step_res.args["carriers"] == ["CAR-01"]


def test_unresolved_customer_token_returns_llm_fault() -> None:
    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"customer": "CUST_99"},
        ),
        plan=(
            PlanStep(
                tool="kpi_value",
                args={"kpi_key": "otif_pct", "customer": "CUST_99"},
            ),
        ),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),  # Empty catalog has no CUST_99
        turn_context=TurnContext(turn_id="turn-exec-6"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "UNRESOLVED_TOKEN"
    assert "CUST_99" in (result.error_message or "")


def test_unresolved_carrier_token_returns_llm_fault() -> None:
    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"carriers": ["CARR_99"]},
        ),
        plan=(
            PlanStep(
                tool="kpi_value",
                args={"kpi_key": "otif_pct", "carriers": ["CARR_99"]},
            ),
        ),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-7"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "UNRESOLVED_TOKEN"
    assert "CARR_99" in (result.error_message or "")


def test_sql_injection_in_args_returns_structured_fault() -> None:
    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"customer": "CUST_1"},
        ),
        plan=(
            PlanStep(
                tool="kpi_value",
                args={"kpi_key": "otif_pct", "customer": "'; DROP TABLE orders; --"},
            ),
        ),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-8"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "INVALID_ARGUMENT"
    assert "SQL" in (result.feedback_for_model or "")


def test_plan_executor_executes_kpi_value_with_engine(permanent_db) -> None:
    store, _ = permanent_db
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

    engine = ReadOnlyAnalyticsEngine(store)
    executor = PlanExecutor(engine=engine)

    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=(PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct"}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-9"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is True
    assert len(result.step_results) == 1
    step_res = result.step_results[0]
    assert step_res.status == "SUCCESS"
    assert len(step_res.items) == 1
    assert step_res.items[0].metric_name == "otif_pct"
    assert step_res.items[0].calculated_value is not None
    assert step_res.is_no_data is False


def test_plan_executor_handles_no_data_kpi_value(permanent_db) -> None:
    store, _ = permanent_db
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

    engine = ReadOnlyAnalyticsEngine(store)
    executor = PlanExecutor(engine=engine)

    # Filter for customer C-999 which has 0 rows
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=(PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct", "customer": "NONEXISTENT_CUST"}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-10"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is True
    assert result.is_no_data is True
    step_res = result.step_results[0]
    assert step_res.status == "NO_DATA"
    assert step_res.is_no_data is True
    assert any(lim.code == "NO_DATA" for lim in step_res.limitations)
    assert any("Information not available" in lim.description for lim in step_res.limitations)


def test_plan_executor_truncates_groups_to_top_20(permanent_db) -> None:
    store, _ = permanent_db
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
    from supply_chain_analytics.chatbot.contracts import AnalyticsEvidenceItem, AnalyticsOperationType, AnalyticsQueryResult, SupportingEvidence
    from decimal import Decimal

    # Create an engine subclass or mock breakdown to return 25 groups
    class MockEngine(ReadOnlyAnalyticsEngine):
        def execute_kpi_breakdown(self, request):
            items = tuple(
                AnalyticsEvidenceItem(
                    metric_name="otif_pct",
                    calculated_value=Decimal(f"{90 - i}.0"),
                    unit="%",
                    date_basis="promised_delivery_date",
                    supporting_evidence=SupportingEvidence(
                        eligible_rows=100 - i,
                        cohort_info={"group_key": f"Customer_{i}", "group_value": f"Customer_{i}"},
                    ),
                )
                for i in range(25)
            )
            return AnalyticsQueryResult(
                operation=AnalyticsOperationType.KPI_BREAKDOWN,
                filters_applied=request.filters,
                items=items,
            )

    engine = MockEngine(store)
    executor = PlanExecutor(engine=engine)

    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.BREAKDOWN,
            entities={"kpi_key": "otif_pct", "dimension": "customer"},
        ),
        plan=(PlanStep(tool="kpi_breakdown", args={"kpi_key": "otif_pct", "dimension": "customer"}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-11"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is True
    step_res = result.step_results[0]
    # Capped at top 20 groups
    assert len(step_res.items) == 20
    assert any(lim.code == "TRUNCATED_GROUPS" for lim in step_res.limitations)
    assert any("top 20" in lim.description for lim in step_res.limitations)


def test_plan_executor_truncates_evidence_when_exceeding_16kb() -> None:
    executor = PlanExecutor()
    from supply_chain_analytics.chatbot.contracts import AnalyticsEvidenceItem, SupportingEvidence
    from decimal import Decimal

    # Create dummy results whose serialized length exceeds 16,384 bytes
    huge_items = tuple(
        AnalyticsEvidenceItem(
            metric_name="freight_cost_per_kg",
            calculated_value=Decimal("123.4567"),
            unit="INR/kg",
            date_basis="shipment_date",
            supporting_evidence=SupportingEvidence(
                eligible_rows=1000,
                cohort_info={"data": "x" * 1000, "idx": i},
            ),
        )
        for i in range(20)
    )
    from supply_chain_analytics.chatbot.executor import ToolExecutionResult
    step_res = ToolExecutionResult(
        tool="kpi_breakdown",
        args={"kpi_key": "freight_cost_per_kg", "dimension": "customer"},
        status="SUCCESS",
        items=huge_items,
    )
    size, lims = executor._enforce_size_limit([step_res], [])
    assert size <= 16_384
    assert any(l.code == "TRUNCATED_EVIDENCE_SIZE" for l in lims)


def test_system_fault_sanitization() -> None:
    from unittest.mock import MagicMock
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

    # Mock engine that crashes with an internal database error containing paths and SQL
    bad_engine = MagicMock(spec=ReadOnlyAnalyticsEngine)
    bad_engine.execute.side_effect = RuntimeError(
        "OperationalError: database disk image is malformed in /home/susil/SupplyChainAnalytics/database/app.sqlite at SELECT * FROM orders"
    )
    executor = PlanExecutor(engine=bad_engine)

    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=(PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct"}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-12"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "SYSTEM_FAULT"
    assert result.user_fallback_message == "A temporary system error occurred. Please try again later."

    # Critical security invariant: NEVER leak paths, SQL, or raw exception strings
    for text in (result.user_fallback_message, result.error_message, result.feedback_for_model):
        if text:
            assert "/home/susil" not in text
            assert "SELECT" not in text
            assert "app.sqlite" not in text
            assert "malformed" not in text


def test_plan_executor_executes_multi_step_plan(permanent_db) -> None:
    store, _ = permanent_db
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

    engine = ReadOnlyAnalyticsEngine(store)
    executor = PlanExecutor(engine=engine)

    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "otif_pct"},
        ),
        plan=(
            PlanStep(tool="kpi_value", args={"kpi_key": "otif_pct"}),
            PlanStep(tool="kpi_trend", args={"kpi_key": "otif_pct", "interval": "month"}),
            PlanStep(tool="kpi_breakdown", args={"kpi_key": "otif_pct", "dimension": "product_category"}),
        ),
    )
    turn_ctx = TurnContext(turn_id="turn-exec-13", max_tool_steps=8, tool_step_count=0)
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=turn_ctx,
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is True
    assert len(result.step_results) == 3
    assert turn_ctx.tool_step_count == 3
    # Step 1: kpi_value
    assert result.step_results[0].tool == "kpi_value"
    assert result.step_results[0].status == "SUCCESS"
    assert len(result.step_results[0].items) == 1
    # Step 2: kpi_trend
    assert result.step_results[1].tool == "kpi_trend"
    assert result.step_results[1].status == "SUCCESS"
    # Step 3: kpi_breakdown
    assert result.step_results[2].tool == "kpi_breakdown"
    assert result.step_results[2].status == "SUCCESS"
    assert result.is_no_data is False


def test_plan_executor_contract_violation_returns_llm_fault(permanent_db) -> None:
    store, _ = permanent_db
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

    engine = ReadOnlyAnalyticsEngine(store)
    executor = PlanExecutor(engine=engine)

    # Invalid KPI key triggers AnalyticsContractError in engine registry
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.KPI_VALUE,
            entities={"kpi_key": "nonexistent_kpi"},
        ),
        plan=(PlanStep(tool="kpi_value", args={"kpi_key": "nonexistent_kpi"}),),
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-14"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "INVALID_ARGUMENT"
    assert "nonexistent_kpi" in (result.error_message or "")
    assert result.feedback_for_model is not None


def test_plan_executor_empty_plan_without_clarification_fails() -> None:
    executor = PlanExecutor()
    plan = PlannerPlan(
        interpretation=PlannerInterpretation(
            intent=IntentKind.UNSUPPORTED,
            entities={},
        ),
        plan=(),
        clarification=None,
    )
    input_data = PlanExecutionInput(
        plan=plan,
        catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="turn-exec-15"),
    )
    result = executor.execute_plan(input_data)
    assert result.is_success is False
    assert result.fault_type == "LLM_FAULT"
    assert result.error_code == "INVALID_PLAN"


def test_plan_executor_exports_and_public_api() -> None:
    import supply_chain_analytics.chatbot as cb

    assert hasattr(cb, "PlanExecutor")
    assert hasattr(cb, "PlanExecutionInput")
    assert hasattr(cb, "PlanExecutionResult")
    assert hasattr(cb, "ToolExecutionResult")
    assert hasattr(cb, "ToolDefinition")
    assert hasattr(cb, "TOOL_ALLOWLIST")
    assert hasattr(cb, "TOOL_REGISTRY")
    assert hasattr(cb, "ToolBudgetExceededError")
    assert hasattr(cb, "ToolExecutionFault")





