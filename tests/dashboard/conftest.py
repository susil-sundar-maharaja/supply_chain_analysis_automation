from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.kpi import AnalyticsFilters, KPIBundle, KPIResult


APP_PATH = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "dashboard" / "app.py"

KPI_DEFINITIONS = (
    ("otif_pct", "OTIF", "percent"),
    ("on_time_delivery_pct", "On-Time Delivery", "percent"),
    ("in_full_pct", "In-Full", "percent"),
    ("production_attainment_pct", "Production Attainment", "percent"),
    ("schedule_adherence_pct", "Schedule Adherence", "percent"),
    ("defect_rate_pct", "Defect Rate", "percent"),
    ("good_yield_pct", "Good Yield", "percent"),
    ("downtime_total", "Downtime Total", "minutes"),
    ("downtime_average", "Downtime Average", "minutes"),
    ("stockout_rate_pct", "Stock-Out Rate", "percent"),
    ("reorder_breach_count", "Reorder Breach Count", "count"),
    ("reorder_breach_pct", "Reorder Breach", "percent"),
    ("average_transit_time", "Average Transit Time", "hours"),
    ("average_turnaround_time", "Average Turnaround Time", "hours"),
    ("average_delivery_delay", "Average Delivery Delay", "days"),
    ("damage_pct", "Damage", "percent"),
    ("total_freight_cost", "Total Freight Cost", "currency"),
    ("average_freight_cost", "Average Freight Cost", "currency"),
    ("freight_cost_per_kg", "Freight Cost per KG", "currency/kg"),
    ("vehicle_utilization_pct", "Vehicle Utilization", "percent"),
)


def make_results(keys=None):
    wanted = set(keys) if keys else {item[0] for item in KPI_DEFINITIONS}
    return tuple(
        KPIResult(
            key=key,
            label=label,
            value=Decimal("50") if unit != "count" else Decimal("4"),
            unit=unit,
            numerator=Decimal("1"),
            denominator=Decimal("2"),
            eligible_rows=2,
            excluded_rows=0,
            date_unscoped_rows=0,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            date_basis="test_date",
        )
        for key, label, unit in KPI_DEFINITIONS
        if key in wanted
    )


@pytest.fixture
def dashboard_query_stubs(monkeypatch):
    from contextlib import contextmanager
    from supply_chain_analytics.dashboard import sqlite_backend

    @contextmanager
    def _dummy_snapshot(store=None):
        yield None

    monkeypatch.setattr(sqlite_backend, "dashboard_snapshot", _dummy_snapshot)
    # Never touch real storage: count ensure calls instead of creating a database.
    from supply_chain_analytics.sqlite_ops import configuration
    ensure_calls: list[object] = []
    monkeypatch.setattr(configuration, "ensure_configured_database",
                        lambda settings: ensure_calls.append(settings) or False)
    monkeypatch.setattr(sqlite_backend, "_database_ensured", False, raising=False)
    executive_filters: list[AnalyticsFilters] = []
    bundle = lambda domain: KPIBundle(domain, AnalyticsFilters(), make_results())
    monkeypatch.setattr(queries, "get_run_freshness", lambda: {"latest": None, "last_successful": None, "stale": False})
    monkeypatch.setattr(
        queries,
        "get_filter_options",
        lambda page: {
            "customers": (("C-1", "Customer One"),),
            "categories": ("Category One",),
            "plants": (("P-1", "P-1"),),
            "warehouses": (("W-1", "W-1"),),
            "carriers": (("CAR-1", "Carrier One"),),
        },
    )

    def executive(filters):
        executive_filters.append(filters)
        return KPIBundle("executive", filters, make_results())

    monkeypatch.setattr(queries, "get_executive_kpis", executive)
    monkeypatch.setattr(queries, "get_manufacturing_kpis", lambda filters: bundle("manufacturing"))
    monkeypatch.setattr(queries, "get_inventory_kpis", lambda filters: bundle("inventory"))
    monkeypatch.setattr(queries, "get_delivery_freight_kpis", lambda filters: bundle("delivery_freight"))
    monkeypatch.setattr(queries, "get_otif_trend", lambda *args: ())
    monkeypatch.setattr(queries, "get_production_trend", lambda *args: ())
    monkeypatch.setattr(queries, "get_freight_cost_trend", lambda *args: ())
    monkeypatch.setattr(queries, "get_stockout_by_warehouse", lambda filters: ())
    monkeypatch.setattr(queries, "get_freight_by_carrier", lambda filters: ())
    monkeypatch.setattr(queries, "get_kpi_breakdown", lambda *args: ())
    monkeypatch.setattr(queries, "get_dq_events_by_severity", lambda run_id: ())
    monkeypatch.setattr(queries, "get_dq_events_by_rule", lambda run_id: ())
    monkeypatch.setattr(queries, "get_quarantines_by_reason", lambda run_id: ())
    monkeypatch.setattr(queries, "get_recent_dq_events", lambda run_id: ())
    monkeypatch.setattr(queries, "get_run_history", lambda limit=100: ())
    return {"executive_filters": executive_filters, "ensure_calls": ensure_calls}


@pytest.fixture
def empty_run_id():
    return uuid4()



