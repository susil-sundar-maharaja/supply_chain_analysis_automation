"""Cached M6 façade and bounded, read-only operational dashboard queries."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import streamlit as st
from sqlalchemy import and_, func, select
from sqlalchemy.engine import Engine

from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine, database_connection
from supply_chain_analytics.kpi import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIService,
    TrendInterval,
)


from supply_chain_analytics.dashboard.sqlite_backend import route_query, sqlite_selected


logger = logging.getLogger(__name__)
RUN_HISTORY_LIMIT = 100
DQ_EVIDENCE_LIMIT = 100
ANALYTICS_READY_STATUSES = ("ANALYTICS_READY", "AI_PENDING", "COMPLETED")


@st.cache_resource
def _postgres_engine() -> Engine:
    return create_database_engine()


def get_engine() -> Engine:
    if sqlite_selected():
        raise RuntimeError("PostgreSQL engine is unavailable on the SQLite dashboard path")
    return _postgres_engine()


get_engine.clear = _postgres_engine.clear


@st.cache_resource
def get_kpi_service() -> KPIService:
    return KPIService(get_engine())


def _read(statement):
    with database_connection(get_engine()) as connection:
        return connection.execute(statement).mappings().all()


def _option_rows(column, label_column=None) -> tuple[tuple[str, str], ...]:
    label_expr = label_column if label_column is not None else column
    statement = (
        select(column, label_expr)
        .where(column.is_not(None))
        .order_by(column)
        .limit(1000)
    )
    rows = _read(statement)
    return tuple(
        (str(row[column.key]), str(row[label_expr.key] or row[column.key]))
        for row in rows
    )


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_plant_options() -> tuple[tuple[str, str], ...]:
    return _option_rows(tables.plants.c.plant_id)


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_warehouse_options() -> tuple[tuple[str, str], ...]:
    return _option_rows(tables.warehouses.c.warehouse_id)


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_customer_options() -> tuple[tuple[str, str], ...]:
    return _option_rows(tables.customers.c.customer_id, tables.customers.c.customer_name)


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_product_category_options() -> tuple[str, ...]:
    rows = _read(
        select(tables.products.c.product_category)
        .where(tables.products.c.product_category.is_not(None))
        .distinct()
        .order_by(tables.products.c.product_category)
        .limit(1000)
    )
    return tuple(str(row["product_category"]) for row in rows)


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_carrier_options() -> tuple[tuple[str, str], ...]:
    return _option_rows(tables.carriers.c.carrier_id, tables.carriers.c.carrier_name)


@route_query
@st.cache_data(ttl=300, show_spinner=False)
def get_filter_options(page_title: str) -> dict[str, Any]:
    """Read only the dimension options applicable to the active business page."""
    options: dict[str, Any] = {}
    customers = tables.customers
    products = tables.products
    plants = tables.plants
    warehouses = tables.warehouses
    carriers = tables.carriers
    statement_map = {
        "customers": select(customers.c.customer_id, customers.c.customer_name)
        .where(customers.c.customer_id.is_not(None))
        .order_by(customers.c.customer_id)
        .limit(1000),
        "categories": select(products.c.product_category)
        .where(products.c.product_category.is_not(None))
        .distinct()
        .order_by(products.c.product_category)
        .limit(1000),
    }
    if page_title == "Manufacturing":
        statement_map["plants"] = (
            select(plants.c.plant_id)
            .order_by(plants.c.plant_id)
            .limit(1000)
        )
    elif page_title == "Inventory":
        statement_map["warehouses"] = (
            select(warehouses.c.warehouse_id)
            .order_by(warehouses.c.warehouse_id)
            .limit(1000)
        )
    elif page_title == "Delivery & Freight":
        statement_map["carriers"] = (
            select(carriers.c.carrier_id, carriers.c.carrier_name)
            .order_by(carriers.c.carrier_id)
            .limit(1000)
        )

    with database_connection(get_engine()) as connection:
        for name, statement in statement_map.items():
            rows = connection.execute(statement).mappings().all()
            if name == "categories":
                options[name] = tuple(str(row["product_category"]) for row in rows)
            elif name == "customers":
                options[name] = tuple(
                    (str(row["customer_id"]), str(row["customer_name"] or row["customer_id"]))
                    for row in rows
                )
            elif name == "carriers":
                options[name] = tuple(
                    (str(row["carrier_id"]), str(row["carrier_name"] or row["carrier_id"]))
                    for row in rows
                )
            elif name == "plants":
                options[name] = tuple((str(row["plant_id"]), str(row["plant_id"])) for row in rows)
            else:
                options[name] = tuple((str(row["warehouse_id"]), str(row["warehouse_id"])) for row in rows)
    return options


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_executive_kpis(filters: AnalyticsFilters):
    return get_kpi_service().get_executive_kpis(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_manufacturing_kpis(filters: AnalyticsFilters):
    return get_kpi_service().get_manufacturing_kpis(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_inventory_kpis(filters: AnalyticsFilters):
    return get_kpi_service().get_inventory_kpis(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_delivery_freight_kpis(filters: AnalyticsFilters):
    return get_kpi_service().get_delivery_freight_kpis(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_otif_trend(filters: AnalyticsFilters, interval: TrendInterval):
    return get_kpi_service().get_otif_trend(filters, interval)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_production_trend(filters: AnalyticsFilters, interval: TrendInterval):
    return get_kpi_service().get_production_trend(filters, interval)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_stockout_by_warehouse(filters: AnalyticsFilters):
    return get_kpi_service().get_stockout_by_warehouse(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_freight_by_carrier(filters: AnalyticsFilters):
    return get_kpi_service().get_freight_by_carrier(filters)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_kpi_breakdown(kpi_key: str, dimension: BreakdownDimension, filters: AnalyticsFilters):
    return get_kpi_service().get_kpi_breakdown(kpi_key, dimension, filters)


@route_query
@st.cache_data(ttl=30, show_spinner=False)
def get_run_freshness() -> dict[str, Any]:
    runs = tables.ingestion_runs
    latest = _read(
        select(
            runs.c.ingestion_run_id,
            runs.c.status,
            runs.c.received_at,
            runs.c.completed_at,
            runs.c.source_row_count,
            runs.c.accepted_row_count,
            runs.c.quarantined_row_count,
            runs.c.duplicate_row_count,
            runs.c.warning_count,
            runs.c.error_count,
        )
        .order_by(runs.c.received_at.desc(), runs.c.ingestion_run_id.desc())
        .limit(1)
    )
    successful = _read(
        select(runs.c.ingestion_run_id, runs.c.received_at, runs.c.completed_at)
        .where(runs.c.status.in_(ANALYTICS_READY_STATUSES))
        .order_by(runs.c.received_at.desc(), runs.c.ingestion_run_id.desc())
        .limit(1)
    )
    latest_row = dict(latest[0]) if latest else None
    successful_row = dict(successful[0]) if successful else None
    stale = bool(
        latest_row
        and latest_row["status"] not in ANALYTICS_READY_STATUSES
        and successful_row
        and (latest_row["received_at"], latest_row["ingestion_run_id"])
        > (successful_row["received_at"], successful_row["ingestion_run_id"])
    )
    return {
        "latest": latest_row,
        "last_successful": successful_row,
        "stale": stale,
    }


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_dq_events_by_severity(run_id: UUID) -> tuple[dict[str, Any], ...]:
    events = tables.data_quality_events
    rows = _read(
        select(events.c.severity, func.count().label("event_count"))
        .where(events.c.ingestion_run_id == run_id)
        .group_by(events.c.severity)
        .order_by(events.c.severity)
    )
    return tuple(dict(row) for row in rows)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_dq_events_by_rule(run_id: UUID, limit: int = 25) -> tuple[dict[str, Any], ...]:
    events = tables.data_quality_events
    rows = _read(
        select(events.c.rule_code, func.count().label("event_count"))
        .where(events.c.ingestion_run_id == run_id)
        .group_by(events.c.rule_code)
        .order_by(func.count().desc(), events.c.rule_code)
        .limit(max(1, min(limit, 100)))
    )
    return tuple(dict(row) for row in rows)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_recent_dq_events(run_id: UUID, limit: int = DQ_EVIDENCE_LIMIT) -> tuple[dict[str, Any], ...]:
    events = tables.data_quality_events
    rows = _read(
        select(
            events.c.ingestion_run_id,
            events.c.severity,
            events.c.rule_code,
            events.c.action,
            events.c.record_type,
            events.c.source_row_number,
            events.c.created_at,
        )
        .where(events.c.ingestion_run_id == run_id)
        .order_by(events.c.created_at.desc(), events.c.event_id.desc())
        .limit(max(1, min(limit, 500)))
    )
    return tuple(dict(row) for row in rows)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_quarantines_by_reason(run_id: UUID, limit: int = 25) -> tuple[dict[str, Any], ...]:
    quarantines = tables.quarantined_records
    rows = _read(
        select(
            quarantines.c.reason_code,
            quarantines.c.record_type,
            func.count().label("record_count"),
        )
        .where(quarantines.c.ingestion_run_id == run_id)
        .group_by(quarantines.c.reason_code, quarantines.c.record_type)
        .order_by(func.count().desc(), quarantines.c.reason_code)
        .limit(max(1, min(limit, 100)))
    )
    return tuple(dict(row) for row in rows)


@route_query
@st.cache_data(ttl=60, show_spinner=False)
def get_run_history(limit: int = RUN_HISTORY_LIMIT) -> tuple[dict[str, Any], ...]:
    runs = tables.ingestion_runs
    files = tables.ingestion_files
    rows = _read(
        select(
            runs.c.ingestion_run_id,
            func.coalesce(files.c.original_filename, runs.c.original_filename).label("original_filename"),
            runs.c.status,
            runs.c.received_at,
            runs.c.started_at,
            runs.c.completed_at,
            runs.c.source_row_count,
            runs.c.accepted_row_count,
            runs.c.quarantined_row_count,
            runs.c.duplicate_row_count,
            runs.c.warning_count,
            runs.c.error_count,
            runs.c.failure_code,
            runs.c.replay_of_run_id,
        )
        .select_from(runs.outerjoin(files, runs.c.file_id == files.c.file_id))
        .order_by(runs.c.received_at.desc())
        .limit(max(1, min(limit, RUN_HISTORY_LIMIT)))
    )
    return tuple(dict(row) for row in rows)


def log_query_failure(context: str, exc: Exception) -> None:
    logger.error("dashboard query failed", extra={"context": context, "error_type": type(exc).__name__})
