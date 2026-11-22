"""Streamlit entrypoint and shared dashboard frame."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import date
import os
from pathlib import Path
from typing import Any

import streamlit as st

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.dashboard.sqlite_backend import dashboard_snapshot, ensure_dashboard_database
from supply_chain_analytics.dashboard.components import (
    format_timestamp,
    present_query_error,
    render_safe_error,
)
from supply_chain_analytics.dashboard.state import (
    BUSINESS_PAGES,
    DOMAIN_FILTER_KEYS,
    empty_filter_context,
    normalize_date_range,
)


PAGES_DIR = Path(__file__).resolve().parent / "pages"
NAVIGATION = (
    ("Executive Overview", "executive.py", ":material/space_dashboard:"),
    ("Delivery & Freight", "delivery_freight.py", ":material/local_shipping:"),
    ("Customer & Product", "customer_product.py", ":material/groups:"),
    ("Data Quality", "data_quality.py", ":material/verified:"),
    ("AI Insights", "ai_insights.py", ":material/auto_awesome:"),
    ("Run History", "run_history.py", ":material/history:"),
)


def _context() -> dict[str, Any]:
    if "filter_context" not in st.session_state:
        st.session_state.filter_context = empty_filter_context()
    return st.session_state.filter_context


def _apply_filters(page_title: str) -> None:
    context = dict(_context())
    start, end = normalize_date_range(st.session_state.get("filter_date_range", ()))
    context["start_date"], context["end_date"] = start, end
    context["customer_ids"] = tuple(st.session_state.get("filter_customers", ()))
    context["product_categories"] = tuple(st.session_state.get("filter_categories", ()))
    for field in DOMAIN_FILTER_KEYS.get(page_title, ()):
        context[field] = tuple(st.session_state.get(f"filter_{field}", ()))
    st.session_state.filter_context = context


def _reset_filters(page_title: str) -> None:
    context = dict(_context())
    context.update({"start_date": None, "end_date": None, "customer_ids": (), "product_categories": ()})
    for field in DOMAIN_FILTER_KEYS.get(page_title, ()):
        context[field] = ()
    st.session_state.filter_context = context
    st.session_state.filter_date_range = ()
    st.session_state.filter_customers = []
    st.session_state.filter_categories = []
    for field in DOMAIN_FILTER_KEYS.get(page_title, ()):
        st.session_state[f"filter_{field}"] = []


@st.fragment(run_every="5s")
def _show_freshness() -> None:
    st.session_state["dashboard_has_successful_load"] = None
    try:
        freshness = queries.get_run_freshness()
    except Exception as exc:
        queries.log_query_failure("run_freshness", exc)
        render_safe_error(present_query_error(exc))
        return

    latest = freshness["latest"]
    successful = freshness["last_successful"]
    st.session_state["dashboard_has_successful_load"] = successful is not None
    with st.container(border=True):
        st.caption("Data status")
        if latest is None:
            st.write("No ingestion runs recorded")
        else:
            st.write(f"Latest run: **{latest['status']}**")
            if latest.get("source_row_count") is not None:
                st.caption(f"Source rows: {latest['source_row_count']:,}")
            counts = [(label, latest.get(key)) for label, key in (
                ("Accepted", "accepted_row_count"), ("Quarantined", "quarantined_row_count"),
                ("Duplicates", "duplicate_row_count")) if latest.get(key) is not None]
            if counts:
                st.caption(" · ".join(f"{label}: {value:,}" for label, value in counts))
        if successful is None:
            st.caption("No successful analytics load is recorded yet.")
        elif successful["completed_at"] is None:
            st.caption("Analytics ready — completion time unavailable.")
        else:
            st.caption(f"Last successful analytics refresh: {format_timestamp(successful['completed_at'])}")
        if freshness["stale"]:
            st.warning("A newer run is incomplete or failed. Displayed analytics reflect the last successful analytical load.")


def _desktop_controls() -> None:
    from supply_chain_analytics.dashboard.desktop import request
    try:
        state = request(Path(os.environ["SCA_DESKTOP_RUNTIME"]))
        st.caption("Folder processing: " + state["processing"])
        if state["processing"] == "external worker":
            st.caption("A separately started worker continues after this dashboard stops.")
        else:
            st.caption("Closing this tab keeps processing active. Stop application to exit fully.")
        if st.button("Stop application", key="desktop_stop"):
            request(Path(os.environ["SCA_DESKTOP_RUNTIME"]), "stop")
            st.info("Stopping the dashboard and waiting for current processing to finish.")
    except (OSError, ValueError):
        st.caption("Application is stopping or its launcher is unavailable.")


def _load_filter_options(page_title: str) -> dict[str, Any] | None:
    try:
        return queries.get_filter_options(page_title)
    except Exception as exc:
        queries.log_query_failure("filter_options", exc)
        render_safe_error(present_query_error(exc))
        return None


def _render_filters(page_title: str) -> None:
    if page_title not in BUSINESS_PAGES:
        return
    context = _context()
    options = _load_filter_options(page_title)
    if options is None:
        return

    defaults: dict[str, Any] = {
        "filter_date_range": (context["start_date"], context["end_date"])
        if context["start_date"] and context["end_date"]
        else (),
        "filter_customers": list(context["customer_ids"]),
        "filter_categories": list(context["product_categories"]),
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)

    label_maps = {
        "customers": dict(options["customers"]),
        "plants": dict(options.get("plants", ())),
        "warehouses": dict(options.get("warehouses", ())),
        "carriers": dict(options.get("carriers", ())),
    }
    st.sidebar.subheader("Filters")
    with st.sidebar.form("dashboard_filters"):
        st.date_input("Date range", key="filter_date_range")
        st.multiselect(
            "Customers",
            options=list(label_maps["customers"]),
            format_func=lambda value: label_maps["customers"].get(value, value),
            key="filter_customers",
        )
        st.multiselect("Product category", options=list(options["categories"]), key="filter_categories")
        for field, label in (("plant_ids", "Plant"), ("warehouse_ids", "Warehouse"), ("carrier_ids", "Carrier")):
            if field not in DOMAIN_FILTER_KEYS.get(page_title, ()):
                continue
            key = f"filter_{field}"
            st.session_state.setdefault(key, list(context[field]))
            option_key = {"plant_ids": "plants", "warehouse_ids": "warehouses", "carrier_ids": "carriers"}[field]
            labels = label_maps[option_key]
            st.multiselect(
                label,
                options=list(labels),
                format_func=lambda value, labels=labels: labels.get(value, value),
                key=key,
            )
        st.form_submit_button("Apply filters", type="primary", on_click=_apply_filters, args=(page_title,), key="apply_filters")
        st.form_submit_button("Reset", on_click=_reset_filters, args=(page_title,), key="reset_filters")


def main() -> None:
    st.set_page_config(page_title="Supply Chain Analytics", page_icon=":material/analytics:", layout="wide")
    page = st.navigation(
        [
            st.Page(str(PAGES_DIR / filename), title=title, icon=icon, default=index == 0)
            for index, (title, filename, icon) in enumerate(NAVIGATION)
        ],
        position="sidebar",
    )
    st.session_state["dashboard_page_title"] = page.title

    with ExitStack() as stack:
        try:
            # AI generation owns short evidence/claim/outcome transactions. A
            # render-wide read lock would block DELETE-mode outcome writes.
            ensure_dashboard_database()
            if page.title != "AI Insights":
                stack.enter_context(dashboard_snapshot())
        except Exception as exc:
            queries.log_query_failure("dashboard_storage", exc)
            render_safe_error(present_query_error(exc))
            st.stop()
        _render_dashboard(page)


def _render_dashboard(page) -> None:
    with st.sidebar:
        st.title("Supply Chain")
        st.caption("Manufacturing analytics")
        _show_freshness()
        if os.environ.get("SCA_DESKTOP_RUNTIME"):
            _desktop_controls()
        if st.button("Refresh data", icon=":material/refresh:", width="stretch"):
            st.cache_data.clear()
            st.rerun()
        _render_filters(page.title)

    page.run()


if __name__ == "__main__":
    main()
