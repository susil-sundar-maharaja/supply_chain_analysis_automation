"""On-demand, advisory AI insight presentation over saved M8 evidence."""

from __future__ import annotations

from datetime import date, timedelta
import json

import streamlit as st

from supply_chain_analytics.ai.models import GenerationStatus
from supply_chain_analytics.ai.service import GenerationOutcome
from supply_chain_analytics.dashboard import ai_adapter, queries
from supply_chain_analytics.dashboard.sqlite_backend import sqlite_selected
from supply_chain_analytics.dashboard.components import format_timestamp, render_page_header
from supply_chain_analytics.kpi.models import AnalyticsFilters, KPIContractError


CATEGORIES = (
    ("executive_summary", "Executive Summary"),
    ("positive_signals", "Positive Signals"),
    ("risks", "Risks"),
    ("possible_drivers", "Possible Drivers"),
    ("recommended_checks", "Recommended Checks"),
    ("data_quality_caveats", "Data Quality Caveats"),
)


def _options() -> dict:
    return {
        "customers": queries.get_customer_options(),
        "categories": queries.get_product_category_options(),
        "plants": queries.get_plant_options(),
        "warehouses": queries.get_warehouse_options(),
        "carriers": queries.get_carrier_options(),
    }


def _select(label: str, key: str, values: tuple[tuple[str, str], ...], current: tuple[str, ...]) -> tuple[str, ...]:
    names = {identifier: name for identifier, name in values}
    return tuple(st.multiselect(label, options=tuple(names), default=tuple(value for value in current if value in names),
                                format_func=lambda identifier: names[identifier], key=key))


def _filter_form(filters: AnalyticsFilters, options: dict) -> AnalyticsFilters:
    with st.form("ai_insight_filters"):
        st.subheader("Analytical filters")
        use_dates = st.checkbox("Limit date range", value=filters.start_date is not None, key="ai_use_dates")
        today = date.today()
        start = st.date_input("From", value=filters.start_date or today - timedelta(days=30), key="ai_start_date")
        end = st.date_input("Through", value=filters.end_date or today, key="ai_end_date")
        customers = _select("Customer", "ai_customer_ids", options["customers"], filters.customer_ids)
        categories = tuple(st.multiselect("Product category", options=options["categories"],
                                          default=filters.product_categories, key="ai_product_categories"))
        plants = _select("Plant", "ai_plant_ids", options["plants"], filters.plant_ids)
        warehouses = _select("Warehouse", "ai_warehouse_ids", options["warehouses"], filters.warehouse_ids)
        carriers = _select("Carrier", "ai_carrier_ids", options["carriers"], filters.carrier_ids)
        st.caption("Customer, category and date filters apply where M8 evidence supports them. "
                   "Plant applies to manufacturing; warehouse to inventory; carrier to delivery and freight. "
                   "The saved snapshot states each domain’s actual scope.")
        applied = st.form_submit_button("Apply filters", key="ai_apply_filters")
    if applied:
        try:
            filters = AnalyticsFilters(
                start_date=start if use_dates else None, end_date=end if use_dates else None,
                customer_ids=customers, product_categories=categories, plant_ids=plants,
                warehouse_ids=warehouses, carrier_ids=carriers,
            )
        except KPIContractError:
            st.warning("Choose a valid date range and nonempty filter values.")
        else:
            st.session_state["ai_applied_filters"] = filters
    return filters


def _render_saved(record, *, matches_filters: bool) -> None:
    snapshot = record.evidence_snapshot
    output = record.validated_output
    if output is None:
        return
    st.subheader("Saved analytical snapshot" if matches_filters else "Historical insight")
    if matches_filters:
        st.caption("Run and selected filters match this saved request. The analytical evidence has not been recomputed.")
    else:
        st.warning("This saved insight belongs to a different filter selection. Its evidence is historical.")
    with st.container(border=True):
        st.text(f"Generation status: {record.status.value}")
        st.text(f"Generated: {format_timestamp(record.finished_at or record.created_at)}")
        st.text(f"Evidence captured: {format_timestamp(snapshot.captured_at)}")
        st.text(f"Model: {record.identity.model_id}")
        st.text(f"Associated analytical run: {record.identity.run_id}")
        st.text(f"Saved filter context: {ai_adapter.filter_summary(json.loads(snapshot.requested_filters_json))}")
        st.text(f"Evidence identity: {record.identity.evidence_hash[:12]}… · {snapshot.scope}")
        for line in ai_adapter.scope_summary(record):
            st.text(line)
        if record.token_usage is not None:
            usage = record.token_usage
            st.text(f"Token usage: {usage.prompt_tokens} input, {usage.completion_tokens} output, {usage.total_tokens} total")

    for field, heading in CATEGORIES:
        findings = (output.executive_summary,) if field == "executive_summary" else getattr(output, field)
        if not findings:
            continue
        st.subheader(heading)
        if field == "possible_drivers":
            st.caption("Possible drivers are hypotheses for investigation, not established causes.")
        for finding in findings:
            with st.container(border=True):
                st.text(finding.title)
                st.text(finding.observation)
                if finding.uncertainty:
                    st.text(f"Uncertainty: {finding.uncertainty}")
                if finding.suggested_check:
                    st.text(f"Suggested check: {finding.suggested_check}")
                references = ai_adapter.resolve_evidence(record, finding.evidence_ids)
                if references:
                    with st.expander("Supporting saved evidence"):
                        for reference in references:
                            st.text(reference.evidence_id)
                            for line in reference.lines:
                                st.text(line)


