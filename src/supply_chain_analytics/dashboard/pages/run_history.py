"""Bounded read-only ingestion run history page."""

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.components import safe_fetch, render_no_data, render_page_header, render_records


render_page_header("Run History", "Recent ingestion and analytics processing attempts.")
runs = safe_fetch("run_history", queries.get_run_history, queries.RUN_HISTORY_LIMIT)
if runs is not None:
    if not runs:
        render_no_data("No ingestion runs are available yet.")
    else:
        st.caption(f"Showing the latest {len(runs)} of at most {queries.RUN_HISTORY_LIMIT} runs.")
        render_records(
            runs,
            columns={
                "ingestion_run_id": "Run ID",
                "original_filename": "Source file",
                "status": "Status",
                "received_at": "Received",
                "started_at": "Started",
                "completed_at": "Completed",
                "source_row_count": "Source rows",
                "accepted_row_count": "Accepted",
                "quarantined_row_count": "Quarantined",
                "duplicate_row_count": "Duplicates",
                "warning_count": "Warnings",
                "error_count": "Errors",
                "failure_code": "Failure code",
                "replay_of_run_id": "Replay of run",
            },
            height=520,
        )
