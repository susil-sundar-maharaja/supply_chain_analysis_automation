"""AGENT-FIX-P1B P1-03: which tools genuinely honour a customer filter end-to-end (executor + engine).

The probe runs each tool through the real PlanExecutor against the hand-calculated in-memory fixture
database with and without a customer filter; a tool honours the filter when the filter changes the result.
"""
from __future__ import annotations

import pytest

from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.executor import (
    TOOL_REGISTRY,
    PlanExecutionInput,
    PlanExecutor,
)
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.intent import IntentKind
from supply_chain_analytics.chatbot.planner import PLANNER_SYSTEM_PROMPT, PlanStep, PlannerInterpretation, PlannerPlan
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

# tool -> (minimal valid args, honours customer filter)
_PROBE = {
    "kpi_value": ({"kpi_key": "otif_pct"}, True),
    "kpi_bundle": ({"domain": "executive"}, True),
    "kpi_trend": ({"kpi_key": "otif_pct", "interval": "month"}, True),
    "kpi_breakdown": ({"kpi_key": "otif_pct", "dimension": "month"}, True),
    "all_kpi_trends": ({"interval": "month"}, True),
    "carrier_metrics": ({}, True),
    "compare_carriers": ({}, True),
    "recommend_carrier": ({}, True),
    "diagnose_kpi": ({"kpi_key": "otif_pct"}, True),
    "carrier_ranking": ({"priority": "reliability"}, True),
    "route_analysis": ({}, True),
    "compare_periods": ({"kpi_key": "otif_pct", "current_start": "2026-01-01", "current_end": "2026-12-31",
                        "baseline_start": "2025-01-01", "baseline_end": "2025-12-31"}, True),
    "entity_lookup": ({"entity_type": "customer", "query_text": ""}, False),
    "data_freshness": ({}, False),
    "customer_delay_ranking": ({}, False),
    "customer_freight_ranking": ({}, False),
}
_SCOPABLE = frozenset(tool for tool, (_, honoured) in _PROBE.items() if honoured)


def _signature(executor: PlanExecutor, tool: str, args: dict):
    plan = PlannerPlan(PlannerInterpretation(IntentKind.UNSUPPORTED, {}), (PlanStep(tool, args),))
    res = executor.execute_plan(
        PlanExecutionInput(plan=plan, catalog=TokenCatalog(), turn_context=TurnContext(turn_id="scope-probe"))
    )
    assert res.is_success, (tool, res.error_code)
    step = res.step_results[0]
    return (step.status, len(step.items), tuple(str(i.calculated_value) for i in step.items))


@pytest.mark.parametrize("tool", sorted(_PROBE))
def test_customer_filter_is_honoured_end_to_end_only_by_scopable_tools(permanent_db, tool):
    store, _ = permanent_db
    executor = PlanExecutor(engine=ReadOnlyAnalyticsEngine(store), settings=Settings(_env_file=None))
    args, honoured = _PROBE[tool]
    if not honoured:
        # AGENT-FIX-P2D S6: a tool whose schema has no customer filter refuses the argument outright
        # (it can no longer be silently ignored).
        plan = PlannerPlan(PlannerInterpretation(IntentKind.UNSUPPORTED, {}), (PlanStep(tool, {**args, "customer": "C1"}),))
        res = executor.execute_plan(
            PlanExecutionInput(plan=plan, catalog=TokenCatalog(), turn_context=TurnContext(turn_id="scope-probe")))
        assert (res.is_success, res.error_code) == (False, "INVALID_ARGUMENT")
        return
    required = {"customer": "C1"} if tool in ("compare_carriers", "recommend_carrier") else {}
    with_known_customer = _signature(executor, tool, {**args, **required, "customer": "C1"})
    with_unknown_customer = _signature(executor, tool, {**args, "customer": "C-NO-SUCH-CUSTOMER"})
    assert with_known_customer != with_unknown_customer


def test_registry_declares_customer_on_exactly_the_scopable_tools():
    declared = {
        name for name, tool in TOOL_REGISTRY.items() if "customer" in tool.parameters_schema.get("properties", {})
    }
    assert declared == _SCOPABLE
    from supply_chain_analytics.chatbot import executor

    assert executor.CUSTOMER_SCOPABLE_TOOLS == _SCOPABLE


def test_planner_prompt_documents_customer_argument_for_scopable_tools():
    line = next(l for l in PLANNER_SYSTEM_PROMPT.splitlines() if "optional customer" in l)
    start = PLANNER_SYSTEM_PROMPT.index(line)
    section = PLANNER_SYSTEM_PROMPT[start : start + 400]
    for tool in _SCOPABLE:
        assert tool in section