def _render_history(records, run_id, filters) -> None:
    st.subheader("Recent generation history")
    if not records:
        st.caption("No insight attempts have been saved for this run.")
        return
    for record in records[:5]:
        selection = "Selected filters" if ai_adapter.matches_selection(record, run_id, filters) else "Historical filters"
        status = ai_adapter.record_status_message(record)
        timestamp = format_timestamp(record.finished_at or record.created_at)
        st.text(f"{timestamp} · {status} · {selection} · attempt {record.generation_no}")


render_page_header("AI Insights", "Advisory AI analysis · M6 KPIs and saved evidence remain authoritative.")
if sqlite_selected():
    st.info("AI insights are not yet available for the SQLite backend.")
    st.stop()

st.info("AI analysis of the available aggregate data, associated with the selected analytical run.")
st.caption("AI findings are advisory. Verify suggested checks against authoritative analytics and source records.")

try:
    run_id = ai_adapter.eligible_run_id()
except Exception as exc:
    queries.log_query_failure("ai_eligible_run", exc)
    st.error("The eligible analytical run could not be loaded. Try refreshing the dashboard.")
    st.stop()

if run_id is None:
    st.info("No analytically ready run is available. Complete an ingestion and loading run first.")
    st.stop()

st.write(f"Latest eligible analytical run: **{run_id}**")
if st.session_state.get("ai_selected_run_id") != run_id:
    st.session_state["ai_selected_run_id"] = run_id
    st.session_state["ai_applied_filters"] = AnalyticsFilters()
    for key in ("ai_use_dates", "ai_start_date", "ai_end_date", "ai_customer_ids",
                "ai_product_categories", "ai_plant_ids", "ai_warehouse_ids", "ai_carrier_ids"):
        st.session_state.pop(key, None)
filters = st.session_state["ai_applied_filters"]

try:
    options = _options()
except Exception as exc:
    queries.log_query_failure("ai_filter_options", exc)
    st.error("Analytical filter choices could not be loaded. Try refreshing the dashboard.")
    st.stop()

filters = _filter_form(filters, options)
result = None
if st.button("Generate Insights", type="primary", key="ai_generate"):
    try:
        # The service owns the evidence transaction and closes it before inference.
        with st.spinner("Generating advisory insights…"):
            result = ai_adapter.generate(run_id, filters)
    except Exception as exc:
        queries.log_query_failure("ai_generate", exc)
        st.error("Insight generation could not be completed. Analytical data is unchanged.")

if result is not None:
    message = ai_adapter.status_message(result)
    if result.outcome == GenerationOutcome.SUCCEEDED:
        st.success(message)
    elif result.outcome == GenerationOutcome.PENDING:
        st.info(message)
    else:
        st.warning(message)

try:
    records = ai_adapter.read_history(run_id)
    # Resolve the clicked attempt from persistence; the history read stays fresh.
    clicked_record = (ai_adapter.read_generation(result.record.generation_id)
                      if result is not None and result.record is not None else None)
except Exception as exc:
    queries.log_query_failure("ai_saved_insights", exc)
    st.error("Saved insights could not be loaded. Try refreshing the dashboard.")
    st.stop()

if clicked_record is not None and clicked_record.status == GenerationStatus.SUCCEEDED:
    saved, matches = clicked_record, ai_adapter.matches_selection(clicked_record, run_id, filters)
else:
    saved, matches = ai_adapter.displayable_success(records, run_id, filters)

if saved is not None:
    _render_saved(saved, matches_filters=matches)
elif records:
    latest = records[0]
    st.info(f"Latest saved attempt: {ai_adapter.record_status_message(latest)}")
else:
    st.info("No saved insight is available for this analytical run.")

_render_history(records, run_id, filters)
