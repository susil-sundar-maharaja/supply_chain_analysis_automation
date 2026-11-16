"""Unit tests for chatbot contracts and request/response immutability."""
from datetime import date
from decimal import Decimal
import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    DataLimitation,
    EvidenceConfidence,
    EvidenceKind,
    SupportingEvidence,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, KPIContractError, TrendInterval


def test_analytics_query_request_defaults_and_valid():
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct")
    assert req.operation == AnalyticsOperationType.KPI_VALUE
    assert req.kpi_key == "otif_pct"
    assert req.limit == 100
    assert req.filters == AnalyticsFilters()


def test_analytics_query_request_string_conversion():
    req = AnalyticsQueryRequest(operation="kpi_bundle", domain="executive")  # type: ignore[arg-type]
    assert req.operation == AnalyticsOperationType.KPI_BUNDLE


def test_analytics_query_request_invalid_operation():
    with pytest.raises(AnalyticsContractError, match="Unsupported operation"):
        AnalyticsQueryRequest(operation="arbitrary_query")  # type: ignore[arg-type]


def test_analytics_query_request_invalid_limit():
    with pytest.raises(AnalyticsContractError, match="limit must be an integer between 1 and 1000"):
        AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, limit=0)

    with pytest.raises(AnalyticsContractError, match="limit must be an integer between 1 and 1000"):
        AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, limit=1001)

    with pytest.raises(AnalyticsContractError, match="limit must be an integer between 1 and 1000"):
        AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, limit="100")  # type: ignore[arg-type]


def test_analytics_query_request_invalid_query_text():
    with pytest.raises(AnalyticsContractError, match="query_text must be a string"):
        AnalyticsQueryRequest(operation=AnalyticsOperationType.ENTITY_LOOKUP, query_text=123)  # type: ignore[arg-type]

    with pytest.raises(AnalyticsContractError, match="query_text cannot exceed 256 characters"):
        AnalyticsQueryRequest(operation=AnalyticsOperationType.ENTITY_LOOKUP, query_text="a" * 257)


def test_analytics_query_request_immutability():
    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct")
    with pytest.raises(AttributeError):
        req.kpi_key = "defect_rate_pct"  # type: ignore[misc]


def test_supporting_evidence_immutability():
    evidence = SupportingEvidence(numerator=10, denominator=20, eligible_rows=20)
    assert evidence.numerator == 10
    assert evidence.denominator == 20
    assert evidence.eligible_rows == 20
    with pytest.raises(AttributeError):
        evidence.eligible_rows = 50  # type: ignore[misc]


def test_analytics_evidence_item_immutability():
    item = AnalyticsEvidenceItem(
        metric_name="otif_pct",
        calculated_value=Decimal("50.0"),
        unit="percent",
        date_basis="promised_delivery_date",
        evidence_kind=EvidenceKind.EVIDENCE,
        confidence=EvidenceConfidence.HIGH,
    )
    assert item.metric_name == "otif_pct"
    assert item.calculated_value == Decimal("50.0")
    with pytest.raises(AttributeError):
        item.calculated_value = Decimal("100.0")  # type: ignore[misc]


def test_analytics_query_result_immutability():
    res = AnalyticsQueryResult(
        operation=AnalyticsOperationType.KPI_VALUE,
        filters_applied=AnalyticsFilters(),
        items=(),
        general_limitations=(),
    )
    assert res.operation == AnalyticsOperationType.KPI_VALUE
    assert res.items == ()
    with pytest.raises(AttributeError):
        res.items = ()  # type: ignore[misc]


def test_date_filters_validation():
    # Valid date filters
    valid_filters = AnalyticsFilters(start_date=date(2026, 1, 1), end_date=date(2026, 1, 31))
    assert valid_filters.start_date == date(2026, 1, 1)

    # Inverted dates rejected by AnalyticsFilters
    with pytest.raises(KPIContractError, match="start_date must be on or before end_date"):
        AnalyticsFilters(start_date=date(2026, 2, 1), end_date=date(2026, 1, 1))

    # Single-ended dates rejected by AnalyticsFilters
    with pytest.raises(KPIContractError, match="start_date and end_date must be supplied together"):
        AnalyticsFilters(start_date=date(2026, 1, 1))
