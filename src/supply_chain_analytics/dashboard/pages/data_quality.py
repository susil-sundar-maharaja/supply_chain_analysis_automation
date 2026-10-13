"""Read-only operational data-quality page."""

from uuid import UUID

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import (
    format_timestamp,
    safe_fetch,
    render_count_chart,
    render_no_data,
    render_page_header,
    render_records,
)


render_page_header("Data Quality", "Operational quality evidence recorded during ingestion.")
freshness = safe_fetch("dq_run_freshness", queries.get_run_freshness)
if freshness is not None:
    latest = freshness["latest"]
    if latest is None:
        render_no_data("No ingestion run exists yet, so no data-quality evidence is available.")
    else:
        st.write(f"Latest run status: **{latest['status']}** · Received: {format_timestamp(latest.get('received_at'))}")
        if freshness["stale"]:
            st.warning("This latest run is incomplete or failed; dashboard analytics remain tied to the last successful analytical load.")
        labels = (
            ("Source rows", "source_row_count"),
            ("Accepted rows", "accepted_row_count"),
            ("Quarantined rows", "quarantined_row_count"),
            ("Duplicate rows", "duplicate_row_count"),
            ("Warning count", "warning_count"),
            ("Error count", "error_count"),
        )
        for offset in range(0, len(labels), 3):
            cols = st.columns(3, gap="small")
            for column, (label, field) in zip(cols, labels[offset : offset + 3], strict=False):
                value = latest[field]
                with column:
                    with st.container(border=True):
                        st.caption(label)
                        st.subheader(f"{value:,}" if value is not None else "No data")

        run_id = latest["ingestion_run_id"]
        if isinstance(run_id, str):
            run_id = UUID(run_id)
        severity_rows = safe_fetch("dq_events_by_severity", queries.get_dq_events_by_severity, run_id)
        rule_rows = safe_fetch("dq_events_by_rule", queries.get_dq_events_by_rule, run_id)
        quarantine_rows = safe_fetch("quarantines_by_reason", queries.get_quarantines_by_reason, run_id)
        events = safe_fetch("recent_dq_events", queries.get_recent_dq_events, run_id)

        if severity_rows is not None and rule_rows is not None:
            no_events = not severity_rows and not rule_rows and quarantine_rows == ()
            stored_zero_counts = all(
                latest[name] == 0
                for name in ("warning_count", "error_count", "quarantined_row_count")
                if latest[name] is not None
            )
            if no_events and stored_zero_counts:
                render_no_data("No data-quality events found.")
            elif no_events:
                st.info("The latest run reports DQ counts, but no detailed DQ evidence rows are available.")
            else:
                left, right = st.columns(2, gap="medium")
                with left:
                    render_count_chart("DQ events by severity", severity_rows, category_key="severity", count_key="event_count", alt="Data-quality event counts by severity")
                with right:
                    render_count_chart("DQ events by rule", rule_rows, category_key="rule_code", count_key="event_count", alt="Data-quality event counts by rule")
                if quarantine_rows:
                    st.subheader("Quarantined records by reason")
                    render_records(quarantine_rows, columns={"reason_code": "Reason code", "record_type": "Record type", "record_count": "Records"}, height=300)

        if events is not None and events:
            st.subheader("Recent DQ evidence")
            render_records(
                events,
                columns={
                    "ingestion_run_id": "Run ID",
                    "severity": "Severity",
                    "rule_code": "Rule code",
                    "action": "Action",
                    "record_type": "Record type",
                    "source_row_number": "Source row",
                    "created_at": "Recorded at",
                },
            )
