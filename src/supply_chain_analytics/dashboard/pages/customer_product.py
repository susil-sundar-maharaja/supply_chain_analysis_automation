"""Customer and Product approved KPI breakdown explorer."""

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import safe_fetch, render_breakdown, render_page_header
from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page
from supply_chain_analytics.kpi import BreakdownDimension


render_page_header("Customer & Product", "Explore approved KPI results by customer, product, or product category.")
filters = filters_for_page("Customer & Product", st.session_state.get("filter_context", empty_filter_context()))
dimensions = (BreakdownDimension.CUSTOMER, BreakdownDimension.PRODUCT, BreakdownDimension.PRODUCT_CATEGORY)
dimension = st.selectbox("Breakdown dimension", dimensions, format_func=lambda value: value.value.replace("_", " ").title(), key="customer_product_dimension")

kpi_labels = {
    "otif_pct": "OTIF",
    "on_time_delivery_pct": "On-Time Delivery",
    "in_full_pct": "In-Full",
    "production_attainment_pct": "Production Attainment",
    "schedule_adherence_pct": "Schedule Adherence",
    "defect_rate_pct": "Defect Rate",
    "good_yield_pct": "Good Yield",
    "downtime_total": "Downtime Total",
    "downtime_average": "Downtime Average",
    "stockout_rate_pct": "Stock-Out Rate",
    "reorder_breach_count": "Reorder Breach Count",
    "reorder_breach_pct": "Reorder Breach",
    "average_transit_time": "Average Transit Time",
    "average_turnaround_time": "Average Turnaround Time",
    "average_delivery_delay": "Average Delivery Delay",
    "damage_pct": "Damage",
    "total_freight_cost": "Total Freight Cost",
    "average_freight_cost": "Average Freight Cost",
    "freight_cost_per_kg": "Freight Cost per KG",
    "vehicle_utilization_pct": "Vehicle Utilization",
}
kpi_keys = tuple(kpi_labels)
default_index = kpi_keys.index("otif_pct") if dimension is BreakdownDimension.CUSTOMER else 0
kpi_key = st.selectbox("KPI", kpi_keys, index=default_index, format_func=lambda key: kpi_labels[key], key="customer_product_kpi")
rows = safe_fetch("customer_product_breakdown", queries.get_kpi_breakdown, kpi_key, dimension, filters)
if rows is not None:
    render_breakdown(rows, title=f"{kpi_labels[kpi_key]} by {dimension.value.replace('_', ' ').title()}", chart_alt=f"{kpi_labels[kpi_key]} grouped by {dimension.value}")
