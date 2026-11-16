"""Unit tests for the operation registry and parameter injection safeguards."""
from unittest.mock import MagicMock
import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
)
from supply_chain_analytics.chatbot.registry import AnalyticsOperationRegistry
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, TrendInterval


@pytest.fixture
def registry():
    return AnalyticsOperationRegistry()


def test_registry_validate_kpi_value_missing_key(registry):
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE)
    with pytest.raises(AnalyticsContractError, match="kpi_key is required"):
        registry.validate_request(req)


def test_registry_validate_kpi_value_unknown_key(registry):
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="non_existent_kpi")
    with pytest.raises(AnalyticsContractError, match="Unknown kpi_key"):
        registry.validate_request(req)


def test_registry_validate_kpi_bundle_invalid_domain(registry):
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_BUNDLE, domain="finance")
    with pytest.raises(AnalyticsContractError, match="Unsupported domain"):
        registry.validate_request(req)


def test_registry_validate_kpi_trend_missing_interval(registry):
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_TREND, kpi_key="otif_pct")
    with pytest.raises(AnalyticsContractError, match="Valid interval required"):
        registry.validate_request(req)


def test_registry_validate_kpi_breakdown_unsupported_dimension(registry):
    # otif_pct is in delivery; it does NOT support PLANT dimension
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_BREAKDOWN,
        kpi_key="otif_pct",
        dimension=BreakdownDimension.PLANT,
    )
    with pytest.raises(AnalyticsContractError, match="is not supported for 'otif_pct'"):
        registry.validate_request(req)


def test_registry_validate_carrier_metrics_disallowed_filters(registry):
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_METRICS,
        filters=AnalyticsFilters(plant_ids=("PL1",)),
    )
    with pytest.raises(AnalyticsContractError, match="plant_ids and warehouse_ids are not supported"):
        registry.validate_request(req)


def test_registry_validate_entity_lookup_unsupported_type(registry):
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ENTITY_LOOKUP,
        entity_type="bank_account",
    )
    with pytest.raises(AnalyticsContractError, match="Unsupported entity_type"):
        registry.validate_request(req)


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "'; DROP TABLE customers; --",
        "1; DELETE FROM shipments WHERE 1=1;",
        "' OR '1'='1",
        "admin' UNION SELECT * FROM users --",
        "test/* inline comment */",
        "CAR1; ATTACH DATABASE 'evil.db' AS evil;",
    ],
)
def test_registry_rejects_sql_injection_in_query_text(registry, malicious_sql):
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ENTITY_LOOKUP,
        entity_type="customer",
        query_text=malicious_sql,
    )
    with pytest.raises(AnalyticsContractError, match="Rejected potentially unsafe parameter value"):
        registry.validate_request(req)


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "C1'; DROP TABLE orders; --",
        "C1' OR '1'='1",
        "C1; PRAGMA query_only=0;",
    ],
)
def test_registry_rejects_sql_injection_in_filters(registry, malicious_sql):
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=(malicious_sql,)),
    )
    with pytest.raises(AnalyticsContractError, match="Rejected potentially unsafe parameter value"):
        registry.validate_request(req)


def test_registry_dispatch_routing(registry):
    engine = MagicMock()
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct")
    registry.dispatch(req, engine)
    engine.execute_kpi_value.assert_called_once_with(req)
