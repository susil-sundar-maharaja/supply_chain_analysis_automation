"""Canonical 20-KPI diagnostic recipe specifications.

Provides immutable definitions of metric types, grains, date bases, valid
breakdown dimensions, and unsupported diagnostic relationships across all
20 canonical M6 KPIs. Preserves canonical M6 formula semantics without modification.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping

from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import BreakdownDimension


class DiagnosticMetricType(StrEnum):
    RATIO_PERCENTAGE = "ratio_percentage"  # R = (N / D) * 100
    RATIO_SUMS = "ratio_sums"              # R = N / D (unscaled, currency/kg)
    AVERAGE = "average"                    # R = SUM(measure) / COUNT(valid)
    ADDITIVE_SUM = "additive_sum"          # R = SUM(measure) or COUNT(records)


class MeasurementGrain(StrEnum):
    ORDER_LINE = "order_line"
    PRODUCTION_ORDER = "production_order"
    INVENTORY_RECORD = "inventory_record"
    SHIPMENT = "shipment"


@dataclass(frozen=True, slots=True)
class DiagnosticRecipe:
    """Immutable diagnostic specification for a single canonical KPI."""

    kpi_key: str
    label: str
    metric_type: DiagnosticMetricType
    grain: MeasurementGrain
    date_basis: str
    view_name: str
    valid_dimensions: frozenset[BreakdownDimension]
    component_kpis: tuple[str, ...] = ()
    required_evidence: tuple[str, ...] = ()
    unsupported_relationships: tuple[str, ...] = ()
    cross_domain_links: tuple[str, ...] = ()


_SERVICE_DIMENSIONS = frozenset({
    BreakdownDimension.CUSTOMER,
    BreakdownDimension.PRODUCT,
    BreakdownDimension.PRODUCT_CATEGORY,
    BreakdownDimension.SUPPLIER,
    BreakdownDimension.WEEK,
    BreakdownDimension.MONTH,
})
_PRODUCTION_DIMENSIONS = _SERVICE_DIMENSIONS | {BreakdownDimension.PLANT}
_INVENTORY_DIMENSIONS = _SERVICE_DIMENSIONS | {BreakdownDimension.WAREHOUSE}
_FREIGHT_DIMENSIONS = _SERVICE_DIMENSIONS | {
    BreakdownDimension.CARRIER,
    BreakdownDimension.VEHICLE_TYPE,
}

_RECIPES: dict[str, DiagnosticRecipe] = {
    # 1. Delivery Performance Domain
    "otif_pct": DiagnosticRecipe(
        kpi_key="otif_pct",
        label=META["otif_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.ORDER_LINE,
        date_basis=META["otif_pct"][2],
        view_name="vw_delivery_performance",
        valid_dimensions=_SERVICE_DIMENSIONS,
        component_kpis=("on_time_delivery_pct", "in_full_pct"),
        required_evidence=("line_otif", "line_on_time", "line_in_full", "promised_delivery_date"),
        unsupported_relationships=(
            "Direct 1:N join with shipments multiplying line counts",
            "Inferring In-Full causation without line-level overlap verification",
            "Inferring carrier causation on multi-carrier split lines",
            "Treating delay_reason as independent causal proof",
        ),
        cross_domain_links=("vw_inventory_health via order_line_id", "vw_production_performance via order_line_id"),
    ),
    "on_time_delivery_pct": DiagnosticRecipe(
        kpi_key="on_time_delivery_pct",
        label=META["on_time_delivery_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.ORDER_LINE,
        date_basis=META["on_time_delivery_pct"][2],
        view_name="vw_delivery_performance",
        valid_dimensions=_SERVICE_DIMENSIONS,
        component_kpis=(),
        required_evidence=("line_on_time", "promised_delivery_date", "final_actual_delivery_date"),
        unsupported_relationships=(
            "Assuming transit duration alone explains delivery delay",
            "Treating recorded delay_reason tags as verified causes",
        ),
        cross_domain_links=("vw_freight_cost_analysis via order_line_id",),
    ),
    "in_full_pct": DiagnosticRecipe(
        kpi_key="in_full_pct",
        label=META["in_full_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.ORDER_LINE,
        date_basis=META["in_full_pct"][2],
        view_name="vw_delivery_performance",
        valid_dimensions=_SERVICE_DIMENSIONS,
        component_kpis=(),
        required_evidence=("line_in_full", "ordered_quantity", "delivered_quantity_total"),
        unsupported_relationships=(
            "Assuming supplier default without checking plant production and warehouse stockout records",
        ),
        cross_domain_links=("vw_inventory_health via order_line_id", "vw_production_performance via order_line_id"),
    ),

    # 2. Manufacturing & Production Domain
    "production_attainment_pct": DiagnosticRecipe(
        kpi_key="production_attainment_pct",
        label=META["production_attainment_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["production_attainment_pct"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=(),
        required_evidence=("actual_production_qty", "planned_production_qty", "actual_completion_date"),
        unsupported_relationships=(
            "Conflating actual completion date cohort with planned start date",
            "Assuming machine downtime caused shortfall without record-level downtime linkage",
        ),
        cross_domain_links=("vw_inventory_health via order_line_id",),
    ),
    "schedule_adherence_pct": DiagnosticRecipe(
        kpi_key="schedule_adherence_pct",
        label=META["schedule_adherence_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["schedule_adherence_pct"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=(),
        required_evidence=("actual_completion_date", "planned_completion_date"),
        unsupported_relationships=(
            "Comparing adherence directly against attainment without reconciling different date bases (planned vs actual completion)",
        ),
    ),
    "defect_rate_pct": DiagnosticRecipe(
        kpi_key="defect_rate_pct",
        label=META["defect_rate_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["defect_rate_pct"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=("good_yield_pct",),
        required_evidence=("defective_quantity", "actual_production_qty", "actual_completion_date"),
        unsupported_relationships=(
            "Assuming material defect without supplier correlation audit",
        ),
    ),
    "good_yield_pct": DiagnosticRecipe(
        kpi_key="good_yield_pct",
        label=META["good_yield_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["good_yield_pct"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=("defect_rate_pct",),
        required_evidence=("actual_production_qty", "defective_quantity", "actual_completion_date"),
        unsupported_relationships=(
            "Evaluating yield without checking defective quantity balance",
        ),
    ),
    "downtime_total": DiagnosticRecipe(
        kpi_key="downtime_total",
        label=META["downtime_total"][0],
        metric_type=DiagnosticMetricType.ADDITIVE_SUM,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["downtime_total"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=(),
        required_evidence=("downtime_minutes", "actual_completion_date"),
        unsupported_relationships=(
            "Decomposing total downtime as a ratio of sums",
            "Attributing downtime to unrecorded external factors",
        ),
    ),
    "downtime_average": DiagnosticRecipe(
        kpi_key="downtime_average",
        label=META["downtime_average"][0],
        metric_type=DiagnosticMetricType.AVERAGE,
        grain=MeasurementGrain.PRODUCTION_ORDER,
        date_basis=META["downtime_average"][2],
        view_name="vw_production_performance",
        valid_dimensions=_PRODUCTION_DIMENSIONS,
        component_kpis=("downtime_total",),
        required_evidence=("downtime_minutes", "actual_completion_date"),
        unsupported_relationships=(
            "Attributing average downtime change to stoppage duration without verifying production order count shift",
        ),
    ),

    # 3. Inventory & Fulfillment Domain
    "stockout_rate_pct": DiagnosticRecipe(
        kpi_key="stockout_rate_pct",
        label=META["stockout_rate_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.INVENTORY_RECORD,
        date_basis=META["stockout_rate_pct"][2],
        view_name="vw_inventory_health",
        valid_dimensions=_INVENTORY_DIMENSIONS,
        component_kpis=("reorder_breach_pct",),
        required_evidence=("stockout_flag", "order_date_proxy", "warehouse_id"),
        unsupported_relationships=(
            "Treating order_date_proxy as a real-time warehouse inventory timestamp",
            "Joining directly to shipments without order_line grain deduplication",
        ),
        cross_domain_links=("vw_delivery_performance via order_line_id", "vw_production_performance via order_line_id"),
    ),
    "reorder_breach_count": DiagnosticRecipe(
        kpi_key="reorder_breach_count",
        label=META["reorder_breach_count"][0],
        metric_type=DiagnosticMetricType.ADDITIVE_SUM,
        grain=MeasurementGrain.INVENTORY_RECORD,
        date_basis=META["reorder_breach_count"][2],
        view_name="vw_inventory_health",
        valid_dimensions=_INVENTORY_DIMENSIONS,
        component_kpis=(),
        required_evidence=("closing_stock", "reorder_level", "order_date_proxy"),
        unsupported_relationships=(
            "Decomposing breach count as a ratio",
            "Assuming breach implies immediate stockout",
        ),
    ),
    "reorder_breach_pct": DiagnosticRecipe(
        kpi_key="reorder_breach_pct",
        label=META["reorder_breach_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.INVENTORY_RECORD,
        date_basis=META["reorder_breach_pct"][2],
        view_name="vw_inventory_health",
        valid_dimensions=_INVENTORY_DIMENSIONS,
        component_kpis=("reorder_breach_count",),
        required_evidence=("closing_stock", "reorder_level", "order_date_proxy"),
        unsupported_relationships=(
            "Assuming reorder breach equals zero physical inventory",
        ),
    ),

    # 4. Logistics & Freight Domain
    "average_transit_time": DiagnosticRecipe(
        kpi_key="average_transit_time",
        label=META["average_transit_time"][0],
        metric_type=DiagnosticMetricType.AVERAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["average_transit_time"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("transit_time_hours", "actual_delivery_date", "carrier_id"),
        unsupported_relationships=(
            "Inferring intermediate hub delays from total transit time without milestone records",
            "Assuming lower transit time proves earlier customer receipt",
        ),
    ),
    "average_turnaround_time": DiagnosticRecipe(
        kpi_key="average_turnaround_time",
        label=META["average_turnaround_time"][0],
        metric_type=DiagnosticMetricType.AVERAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["average_turnaround_time"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("turnaround_time_hours", "actual_delivery_date", "carrier_id"),
        unsupported_relationships=(
            "Attributing turnaround delay to specific warehouse docks without dock timestamp records",
        ),
    ),
    "average_delivery_delay": DiagnosticRecipe(
        kpi_key="average_delivery_delay",
        label=META["average_delivery_delay"][0],
        metric_type=DiagnosticMetricType.AVERAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["average_delivery_delay"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("delivery_delay_days", "actual_delivery_date", "carrier_id"),
        unsupported_relationships=(
            "Treating delay_reason text as verified causation",
            "Assuming delivery delay and transit duration move identically",
        ),
    ),
    "damage_pct": DiagnosticRecipe(
        kpi_key="damage_pct",
        label=META["damage_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["damage_pct"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("damaged_quantity", "shipped_quantity", "actual_delivery_date"),
        unsupported_relationships=(
            "Attributing damage exclusively to carrier rough handling without packaging specification data",
        ),
    ),
    "total_freight_cost": DiagnosticRecipe(
        kpi_key="total_freight_cost",
        label=META["total_freight_cost"][0],
        metric_type=DiagnosticMetricType.ADDITIVE_SUM,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["total_freight_cost"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("freight_cost", "pickup_date", "carrier_id"),
        unsupported_relationships=(
            "Comparing multi-currency freight without common currency confirmation",
            "Decomposing total cost with denominator effects",
        ),
    ),
    "average_freight_cost": DiagnosticRecipe(
        kpi_key="average_freight_cost",
        label=META["average_freight_cost"][0],
        metric_type=DiagnosticMetricType.AVERAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["average_freight_cost"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=("total_freight_cost",),
        required_evidence=("freight_cost", "pickup_date", "carrier_id"),
        unsupported_relationships=(
            "Attributing average freight cost rise to carrier pricing without checking shipment weight shifts",
        ),
    ),
    "freight_cost_per_kg": DiagnosticRecipe(
        kpi_key="freight_cost_per_kg",
        label=META["freight_cost_per_kg"][0],
        metric_type=DiagnosticMetricType.RATIO_SUMS,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["freight_cost_per_kg"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("freight_cost", "shipped_quantity", "unit_weight_kg", "pickup_date"),
        unsupported_relationships=(
            "Comparing rates across unconfirmed currencies",
            "Comparing carrier rates across non-overlapping route or weight bands without standardization",
        ),
    ),
    "vehicle_utilization_pct": DiagnosticRecipe(
        kpi_key="vehicle_utilization_pct",
        label=META["vehicle_utilization_pct"][0],
        metric_type=DiagnosticMetricType.RATIO_PERCENTAGE,
        grain=MeasurementGrain.SHIPMENT,
        date_basis=META["vehicle_utilization_pct"][2],
        view_name="vw_freight_cost_analysis",
        valid_dimensions=_FREIGHT_DIMENSIONS,
        component_kpis=(),
        required_evidence=("shipped_quantity", "unit_weight_kg", "vehicle_capacity_kg", "pickup_date"),
        unsupported_relationships=(
            "Treating shipment capacity utilization as vehicle multi-stop route trip utilization",
        ),
    ),
}

# Verify all 20 canonical KPIs from META are registered
assert set(_RECIPES.keys()) == set(META.keys()), "Diagnostic recipes must cover all 20 canonical KPIs exactly"

DIAGNOSTIC_RECIPES: Mapping[str, DiagnosticRecipe] = _RECIPES


def get_recipe(kpi_key: str) -> DiagnosticRecipe:
    """Retrieve diagnostic recipe for a canonical KPI, raising KeyError if unknown."""
    if kpi_key not in _RECIPES:
        raise KeyError(f"No diagnostic recipe registered for KPI: {kpi_key!r}")
    return _RECIPES[kpi_key]
