"""Dashboard query façade: SQLite-native snapshot dispatch.

SQLite keeps its per-render snapshot. Legacy PostgreSQL queries are retired.
"""
from __future__ import annotations

from functools import wraps
import logging
from typing import Any
from uuid import UUID

from supply_chain_analytics.dashboard.sqlite_backend import dashboard_snapshot, sqlite_selected
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, TrendInterval

logger = logging.getLogger(__name__)
RUN_HISTORY_LIMIT = 100
DQ_EVIDENCE_LIMIT = 100
ANALYTICS_READY_STATUSES = ("ANALYTICS_READY", "AI_PENDING", "COMPLETED")


def _require_sqlite() -> None:
    if not sqlite_selected():
        raise RuntimeError("PostgreSQL dashboard backend is retired; only SQLite is supported.")


def _routed(query):
    @wraps(query)
    def dispatch(*args, **kwargs):
        _require_sqlite()
        with dashboard_snapshot() as snapshot:
            return snapshot.call(query.__name__, *args, **kwargs)

    dispatch.clear = lambda *args, **kwargs: None

    def uncached(*args, **kwargs):
        return dispatch(*args, **kwargs)

    dispatch.__wrapped__ = uncached
    return dispatch


def get_engine() -> Any:
    raise RuntimeError("PostgreSQL engine is retired; SQLite is authoritative.")


get_engine.clear = lambda: None


def get_kpi_service() -> Any:
    raise RuntimeError("PostgreSQL service is retired; SQLite is authoritative.")


def _legacy(*args, **kwargs) -> Any:
    raise RuntimeError("PostgreSQL query backend is retired; SQLite is authoritative.")


get_kpi_service.clear = lambda: None


@_routed
def get_plant_options() -> tuple[tuple[str, str], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_warehouse_options() -> tuple[tuple[str, str], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_customer_options() -> tuple[tuple[str, str], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_product_category_options() -> tuple[str, ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_carrier_options() -> tuple[tuple[str, str], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_filter_options(page_title: str) -> dict[str, Any]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_executive_kpis(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_manufacturing_kpis(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_inventory_kpis(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_delivery_freight_kpis(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_otif_trend(filters: AnalyticsFilters, interval: TrendInterval):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_production_trend(filters: AnalyticsFilters, interval: TrendInterval):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_freight_cost_trend(filters: AnalyticsFilters, interval: TrendInterval):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_stockout_by_warehouse(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_freight_by_carrier(filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_kpi_breakdown(kpi_key: str, dimension: BreakdownDimension, filters: AnalyticsFilters):
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_run_freshness() -> dict[str, Any]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_dq_events_by_severity(run_id: UUID) -> tuple[dict[str, Any], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_dq_events_by_rule(run_id: UUID, limit: int = 25) -> tuple[dict[str, Any], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_recent_dq_events(run_id: UUID, limit: int = DQ_EVIDENCE_LIMIT) -> tuple[dict[str, Any], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_quarantines_by_reason(run_id: UUID, limit: int = 25) -> tuple[dict[str, Any], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


@_routed
def get_run_history(limit: int = RUN_HISTORY_LIMIT) -> tuple[dict[str, Any], ...]:
    raise RuntimeError("Must be dispatched through dashboard_snapshot")


def log_query_failure(context: str, exc: Exception) -> None:
    logger.error("dashboard query failed", extra={"context": context, "error_type": type(exc).__name__})
