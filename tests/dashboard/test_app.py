from __future__ import annotations

from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from streamlit.testing.v1 import AppTest

from supply_chain_analytics.kpi import AnalyticsFilters, KPIBundle, KPIResult
from supply_chain_analytics.dashboard.state import empty_filter_context

APP_PATH = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "dashboard" / "app.py"
PAGES_DIR = APP_PATH.parent / "pages"


PAGE_FILES = (
    "executive.py",
    "delivery_freight.py",
    "customer_product.py",
    "data_quality.py",
    "ai_insights.py",
    "run_history.py",
)


def test_entrypoint_and_all_six_pages_load(dashboard_query_stubs) -> None:
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert app.title[0].value == "Executive Overview"

    for filename in PAGE_FILES[1:]:
        app.switch_page(f"pages/{filename}").run()
        assert not app.exception, filename
        if filename == "ai_insights.py":
            assert any("No analytically ready run" in element.value for element in app.info)


def test_main_ensures_database_once_across_reruns(dashboard_query_stubs, monkeypatch) -> None:
    monkeypatch.delenv("SCA_DASHBOARD_BACKEND", raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.run()
    app.switch_page("pages/run_history.py").run()
    assert not app.exception
    assert len(dashboard_query_stubs["ensure_calls"]) == 1


def test_explicit_dashboard_sqlite_mode_never_creates_a_database(dashboard_query_stubs, monkeypatch) -> None:
    monkeypatch.delenv("SCA_BACKEND", raising=False)
    monkeypatch.setenv("SCA_DASHBOARD_BACKEND", "sqlite")
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert dashboard_query_stubs["ensure_calls"] == []


def test_ensure_failure_is_rendered_as_safe_error(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.sqlite_ops import configuration

    def refuse(settings):
        raise RuntimeError("secret-path-do-not-leak")

    monkeypatch.setattr(configuration, "ensure_configured_database", refuse)
    monkeypatch.delenv("SCA_DASHBOARD_BACKEND", raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert app.error and "secret-path-do-not-leak" not in " ".join(e.value for e in app.error)


def test_filter_apply_propagates_and_reset_clears_context(dashboard_query_stubs) -> None:
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.multiselect(key="filter_customers").select("C-1")
    app.button(key="apply_filters").click().run()
    assert not app.exception
    filters = dashboard_query_stubs["executive_filters"][-1]
    assert filters.customer_ids == ("C-1",)

    app.button(key="reset_filters").click().run()
    assert not app.exception
    assert dashboard_query_stubs["executive_filters"][-1].customer_ids == ()


def test_missing_database_state_is_sanitized(dashboard_query_stubs, monkeypatch) -> None:
    import sqlite3
    from supply_chain_analytics.dashboard import queries

    secret = "secret-database-path-do-not-leak"
    def raise_database_error():
        raise sqlite3.DatabaseError(secret)

    monkeypatch.setattr(queries, "get_run_freshness", raise_database_error)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    rendered = " ".join(item.value for item in app.error)
    assert secret not in rendered


def _inventory_with_count(*, eligible_rows: int) -> KPIBundle:
    count = KPIResult(
        key="reorder_breach_count",
        label="Reorder Breach Count",
        value=Decimal("0"),
        unit="count",
        numerator=Decimal("0"),
        denominator=Decimal(eligible_rows),
        eligible_rows=eligible_rows,
        excluded_rows=0,
        date_unscoped_rows=0,
        period_start=None,
        period_end=None,
        date_basis="order_date_proxy",
    )
    return KPIBundle("inventory", AnalyticsFilters(), (count,))


def _successful_freshness(*, stale: bool = False) -> dict:
    completed = datetime(2026, 1, 2, tzinfo=timezone.utc)
    return {
        "latest": {"status": "FAILED", "received_at": datetime(2026, 1, 3, tzinfo=timezone.utc)} if stale else None,
        "last_successful": {"completed_at": completed},
        "stale": stale,
    }


def test_inventory_no_load_zero_is_no_data_and_breakdown_explains_why(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries
    monkeypatch.setattr(queries, "get_inventory_kpis", lambda filters: _inventory_with_count(eligible_rows=0))

    app = AppTest.from_file(str(PAGES_DIR / "inventory.py"), default_timeout=30)
    app.session_state["dashboard_has_successful_load"] = False
    app.run()
    assert not app.exception
    assert any(item.value == "No data" for item in app.subheader)
    assert any("No analytical data is available yet" in item.value for item in app.info)


def test_inventory_loaded_legitimate_zero_remains_zero(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries
    monkeypatch.setattr(queries, "get_run_freshness", lambda: _successful_freshness())
    monkeypatch.setattr(queries, "get_inventory_kpis", lambda filters: _inventory_with_count(eligible_rows=2))

    app = AppTest.from_file(str(PAGES_DIR / "inventory.py"), default_timeout=30)
    app.session_state["dashboard_has_successful_load"] = True
    app.run()
    assert not app.exception
    assert any(item.value == "0" for item in app.subheader)


def test_inventory_loaded_filtered_no_eligible_records_shows_filter_empty_state(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries
    monkeypatch.setattr(queries, "get_run_freshness", lambda: _successful_freshness())
    monkeypatch.setattr(queries, "get_inventory_kpis", lambda filters: _inventory_with_count(eligible_rows=0))

    app = AppTest.from_file(str(PAGES_DIR / "inventory.py"), default_timeout=30)
    app.session_state["dashboard_has_successful_load"] = True
    app.session_state["dashboard_page_title"] = "Inventory"
    app.session_state["filter_context"] = {**empty_filter_context(), "customer_ids": ("C-1",)}
    app.run()
    assert not app.exception
    assert any(item.value == "No data" for item in app.subheader)
    assert any("No data matches the selected filters" in item.value for item in app.info)


def test_no_load_trends_and_breakdowns_use_analytical_empty_message(dashboard_query_stubs) -> None:
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert sum("No analytical data is available yet" in item.value for item in app.info) >= 2
    mfg_app = AppTest.from_file(str(PAGES_DIR / "manufacturing.py"), default_timeout=30)
    mfg_app.session_state["dashboard_has_successful_load"] = False
    mfg_app.run()
    assert not mfg_app.exception
    assert sum("No analytical data is available yet" in item.value for item in mfg_app.info) >= 2


def test_stale_run_keeps_successful_analytics_context(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries
    monkeypatch.setattr(queries, "get_run_freshness", lambda: _successful_freshness(stale=True))
    monkeypatch.setattr(queries, "get_inventory_kpis", lambda filters: _inventory_with_count(eligible_rows=2))

    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert any("newer run is incomplete or failed" in item.value for item in app.sidebar.warning)
    inv_app = AppTest.from_file(str(PAGES_DIR / "inventory.py"), default_timeout=30)
    inv_app.session_state["dashboard_has_successful_load"] = True
    inv_app.run()
    assert not inv_app.exception
    assert any(item.value == "0" for item in inv_app.subheader)


def test_kpi_cards_use_stretch_containers_in_existing_navigation(dashboard_query_stubs, monkeypatch) -> None:
    import streamlit as st
    from supply_chain_analytics.dashboard import components

    calls = []
    original = st.container

    def recorded_container(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(components.st, "container", recorded_container)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert sum(call.get("border") is True and call.get("height") == "stretch" for call in calls) == 8


def test_kpi_cards_use_readable_two_column_rows(dashboard_query_stubs, monkeypatch) -> None:
    import streamlit as st
    from supply_chain_analytics.dashboard import components

    calls = []
    original = st.columns

    def recorded_columns(spec, *args, **kwargs):
        calls.append(spec)
        return original(spec, *args, **kwargs)

    monkeypatch.setattr(components.st, "columns", recorded_columns)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert calls.count(2) >= 4
    assert 4 not in calls


def test_ready_run_without_completion_has_truthful_freshness(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries

    monkeypatch.setattr(queries, "get_run_freshness", lambda: {
        "latest": {"status": "ANALYTICS_READY"},
        "last_successful": {"completed_at": None},
        "stale": False,
    })
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    captions = " ".join(item.value for item in app.sidebar.caption)
    assert "Analytics ready — completion time unavailable." in captions
    assert "No successful analytics load" not in captions


def test_ready_run_with_completion_shows_completion_time(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries

    completed = datetime(2026, 10, 13, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    monkeypatch.setattr(queries, "get_run_freshness", lambda: {
        "latest": {"status": "ANALYTICS_READY"},
        "last_successful": {"completed_at": completed},
        "stale": False,
    })
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    captions = " ".join(item.value for item in app.sidebar.caption)
    assert "2026-10-13 12:00 UTC" in captions


def test_dq_page_converts_received_time_before_utc_label(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries

    latest = {
        "ingestion_run_id": uuid4(), "status": "ANALYTICS_READY",
        "received_at": datetime(2026, 10, 13, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        "source_row_count": 1, "accepted_row_count": 1, "quarantined_row_count": 0,
        "duplicate_row_count": 0, "warning_count": 0, "error_count": 0,
    }
    monkeypatch.setattr(queries, "get_run_freshness", lambda: {
        "latest": latest, "last_successful": {"completed_at": None}, "stale": False,
    })
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run().switch_page("pages/data_quality.py").run()
    assert not app.exception
    assert any("Received: 2026-10-13 12:00 UTC" in item.value for item in app.markdown)


def test_operational_empty_messages(dashboard_query_stubs) -> None:
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.switch_page("pages/run_history.py").run()
    assert any(item.value == "No ingestion runs are available yet." for item in app.info)


def test_latest_run_with_no_dq_events_uses_empty_event_message(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries

    latest = {
        "ingestion_run_id": uuid4(),
        "status": "ANALYTICS_READY",
        "received_at": datetime(2026, 1, 2, tzinfo=timezone.utc),
        "source_row_count": 2,
        "accepted_row_count": 2,
        "quarantined_row_count": 0,
        "duplicate_row_count": 0,
        "warning_count": 0,
        "error_count": 0,
    }
    monkeypatch.setattr(
        queries,
        "get_run_freshness",
        lambda: {"latest": latest, "last_successful": {"completed_at": latest["received_at"]}, "stale": False},
    )
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run().switch_page("pages/data_quality.py").run()
    assert not app.exception
    assert any(item.value == "No data-quality events found." for item in app.info)


def _complete_month_starts(count):
    from datetime import date

    month = date.today().replace(day=1)
    starts = []
    for _ in range(count):
        month = (month - timedelta(days=1)).replace(day=1)
        starts.append(month)
    return tuple(reversed(starts))


def test_delivery_page_monthly_freight_spend_uses_page_filters_and_explains_short_history(dashboard_query_stubs, monkeypatch) -> None:
    from supply_chain_analytics.dashboard import queries
    from supply_chain_analytics.kpi import KPITrendPoint, TrendInterval

    calls = []
    older, newest = _complete_month_starts(2)

    def freight_trend(filters, interval):
        calls.append((filters, interval))
        return tuple(KPITrendPoint("total_freight_cost", interval, month, Decimal(value), None, None, 1, 0)
                     for month, value in ((older, "100"), (newest, "150")))

    monkeypatch.setattr(queries, "get_freight_cost_trend", freight_trend)
    app = AppTest.from_file(str(PAGES_DIR / "delivery_freight.py"), default_timeout=30)
    app.session_state["filter_context"] = {**empty_filter_context(), "customer_ids": ("C-1",)}
    app.session_state["dashboard_page_title"] = "Delivery & Freight"
    app.run()
    assert not app.exception
    assert [call[1] for call in calls] == [TrendInterval.MONTH]
    assert calls[0][0].customer_ids == ("C-1",)
    assert any(item.value == "Monthly freight spend" for item in app.subheader)
    assert any("Only 2 complete months of freight data" in item.value for item in app.info)
