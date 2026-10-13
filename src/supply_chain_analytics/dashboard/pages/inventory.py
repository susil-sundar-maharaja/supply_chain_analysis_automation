"""Inventory page script."""

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import (
    analytical_empty_message,
    safe_fetch,
    render_breakdown,
    render_kpi_cards,
    render_no_data,
    render_page_header,
)
from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page
from supply_chain_analytics.kpi import BreakdownDimension


render_page_header("Inventory", "Stock-out and reorder-breach performance.")
st.info("Inventory metrics are filtered by order date proxy, not by an inventory snapshot date.", icon=":material/info:")
filters = filters_for_page("Inventory", st.session_state.get("filter_context", empty_filter_context()))
bundle = safe_fetch("inventory_kpis", queries.get_inventory_kpis, filters)
if bundle is not None:
    render_kpi_cards(bundle.results)
    warehouse_rows = safe_fetch("stockout_by_warehouse", queries.get_stockout_by_warehouse, filters)
    if warehouse_rows is not None:
        st.subheader("Stock-out by warehouse")
        render_breakdown(warehouse_rows, title="Stock-out rate by warehouse", chart_alt="Stock-out rate grouped by warehouse")

    by_key = {result.key: result for result in bundle.results}
    keys = [key for key in ("stockout_rate_pct", "reorder_breach_count", "reorder_breach_pct") if key in by_key]
    if not keys:
        render_no_data(analytical_empty_message())
    else:
        st.subheader("Inventory breakdown explorer")
        col1, col2 = st.columns(2, gap="small")
        with col1:
            selected_key = st.selectbox("Breakdown KPI", keys, format_func=lambda key: by_key[key].label, key="inventory_breakdown_kpi")
        dimensions = (BreakdownDimension.WAREHOUSE, BreakdownDimension.PRODUCT, BreakdownDimension.PRODUCT_CATEGORY)
        with col2:
            dimension = st.selectbox("Group by", dimensions, format_func=lambda value: value.value.replace("_", " ").title(), key="inventory_breakdown_dimension")
        if selected_key == "stockout_rate_pct" and dimension is BreakdownDimension.WAREHOUSE:
            rows = warehouse_rows
        else:
            rows = safe_fetch("inventory_breakdown", queries.get_kpi_breakdown, selected_key, dimension, filters)
        if rows is not None:
            render_breakdown(rows, title=f"{by_key[selected_key].label} by {dimension.value.replace('_', ' ').title()}", chart_alt=f"{by_key[selected_key].label} grouped by {dimension.value}")
