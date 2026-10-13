"""Manufacturing page script."""

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import (
    analytical_empty_message,
    safe_fetch,
    render_breakdown,
    render_kpi_cards,
    render_no_data,
    render_page_header,
    render_trend_chart,
)
from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page
from supply_chain_analytics.kpi import BreakdownDimension, TrendInterval


render_page_header("Manufacturing", "Production attainment, schedule, yield, defects, and downtime.")
filters = filters_for_page("Manufacturing", st.session_state.get("filter_context", empty_filter_context()))
bundle = safe_fetch("manufacturing_kpis", queries.get_manufacturing_kpis, filters)
if bundle is not None:
    render_kpi_cards(bundle.results)
    trend = safe_fetch("manufacturing_production_trend", queries.get_production_trend, filters, TrendInterval.MONTH)
    if trend is not None:
        render_trend_chart("Monthly production attainment", trend)

    by_key = {result.key: result for result in bundle.results}
    eligible_keys = [key for key in ("production_attainment_pct", "schedule_adherence_pct", "good_yield_pct", "defect_rate_pct", "downtime_total", "downtime_average") if key in by_key]
    if not eligible_keys:
        render_no_data(analytical_empty_message())
    else:
        col1, col2 = st.columns(2, gap="small")
        with col1:
            selected_key = st.selectbox(
                "Breakdown KPI",
                eligible_keys,
                index=eligible_keys.index("production_attainment_pct") if "production_attainment_pct" in eligible_keys else 0,
                format_func=lambda key: by_key[key].label,
                key="manufacturing_breakdown_kpi",
            )
        dimensions = (
            BreakdownDimension.PLANT,
            BreakdownDimension.PRODUCT,
            BreakdownDimension.PRODUCT_CATEGORY,
            BreakdownDimension.SUPPLIER,
        )
        with col2:
            dimension = st.selectbox(
                "Group by",
                dimensions,
                format_func=lambda value: value.value.replace("_", " ").title(),
                key="manufacturing_breakdown_dimension",
            )
        rows = safe_fetch("manufacturing_breakdown", queries.get_kpi_breakdown, selected_key, dimension, filters)
        if rows is not None:
            render_breakdown(rows, title=f"{by_key[selected_key].label} by {dimension.value.replace('_', ' ').title()}", chart_alt=f"{by_key[selected_key].label} grouped by {dimension.value}")
