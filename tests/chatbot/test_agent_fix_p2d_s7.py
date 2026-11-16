"""AGENT-FIX-P2D slice 7 (b): shared tool-capability module (DESIGN.md item b)."""
from __future__ import annotations

import ast
from pathlib import Path


def _tc():
    from supply_chain_analytics.chatbot import tool_capabilities
    return tool_capabilities


def test_registry_lives_in_tool_capabilities_and_executor_reexports_same_objects():
    from supply_chain_analytics.chatbot import executor
    tc = _tc()
    for name in ("TOOL_REGISTRY", "TOOL_ALLOWLIST", "ToolDefinition", "CUSTOMER_SCOPABLE_TOOLS"):
        assert getattr(tc, name) is getattr(executor, name)


def test_customer_scopable_tools_derived_from_registry():
    tc = _tc()
    assert tc.CUSTOMER_SCOPABLE_TOOLS == {
        n for n, t in tc.TOOL_REGISTRY.items() if "customer" in t.parameters_schema.get("properties", {})}


def test_carrier_scopable_tools_are_exactly_declared():
    assert _tc().CARRIER_SCOPABLE_TOOLS == {"kpi_value", "carrier_metrics", "compare_carriers", "recommend_carrier"}


def test_capability_sets_are_subsets_of_allowlist():
    tc = _tc()
    for group in (tc.CUSTOMER_SCOPABLE_TOOLS, tc.CARRIER_SCOPABLE_TOOLS, tc.METADATA_TOOLS,
                  tc.CUSTOMER_ROW_TOOLS, set(tc.TOOL_ARGUMENT_NAMES)):
        assert set(group) <= tc.TOOL_ALLOWLIST
    assert set(tc.ENTITY_ARGUMENTS) == {"customer", "carriers"}


def test_metadata_and_customer_row_tools_explicit():
    tc = _tc()
    assert tc.METADATA_TOOLS == {"entity_lookup", "data_freshness"}
    assert tc.CUSTOMER_ROW_TOOLS == {"customer_delay_ranking", "customer_freight_ranking"}


def test_consumers_share_single_capability_objects():
    from supply_chain_analytics.chatbot import evidence, harness, verifier
    tc = _tc()
    assert verifier.CUSTOMER_SCOPABLE_TOOLS is tc.CUSTOMER_SCOPABLE_TOOLS
    assert harness.CUSTOMER_SCOPABLE_TOOLS is tc.CUSTOMER_SCOPABLE_TOOLS
    assert evidence.CARRIER_SCOPABLE_TOOLS is tc.CARRIER_SCOPABLE_TOOLS
    assert evidence.CUSTOMER_ROW_TOOLS is tc.CUSTOMER_ROW_TOOLS
    assert verifier.METADATA_TOOLS is evidence.METADATA_TOOLS is tc.METADATA_TOOLS


def test_tool_capabilities_is_a_leaf_module():
    path = Path(_tc().__file__)
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("supply_chain_analytics")
        elif isinstance(node, ast.Import):
            assert not any(a.name.startswith("supply_chain_analytics") for a in node.names)


def test_executor_argument_check_uses_declared_names():
    assert _tc().TOOL_ARGUMENT_NAMES["kpi_bundle"] == {"customer", "domain", "start_date", "end_date"}
