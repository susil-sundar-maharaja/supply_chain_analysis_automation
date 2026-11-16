"""Operation registry and parameter validation for read-only analytics."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
)
from supply_chain_analytics.chatbot.diagnostic_recipes import get_recipe
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import BreakdownDimension, TrendInterval
from supply_chain_analytics.sqlite_poc_kpi import SPECS

if TYPE_CHECKING:
    from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine

_SUSPICIOUS_SQL_PATTERNS = re.compile(
    r"(?:;\s*(?:DROP|DELETE|UPDATE|INSERT|ALTER|ATTACH|DETACH|PRAGMA|EXEC)\b)|"
    r"(?:--)|"
    r"(?:/\*)|"
    r"(?:\*/)|"
    r"(?:\bUNION\s+(?:ALL\s+)?SELECT\b)|"
    r"(?:\bOR\s+['\"]?1['\"]?\s*=\s*['\"]?1['\"]?)",
    re.IGNORECASE,
)

_VALID_DOMAINS = frozenset({"executive", "manufacturing", "inventory", "delivery_freight"})
_VALID_ENTITY_TYPES = frozenset({"customer", "carrier", "product_category", "plant", "warehouse", "product"})


class AnalyticsOperationRegistry:
    """Strict gate for registered analytics operations.

    Validates that incoming requests conform to allowed operations, approved KPI
    keys, supported dimensions, and clean string parameters. Prevents SQL injection
    and denies arbitrary SQL execution.
    """

    def validate_request(self, request: AnalyticsQueryRequest) -> None:
        """Validate request structure, parameters, and security constraints."""
        self._check_injection_patterns(request)

        op = request.operation
        if op == AnalyticsOperationType.KPI_VALUE:
            self._validate_kpi_value(request)
        elif op == AnalyticsOperationType.KPI_BUNDLE:
            self._validate_kpi_bundle(request)
        elif op == AnalyticsOperationType.KPI_TREND:
            self._validate_kpi_trend(request)
        elif op == AnalyticsOperationType.KPI_BREAKDOWN:
            self._validate_kpi_breakdown(request)
        elif op == AnalyticsOperationType.ALL_KPI_TRENDS:
            self._validate_all_kpi_trends(request)
        elif op == AnalyticsOperationType.CARRIER_METRICS:
            self._validate_carrier_metrics(request)
        elif op == AnalyticsOperationType.ENTITY_LOOKUP:
            self._validate_entity_lookup(request)
        elif op in (AnalyticsOperationType.COMPARE_CARRIERS, AnalyticsOperationType.RECOMMEND_CARRIER):
            if (len(request.filters.customer_ids) != 1 or len(request.filters.product_categories) > 1 or
                request.filters.plant_ids or request.filters.warehouse_ids):
                raise AnalyticsContractError("Comparison requires exactly one customer, without plant/warehouse filters")
            valid_priorities = ("cost", "speed", "otif", "reliability", "balanced", "weighted")
            if request.priority.casefold() not in valid_priorities:
                raise AnalyticsContractError(f"Unsupported carrier priority: {request.priority!r}. Choose from {valid_priorities}")
        elif op == AnalyticsOperationType.DIAGNOSE_KPI:
            self._validate_diagnose_kpi(request)
        elif op == AnalyticsOperationType.DATA_FRESHNESS:
            pass
        elif op == AnalyticsOperationType.CARRIER_RANKING:
            self._validate_carrier_ranking(request)
        elif op == AnalyticsOperationType.ROUTE_ANALYSIS:
            self._validate_route_analysis(request)
        elif op == AnalyticsOperationType.CUSTOMER_DELAY_RANKING:
            self._validate_customer_delay_ranking(request)
        elif op == AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING:
            self._validate_customer_freight_ranking(request)
        elif op == AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY:
            self._validate_supply_chain_summary(request)
        else:
            raise AnalyticsContractError(f"Unsupported operation: {op}")

    def dispatch(
        self, request: AnalyticsQueryRequest, engine: ReadOnlyAnalyticsEngine
    ) -> AnalyticsQueryResult:
        """Validate and dispatch request to the target engine method."""
        self.validate_request(request)

        handlers = {
            AnalyticsOperationType.KPI_VALUE: engine.execute_kpi_value,
            AnalyticsOperationType.KPI_BUNDLE: engine.execute_kpi_bundle,
            AnalyticsOperationType.KPI_TREND: engine.execute_kpi_trend,
            AnalyticsOperationType.KPI_BREAKDOWN: engine.execute_kpi_breakdown,
            AnalyticsOperationType.ALL_KPI_TRENDS: engine.execute_all_kpi_trends,
            AnalyticsOperationType.CARRIER_METRICS: engine.execute_carrier_metrics,
            AnalyticsOperationType.ENTITY_LOOKUP: engine.execute_entity_lookup,
            AnalyticsOperationType.COMPARE_CARRIERS: engine.execute_compare_carriers,
            AnalyticsOperationType.RECOMMEND_CARRIER: engine.execute_compare_carriers,
            AnalyticsOperationType.DIAGNOSE_KPI: engine.execute_diagnose_kpi,
            AnalyticsOperationType.DATA_FRESHNESS: engine.execute_data_freshness,
            AnalyticsOperationType.CARRIER_RANKING: engine.execute_carrier_ranking,
            AnalyticsOperationType.ROUTE_ANALYSIS: engine.execute_route_analysis,
            AnalyticsOperationType.CUSTOMER_DELAY_RANKING: engine.execute_customer_delay_ranking,
            AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING: engine.execute_customer_freight_ranking,
            AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY: engine.execute_supply_chain_summary,
        }
        handler = handlers.get(request.operation)
        if handler is None:
            raise AnalyticsContractError(f"No handler registered for {request.operation}")
        return handler(request)

    def _check_injection_patterns(self, request: AnalyticsQueryRequest) -> None:
        strings_to_check: list[str] = []
        if request.query_text:
            strings_to_check.append(request.query_text)
        if request.kpi_key:
            strings_to_check.append(request.kpi_key)
        if request.domain:
            strings_to_check.append(request.domain)
        if request.entity_type:
            strings_to_check.append(request.entity_type)
        if request.priority:
            strings_to_check.append(request.priority)
        if request.origin:
            strings_to_check.append(request.origin)
        if request.destination:
            strings_to_check.append(request.destination)

        filters = request.filters
        if filters.origin:
            strings_to_check.append(filters.origin)
        if filters.destination:
            strings_to_check.append(filters.destination)
        for field_name in (
            "plant_ids",
            "warehouse_ids",
            "customer_ids",
            "product_categories",
            "carrier_ids",
        ):
            values = getattr(filters, field_name, ())
            strings_to_check.extend(values)

        for text in strings_to_check:
            if _SUSPICIOUS_SQL_PATTERNS.search(text):
                raise AnalyticsContractError(f"Rejected potentially unsafe parameter value: {text!r}")

    def _validate_kpi_value(self, request: AnalyticsQueryRequest) -> None:
        if not request.kpi_key:
            raise AnalyticsContractError("kpi_key is required for operation 'kpi_value'")
        if request.kpi_key not in META:
            raise AnalyticsContractError(f"Unknown kpi_key: {request.kpi_key!r}")

    def _validate_kpi_bundle(self, request: AnalyticsQueryRequest) -> None:
        if not request.domain:
            raise AnalyticsContractError("domain is required for operation 'kpi_bundle'")
        if request.domain not in _VALID_DOMAINS:
            raise AnalyticsContractError(f"Unsupported domain: {request.domain!r}. Allowed: {sorted(_VALID_DOMAINS)}")

    def _validate_kpi_trend(self, request: AnalyticsQueryRequest) -> None:
        if not request.kpi_key:
            raise AnalyticsContractError("kpi_key is required for operation 'kpi_trend'")
        if request.kpi_key not in META:
            raise AnalyticsContractError(f"Unknown kpi_key: {request.kpi_key!r}")
        if not isinstance(request.interval, TrendInterval):
            raise AnalyticsContractError(f"Valid interval required for 'kpi_trend', got: {request.interval!r}")

    def _validate_kpi_breakdown(self, request: AnalyticsQueryRequest) -> None:
        if not request.kpi_key:
            raise AnalyticsContractError("kpi_key is required for operation 'kpi_breakdown'")
        if request.kpi_key not in META:
            raise AnalyticsContractError(f"Unknown kpi_key: {request.kpi_key!r}")
        if not isinstance(request.dimension, BreakdownDimension):
            raise AnalyticsContractError(f"Valid dimension required for 'kpi_breakdown', got: {request.dimension!r}")

        spec = SPECS.get(request.kpi_key)
        if spec is not None and request.dimension not in spec.dimensions:
            raise AnalyticsContractError(
                f"Breakdown dimension {request.dimension.value!r} is not supported for {request.kpi_key!r}"
            )

    def _validate_all_kpi_trends(self, request: AnalyticsQueryRequest) -> None:
        if not isinstance(request.interval, TrendInterval):
            raise AnalyticsContractError(f"Valid interval required for 'all_kpi_trends', got: {request.interval!r}")

    def _validate_carrier_metrics(self, request: AnalyticsQueryRequest) -> None:
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for carrier metrics")

    def _validate_entity_lookup(self, request: AnalyticsQueryRequest) -> None:
        if not request.entity_type:
            raise AnalyticsContractError("entity_type is required for operation 'entity_lookup'")
        if request.entity_type not in _VALID_ENTITY_TYPES:
            raise AnalyticsContractError(
                f"Unsupported entity_type: {request.entity_type!r}. Allowed: {sorted(_VALID_ENTITY_TYPES)}"
            )

    def _validate_diagnose_kpi(self, request: AnalyticsQueryRequest) -> None:
        if not request.kpi_key:
            raise AnalyticsContractError("kpi_key is required for operation 'diagnose_kpi'")
        if request.kpi_key not in META:
            raise AnalyticsContractError(f"Unknown kpi_key: {request.kpi_key!r}")
        if request.dimension is not None and not isinstance(request.dimension, BreakdownDimension):
            raise AnalyticsContractError(f"Valid dimension required for 'diagnose_kpi', got: {request.dimension!r}")

    def _validate_carrier_ranking(self, request: AnalyticsQueryRequest) -> None:
        valid_priorities = ("reliability", "speed", "cost", "balanced")
        if request.priority not in valid_priorities:
            raise AnalyticsContractError(
                f"Unsupported carrier ranking priority: {request.priority!r}. Choose from: {sorted(valid_priorities)}."
            )
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for carrier ranking")

    def _validate_route_analysis(self, request: AnalyticsQueryRequest) -> None:
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for route analysis")

    def _validate_customer_delay_ranking(self, request: AnalyticsQueryRequest) -> None:
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for customer delay ranking")

    def _validate_customer_freight_ranking(self, request: AnalyticsQueryRequest) -> None:
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for customer freight ranking")

    def _validate_supply_chain_summary(self, request: AnalyticsQueryRequest) -> None:
        if request.filters.plant_ids or request.filters.warehouse_ids:
            raise AnalyticsContractError("plant_ids and warehouse_ids are not supported for general supply chain summary")
