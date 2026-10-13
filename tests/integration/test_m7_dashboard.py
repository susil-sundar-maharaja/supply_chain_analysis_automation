from __future__ import annotations

import os

import pytest
from sqlalchemy import func, select

from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.kpi import AnalyticsFilters, BreakdownDimension, KPIService, TrendInterval
from tests.integration._database import require_integration_database


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_M7_DB_TESTS") != "1",
    reason="explicit read-only M7 PostgreSQL verification; set RUN_M7_DB_TESTS=1",
)


def _database_snapshot(connection) -> dict[str, int | tuple[tuple[str, int], ...]]:
    snapshot: dict[str, int | tuple[tuple[str, int], ...]] = {}
    for table in tables.metadata.tables.values():
        if table.schema == "analytics" or table.name in {
            "ingestion_runs",
            "ingestion_files",
            "data_quality_events",
            "quarantined_records",
        }:
            snapshot[table.fullname] = int(
                connection.scalar(select(func.count()).select_from(table)) or 0
            )
    runs = tables.ingestion_runs
    snapshot["ops.ingestion_runs.status_counts"] = tuple(
        (str(row.status), int(row.count))
        for row in connection.execute(
            select(runs.c.status, func.count().label("count")).group_by(runs.c.status).order_by(runs.c.status)
        )
    )
    return snapshot


def test_m7_dashboard_queries_are_read_only_against_postgresql(monkeypatch) -> None:
    engine = create_database_engine()
    require_integration_database(engine)
    monkeypatch.setattr(queries, "get_engine", lambda: engine)
    monkeypatch.setattr(queries, "get_kpi_service", lambda: KPIService(engine))
    queries.get_run_freshness.clear()
    queries.get_run_history.clear()
    queries.get_filter_options.clear()
    try:
        with engine.connect() as connection:
            before = _database_snapshot(connection)

        filters = AnalyticsFilters()
        executive = queries.get_executive_kpis.__wrapped__(filters)
        manufacturing = queries.get_manufacturing_kpis.__wrapped__(filters)
        inventory = queries.get_inventory_kpis.__wrapped__(filters)
        delivery = queries.get_delivery_freight_kpis.__wrapped__(filters)
        assert len(executive.results) == 20
        assert len(manufacturing.results) == 6
        assert len(inventory.results) == 3
        assert len(delivery.results) == 11

        queries.get_otif_trend.__wrapped__(filters, TrendInterval.MONTH)
        queries.get_production_trend.__wrapped__(filters, TrendInterval.MONTH)
        queries.get_stockout_by_warehouse.__wrapped__(filters)
        queries.get_freight_by_carrier.__wrapped__(filters)
        queries.get_kpi_breakdown.__wrapped__("otif_pct", BreakdownDimension.CUSTOMER, filters)

        for page in ("Executive Overview", "Manufacturing", "Inventory", "Delivery & Freight", "Customer & Product"):
            queries.get_filter_options.__wrapped__(page)
        freshness = queries.get_run_freshness.__wrapped__()
        history = queries.get_run_history.__wrapped__(100)
        assert len(history) <= 100
        if freshness["latest"]:
            run_id = freshness["latest"]["ingestion_run_id"]
            queries.get_dq_events_by_severity.__wrapped__(run_id)
            queries.get_dq_events_by_rule.__wrapped__(run_id)
            queries.get_quarantines_by_reason.__wrapped__(run_id)
            queries.get_recent_dq_events.__wrapped__(run_id)

        with engine.connect() as connection:
            after = _database_snapshot(connection)
        assert after == before
    finally:
        engine.dispose()
