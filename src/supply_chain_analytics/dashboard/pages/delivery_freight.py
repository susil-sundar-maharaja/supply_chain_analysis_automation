"""Delivery and Freight page script."""

from datetime import date

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import (
    PRIMARY,
    freight_spend_months,
    render_freight_spend_chart,
    safe_fetch,
    render_breakdown,
    render_kpi_cards,
    render_no_data,
    render_page_header,
    render_trend_chart,
)
from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page
from supply_chain_analytics.kpi import BreakdownDimension, TrendInterval


SERVICE_KEYS = {"otif_pct", "on_time_delivery_pct", "in_full_pct"}
FREIGHT_KEYS = {"total_freight_cost", "average_freight_cost", "freight_cost_per_kg", "vehicle_utilization_pct"}


render_page_header("Delivery & Freight", "Order-line service performance and shipment/freight measures.")
filters = filters_for_page("Delivery & Freight", st.session_state.get("filter_context", empty_filter_context()))
bundle = safe_fetch("delivery_freight_kpis", queries.get_delivery_freight_kpis, filters)
if bundle is not None:
    results = {result.key: result for result in bundle.results}
    st.subheader("Service performance")
    render_kpi_cards((results[key] for key in ("otif_pct", "on_time_delivery_pct", "in_full_pct") if key in results), columns=3)
    st.subheader("Delivery and freight measures")
    render_kpi_cards((result for result in bundle.results if result.key not in SERVICE_KEYS))

    otif = safe_fetch("delivery_otif_trend", queries.get_otif_trend, filters, TrendInterval.MONTH)
    if otif is not None:
        render_trend_chart("Monthly OTIF", otif, color=PRIMARY)

    st.subheader("Monthly freight spend")
    freight_trend = safe_fetch("delivery_freight_spend_trend", queries.get_freight_cost_trend, filters, TrendInterval.MONTH)
    if freight_trend is not None:
        render_freight_spend_chart(freight_spend_months(freight_trend, date.today(), filters))

    carrier_rows = safe_fetch("freight_by_carrier", queries.get_freight_by_carrier, filters)
    if carrier_rows is not None:
        st.subheader("Total freight cost by carrier")
        render_breakdown(carrier_rows, title="Total freight cost by carrier", chart_alt="Freight cost grouped by carrier")

    freight_candidates = [key for key in results if key not in SERVICE_KEYS]
    if freight_candidates:
        st.subheader("Shipment and freight breakdown explorer")
        col1, col2 = st.columns(2, gap="small")
        with col1:
            selected_key = st.selectbox("Breakdown KPI", freight_candidates, format_func=lambda key: results[key].label, key="delivery_breakdown_kpi")
        dimensions = [BreakdownDimension.CUSTOMER, BreakdownDimension.PRODUCT, BreakdownDimension.PRODUCT_CATEGORY, BreakdownDimension.SUPPLIER]
        if selected_key in FREIGHT_KEYS:
            dimensions.extend((BreakdownDimension.CARRIER, BreakdownDimension.VEHICLE_TYPE))
        with col2:
            dimension = st.selectbox("Group by", dimensions, format_func=lambda value: value.value.replace("_", " ").title(), key="delivery_breakdown_dimension")
        if selected_key == "total_freight_cost" and dimension is BreakdownDimension.CARRIER:
            rows = carrier_rows
        else:
            rows = safe_fetch("delivery_freight_breakdown", queries.get_kpi_breakdown, selected_key, dimension, filters)
        if rows is not None:
            render_breakdown(rows, title=f"{results[selected_key].label} by {dimension.value.replace('_', ' ').title()}", chart_alt=f"{results[selected_key].label} grouped by {dimension.value}")
