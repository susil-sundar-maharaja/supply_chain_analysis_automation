"""Bounded M6 analytical evidence captured in one PostgreSQL snapshot."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, func, select, text

from supply_chain_analytics.ai.models import (
    EvidenceContractError, EvidenceItem, EvidenceSnapshot, canonical_json,
)
from supply_chain_analytics.database import tables
from supply_chain_analytics.kpi.models import AnalyticsFilters, TrendInterval
from supply_chain_analytics.kpi.service import KPIService


def _filter_dict(filters: AnalyticsFilters) -> dict[str, Any]:
    value = asdict(filters)
    return {key: sorted(item) if isinstance(item, tuple) else item for key, item in value.items()}


def compatible_scopes(filters: AnalyticsFilters) -> dict[str, AnalyticsFilters]:
    """Keep shared filters and only the domain's supported dimension."""
    return {
        "manufacturing": replace(filters, warehouse_ids=(), carrier_ids=()),
        "inventory": replace(filters, plant_ids=(), carrier_ids=()),
        "delivery_freight": replace(filters, plant_ids=(), warehouse_ids=()),
    }


def _kpi_facts(result: Any, scope: str) -> dict[str, Any]:
    return {
        "key": result.key, "label": result.label, "value": result.value,
        "unit": result.unit, "date_basis": result.date_basis,
        "numerator": result.numerator, "denominator": result.denominator,
        "eligible_rows": result.eligible_rows, "excluded_rows": result.excluded_rows,
        "date_unscoped_rows": result.date_unscoped_rows,
        "period_start": result.period_start, "period_end": result.period_end,
        "comparison_value": result.comparison_value,
        "absolute_change": result.absolute_change,
        "percentage_change": result.percentage_change, "filter_scope": scope,
    }


def assemble_evidence(
    run_id: UUID, filters: AnalyticsFilters, service: KPIService,
    dq_counts: tuple[tuple[str, str, int], ...], *,
    captured_at: datetime | None = None,
) -> EvidenceSnapshot:
    """Assemble a deterministic, fully bounded snapshot from M6 contracts."""
    scopes = compatible_scopes(filters)
    bundles = {
        "manufacturing": service.get_manufacturing_kpis(scopes["manufacturing"]),
        "inventory": service.get_inventory_kpis(scopes["inventory"]),
        "delivery_freight": service.get_delivery_freight_kpis(scopes["delivery_freight"]),
    }
    if not any(item.eligible_rows > 0 and item.value is not None
               for bundle in bundles.values() for item in bundle.results):
        raise EvidenceContractError("no eligible analytical evidence")
    items = [
        EvidenceItem.from_facts(f"kpi:{result.key}", "kpi", _kpi_facts(result, domain))
        for domain, bundle in bundles.items() for result in bundle.results
    ]
    trends = (
        ("delivery_freight", service.get_otif_trend(scopes["delivery_freight"], TrendInterval.MONTH)),
        ("manufacturing", service.get_production_trend(scopes["manufacturing"], TrendInterval.MONTH)),
    )
    for domain, points in trends:
        for point in sorted(points, key=lambda value: value.period_start)[-3:]:
            items.append(EvidenceItem.from_facts(
                f"trend:{point.kpi_key}:{point.interval}:{point.period_start}", "trend",
                {"key": point.kpi_key, "interval": point.interval, "period_start": point.period_start,
                 "value": point.value, "numerator": point.numerator,
                 "denominator": point.denominator, "eligible_rows": point.eligible_rows,
                 "excluded_rows": point.excluded_rows,
                 "unit": "percent", "date_basis": "promised_delivery_date" if domain == "delivery_freight" else "actual_completion_date",
                 "filter_scope": domain},
            ))
    breakdowns = (
        ("inventory", service.get_stockout_by_warehouse(scopes["inventory"])),
        ("delivery_freight", service.get_freight_by_carrier(scopes["delivery_freight"])),
    )
    for domain, rows in breakdowns:
        ranked = sorted(rows, key=lambda row: (-(row.result.value or Decimal(0)), str(row.dimension_value)))[:3]
        for rank, row in enumerate(ranked, 1):
            items.append(EvidenceItem.from_facts(
                f"breakdown:{row.kpi_key}:{row.dimension}:{rank}", "breakdown",
                {**_kpi_facts(row.result, domain), "dimension": row.dimension,
                 "dimension_value": row.dimension_value, "rank": rank},
            ))
    for rule, severity, count in dq_counts:
        items.append(EvidenceItem.from_facts(
            f"dq:{rule}:{severity}", "data_quality_count",
            {"rule_code": rule, "severity": severity, "count": count},
        ))
    return EvidenceSnapshot(
        associated_run_id=run_id, captured_at=captured_at or datetime.now(timezone.utc),
        requested_filters_json=canonical_json(_filter_dict(filters)),
        filter_scopes_json=canonical_json({name: _filter_dict(scope) for name, scope in scopes.items()}),
        items=tuple(items),
    )


def build_evidence(engine: Engine, run_id: UUID, filters: AnalyticsFilters) -> EvidenceSnapshot:
    """Read M6 and run-scoped DQ under one read-only repeatable-read transaction."""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            run_status = connection.execute(select(tables.ingestion_runs.c.status).where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            )).scalar_one_or_none()
            if run_status not in {"ANALYTICS_READY", "AI_PENDING", "COMPLETED"}:
                raise EvidenceContractError("run is not analytics-ready")
            latest_success = connection.execute(select(tables.ingestion_runs.c.ingestion_run_id).where(
                tables.ingestion_runs.c.status.in_(("ANALYTICS_READY", "AI_PENDING", "COMPLETED"))
            ).order_by(tables.ingestion_runs.c.received_at.desc(),
                       tables.ingestion_runs.c.ingestion_run_id.desc()).limit(1)).scalar_one()
            if latest_success != run_id:
                raise EvidenceContractError("M6 cumulative snapshot belongs to the latest analytics-ready run")
            events = tables.data_quality_events
            dq_rows = connection.execute(select(
                events.c.rule_code, events.c.severity, func.count().label("event_count")
            ).where(events.c.ingestion_run_id == run_id).group_by(
                events.c.rule_code, events.c.severity
            ).order_by(func.count().desc(), events.c.rule_code, events.c.severity).limit(8)).all()
            return assemble_evidence(run_id, filters, KPIService(connection), tuple(
                (row.rule_code, row.severity, row.event_count) for row in dq_rows
            ))
