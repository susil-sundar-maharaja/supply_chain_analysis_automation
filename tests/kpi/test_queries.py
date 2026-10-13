from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.dialects import postgresql

from supply_chain_analytics.kpi import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIContractError,
)
from supply_chain_analytics.kpi.queries import (
    breakdown_statement,
    service_kpis_statement,
)


def test_service_carrier_filter_uses_exists_not_a_multiplying_join() -> None:
    statement = service_kpis_statement(AnalyticsFilters(carrier_ids=("C1",)))
    compiled = str(statement.compile(dialect=postgresql.dialect()))
    assert "EXISTS" in compiled
    assert "shipments.carrier_id IN" in compiled
    assert "JOIN analytics.shipments" not in compiled


def test_carrier_breakdown_is_rejected_for_line_service_kpis() -> None:
    with pytest.raises(KPIContractError, match="carrier breakdown is unsupported"):
        breakdown_statement(
            "otif_pct", BreakdownDimension.CARRIER, AnalyticsFilters()
        )


def test_date_filters_are_bound_parameters() -> None:
    statement = service_kpis_statement(
        AnalyticsFilters(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )
    )
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "2026-01-01" not in sql
    assert "promised_delivery_date >=" in sql
    assert compiled.params


def test_unknown_kpi_breakdown_is_rejected() -> None:
    with pytest.raises(KPIContractError, match="not implemented"):
        breakdown_statement(
            "unknown", BreakdownDimension.CUSTOMER, AnalyticsFilters()
        )
