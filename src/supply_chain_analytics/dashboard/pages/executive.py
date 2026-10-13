"""Executive Overview page script."""

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import (
    PRIMARY,
    analytical_empty_message,
    safe_fetch,
    render_kpi_cards,
    render_kpi_table,
    render_no_data,
    render_page_header,
    render_trend_chart,
)
from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page
from supply_chain_analytics.kpi import TrendInterval


render_page_header("Executive Overview", "A concise view of validated manufacturing and supply-chain performance.")
filters = filters_for_page("Executive Overview", st.session_state.get("filter_context", empty_filter_context()))
bundle = safe_fetch("executive_kpis", queries.get_executive_kpis, filters)
if bundle is not None:
    results = {result.key: result for result in bundle.results}
    headline_keys = (
        "otif_pct",
        "production_attainment_pct",
        "schedule_adherence_pct",
        "defect_rate_pct",
        "stockout_rate_pct",
        "total_freight_cost",
        "freight_cost_per_kg",
        "vehicle_utilization_pct",
    )
    render_kpi_cards((results[key] for key in headline_keys if key in results))

    st.subheader("Performance trends")
    left, right = st.columns(2, gap="medium")
    with left:
        otif = safe_fetch("executive_otif_trend", queries.get_otif_trend, filters, TrendInterval.MONTH)
        if otif is not None:
            render_trend_chart("Monthly OTIF", otif, color=PRIMARY)
    with right:
        production = safe_fetch("executive_production_trend", queries.get_production_trend, filters, TrendInterval.MONTH)
        if production is not None:
            render_trend_chart("Monthly production attainment", production)

    st.subheader("All canonical KPIs")
    if bundle.results:
        render_kpi_table(bundle.results)
    else:
        render_no_data(analytical_empty_message())
