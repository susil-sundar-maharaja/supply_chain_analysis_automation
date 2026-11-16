"""Tool registry and derived capability sets for the chatbot runtime (PRD 16.2, 16.5). Leaf module: no project imports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Enforced tool contract definition per PRD §16.2."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    responsibility: str
    must_not: tuple[str, ...] = (
        "Must not execute arbitrary SQL",
        "Must not modify database records or schema",
        "Must not expose internal file paths, credentials, or stack traces",
        "Must not call external network services or LLMs",
    )


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "kpi_value": ToolDefinition(
        name="kpi_value",
        description="Calculate a single canonical KPI value with eligible/excluded row counts.",
        parameters_schema={
            "type": "object",
            "properties": {
                "kpi_key": {"type": "string"},
                "customer": {"type": ["string", "null"]},
                "carriers": {"type": "array", "items": {"type": "string"}},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
                "plant_id": {"type": ["string", "null"]},
                "warehouse_id": {"type": ["string", "null"]},
                "product_category": {"type": ["string", "null"]},
            },
            "required": ["kpi_key"],
        },
        responsibility="Compute single deterministic canonical metric from read-only SQLite.",
    ),
    "kpi_bundle": ToolDefinition(
        name="kpi_bundle",
        description="Calculate all canonical KPIs for a specific operational domain.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "domain": {"type": "string", "enum": ["executive", "manufacturing", "inventory", "delivery_freight"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["domain"],
        },
        responsibility="Compute a suite of domain-specific metrics from SQLite views.",
    ),
    "kpi_trend": ToolDefinition(
        name="kpi_trend",
        description="Compute weekly or monthly trend intervals for a canonical KPI.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "kpi_key": {"type": "string"},
                "interval": {"type": "string", "enum": ["week", "month"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["kpi_key", "interval"],
        },
        responsibility="Generate temporal time-series trend points for a given metric.",
    ),
    "kpi_breakdown": ToolDefinition(
        name="kpi_breakdown",
        description="Compute dimensional breakdown slices for a KPI (capped at top 20 groups).",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "kpi_key": {"type": "string"},
                "dimension": {"type": "string"},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["kpi_key", "dimension"],
        },
        responsibility="Aggregate a KPI across a supported dimension, bounded to top 20 groups.",
    ),
    "all_kpi_trends": ToolDefinition(
        name="all_kpi_trends",
        description="Compute trend intervals across all 20 canonical KPIs simultaneously.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "interval": {"type": "string", "enum": ["week", "month"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["interval"],
        },
        responsibility="Calculate synchronized trend series across all metrics.",
    ),
    "carrier_metrics": ToolDefinition(
        name="carrier_metrics",
        description="Compute outbound shipment freight cost, transit speed, and OTIF per carrier.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "carriers": {"type": "array", "items": {"type": "string"}},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
        },
        responsibility="Calculate performance metrics for carriers on shared shipments.",
    ),
    "entity_lookup": ToolDefinition(
        name="entity_lookup",
        description="Look up master entities (customers, carriers, plants, warehouses, products).",
        parameters_schema={
            "type": "object",
            "properties": {
                "entity_type": {"type": "string", "enum": ["customer", "carrier", "plant", "warehouse", "product_category", "product"]},
                "query_text": {"type": "string"},
            },
            "required": ["entity_type"],
        },
        responsibility="Query master catalogs for known identifiers and names.",
    ),
    "compare_carriers": ToolDefinition(
        name="compare_carriers",
        description="Compare carrier performance for a customer on a route under PRD §16.3.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": "string"},
                "origin": {"type": ["string", "null"]},
                "destination": {"type": ["string", "null"]},
                "carriers": {"type": "array", "items": {"type": "string"}},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
                "priority": {"type": "string", "enum": ["cost", "speed", "otif", "reliability", "balanced", "weighted"]},
                "quantity": {"type": ["number", "null"]},
            },
            "required": ["customer"],
        },
        responsibility="Perform deterministic carrier evaluation and ranking on shared routes.",
    ),
    "diagnose_kpi": ToolDefinition(
        name="diagnose_kpi",
        description="Diagnose drivers and decomposition for a KPI against historical baselines.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "kpi_key": {"type": "string"},
                "dimension": {"type": ["string", "null"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["kpi_key"],
        },
        responsibility="Run deterministic diagnostic recipes and rate-change decomposition.",
    ),
    "data_freshness": ToolDefinition(
        name="data_freshness",
        description="Inspect data recency and date boundaries across permanent SQLite tables.",
        parameters_schema={"type": "object"},
        responsibility="Return date boundaries and latest ingestion timestamps.",
    ),
    "carrier_ranking": ToolDefinition(
        name="carrier_ranking",
        description="Rank carriers on logistics performance (capped at top 20).",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "priority": {"type": "string", "enum": ["reliability", "speed", "cost", "balanced"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
            "required": ["priority"],
        },
        responsibility="Produce deterministically ranked carriers by priority metric.",
    ),
    "route_analysis": ToolDefinition(
        name="route_analysis",
        description="Analyze freight spending and delivery punctuality by origin-destination route.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
        },
        responsibility="Aggregate shipping volume, cost per kg, and transit delay by route.",
    ),
    "customer_delay_ranking": ToolDefinition(
        name="customer_delay_ranking",
        description="Rank customers by late lines and average delivery delay (capped at top 20).",
        parameters_schema={
            "type": "object",
            "properties": {
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
        },
        responsibility="Identify customers experiencing the greatest delivery disruption.",
    ),
    "customer_freight_ranking": ToolDefinition(
        name="customer_freight_ranking",
        description="Rank customers by freight expenditure and shipped kilograms (capped at top 20).",
        parameters_schema={
            "type": "object",
            "properties": {
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
        },
        responsibility="Identify highest-spending transportation accounts.",
    ),
    "supply_chain_summary": ToolDefinition(
        name="supply_chain_summary",
        description="Produce an executive logistics health summary with primary bottleneck.",
        parameters_schema={
            "type": "object",
            "properties": {
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
            },
        },
        responsibility="Synthesize high-level operational KPIs and bottleneck indicators.",
    ),
    "recommend_carrier": ToolDefinition(
        name="recommend_carrier",
        description="Recommend optimal carrier based on cost, speed, or OTIF priority under PRD §16.3.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": "string"},
                "origin": {"type": ["string", "null"]},
                "destination": {"type": ["string", "null"]},
                "carriers": {"type": "array", "items": {"type": "string"}},
                "start_date": {"type": ["string", "null"]},
                "end_date": {"type": ["string", "null"]},
                "priority": {"type": "string"},
                "quantity": {"type": ["number", "null"]},
            },
            "required": ["customer"],
        },
        responsibility="Evaluate and recommend optimal freight carrier under specified trade-offs.",
    ),
    "compare_periods": ToolDefinition(
        name="compare_periods",
        description="Compare KPI performance between current and baseline calendar periods.",
        parameters_schema={
            "type": "object",
            "properties": {
                "customer": {"type": ["string", "null"]},
                "kpi_key": {"type": "string"},
                "current_start": {"type": "string"},
                "current_end": {"type": "string"},
                "baseline_start": {"type": "string"},
                "baseline_end": {"type": "string"},
            },
            "required": ["kpi_key"],
        },
        responsibility="Calculate period-over-period differences with exact reconciliation.",
    ),
}

TOOL_ALLOWLIST: frozenset[str] = frozenset(TOOL_REGISTRY.keys())


def _tools_declaring(argument: str) -> frozenset[str]:
    """Tools whose registry schema declares the given argument."""
    return frozenset(n for n, t in TOOL_REGISTRY.items() if argument in t.parameters_schema.get("properties", {}))


# Declared argument names per tool (the executor rejects any other key).
TOOL_ARGUMENT_NAMES: Mapping[str, frozenset[str]] = {
    name: frozenset(tool.parameters_schema.get("properties", {})) for name, tool in TOOL_REGISTRY.items()
}
# Tools that declare an optional ``customer`` / ``carriers`` argument (filter proven end-to-end in test_customer_scope).
CUSTOMER_SCOPABLE_TOOLS: frozenset[str] = _tools_declaring("customer")
CARRIER_SCOPABLE_TOOLS: frozenset[str] = _tools_declaring("carriers")
# Master lookups and freshness: never entity-filtered by design.
METADATA_TOOLS: frozenset[str] = frozenset({"entity_lookup", "data_freshness"})
# Ranking tools whose rows are the customers themselves; the customer filter is not applied to them.
CUSTOMER_ROW_TOOLS: frozenset[str] = frozenset({"customer_delay_ranking", "customer_freight_ranking"})
# Argument name -> entity kind.
ENTITY_ARGUMENTS: Mapping[str, str] = {"customer": "customer", "carriers": "carrier"}
