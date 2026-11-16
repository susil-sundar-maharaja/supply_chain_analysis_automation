"""Immutable typed contracts for the read-only analytics chatbot engine.

Defines request specifications, evidence items, limitations, and structured responses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Mapping

from supply_chain_analytics.chatbot.periods import (
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
)
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    TrendInterval,
)


class AnalyticsContractError(ValueError):
    """Raised when an unapproved operation, invalid parameter, or contract violation occurs."""


class AnalyticsOperationType(StrEnum):
    KPI_VALUE = "kpi_value"
    KPI_BUNDLE = "kpi_bundle"
    KPI_TREND = "kpi_trend"
    KPI_BREAKDOWN = "kpi_breakdown"
    ALL_KPI_TRENDS = "all_kpi_trends"
    CARRIER_METRICS = "carrier_metrics"
    ENTITY_LOOKUP = "entity_lookup"
    COMPARE_CARRIERS = "compare_carriers"
    RECOMMEND_CARRIER = "recommend_carrier"
    DIAGNOSE_KPI = "diagnose_kpi"
    DATA_FRESHNESS = "data_freshness"
    CARRIER_RANKING = "carrier_ranking"
    ROUTE_ANALYSIS = "route_analysis"
    CUSTOMER_DELAY_RANKING = "customer_delay_ranking"
    CUSTOMER_FREIGHT_RANKING = "customer_freight_ranking"
    SUPPLY_CHAIN_SUMMARY = "supply_chain_summary"


class FindingLabel(StrEnum):
    FACT = "FACT"
    HYPOTHESIS = "HYPOTHESIS"
    RECOMMENDATION = "RECOMMENDATION"


class EvidenceKind(StrEnum):
    EVIDENCE = "evidence"
    LIMITATION = "limitation"
    METADATA = "metadata"


class EvidenceConfidence(StrEnum):
    HIGH = "high"
    LOW_VOLUME = "low_volume"
    INSUFFICIENT_DATA = "insufficient_data"
    AMBIGUOUS_ATTRIBUTION = "ambiguous_attribution"


@dataclass(frozen=True, slots=True)
class DataLimitation:
    """Explicit disclosure of data boundary, missing inputs, or analytical limitations."""

    code: str
    description: str
    impact: str = ""


Numeric = Decimal | int


@dataclass(frozen=True, slots=True)
class SupportingEvidence:
    """Authoritative numeric components and row counts supporting a calculated metric."""

    numerator: Numeric | None = None
    denominator: Numeric | None = None
    eligible_rows: int = 0
    excluded_rows: int = 0
    date_unscoped_rows: int = 0
    comparison_value: Decimal | None = None
    absolute_change: Decimal | None = None
    percentage_change: Decimal | None = None
    cohort_info: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AnalyticsEvidenceItem:
    """Structured, verifiable evidence item for a single metric or slice."""

    metric_name: str
    calculated_value: Decimal | None
    unit: str
    date_basis: str
    period_start: date | None = None
    period_end: date | None = None
    evidence_kind: EvidenceKind = EvidenceKind.EVIDENCE
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    supporting_evidence: SupportingEvidence = field(default_factory=SupportingEvidence)
    limitations: tuple[DataLimitation, ...] = ()
    dimension: BreakdownDimension | None = None
    dimension_value: str | date | None = None


@dataclass(frozen=True, slots=True)
class AnalyticsQueryRequest:
    """Validated, immutable request submitted to the read-only analytics engine."""

    operation: AnalyticsOperationType
    kpi_key: str | None = None
    domain: str | None = None
    filters: AnalyticsFilters = field(default_factory=AnalyticsFilters)
    dimension: BreakdownDimension | None = None
    interval: TrendInterval | None = None
    entity_type: str | None = None
    query_text: str | None = None
    limit: int = 100
    priority: str = "balanced"
    common_currency_confirmed: bool = False
    weights: Mapping[str, Decimal] | None = None
    period_spec: PeriodSpecification | None = None
    origin: str | None = None
    destination: str | None = None
    quantity: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation, AnalyticsOperationType):
            try:
                object.__setattr__(self, "operation", AnalyticsOperationType(self.operation))
            except (ValueError, TypeError) as exc:
                raise AnalyticsContractError(f"Unsupported operation: {self.operation}") from exc

        if not isinstance(self.filters, AnalyticsFilters):
            raise AnalyticsContractError("filters must be an instance of AnalyticsFilters")

        if type(self.limit) is not int or not (1 <= self.limit <= 1000):
            raise AnalyticsContractError("limit must be an integer between 1 and 1000")

        if self.query_text is not None:
            if not isinstance(self.query_text, str):
                raise AnalyticsContractError("query_text must be a string")
            if len(self.query_text) > 256:
                raise AnalyticsContractError("query_text cannot exceed 256 characters")

        period = self.period_spec
        if period is not None:
            if not isinstance(period, PeriodSpecification):
                raise AnalyticsContractError("period_spec must be an instance of PeriodSpecification")
            self._validate_period(period)

    def _validate_period(self, period: PeriodSpecification) -> None:
        start, end = period.start_date, period.end_date
        if type(start) is not date or type(end) is not date or start > end:
            raise AnalyticsContractError("period_spec must have ordered current dates")
        if (self.filters.start_date, self.filters.end_date) != (start, end):
            raise AnalyticsContractError("Current filter dates must match period_spec")
        if type(period.current_days) is not int or period.current_days != (end - start).days + 1:
            raise AnalyticsContractError("Current period day count must match its boundaries")

        base_start, base_end = period.baseline_start_date, period.baseline_end_date
        if base_start is None and base_end is None and period.baseline_days is None:
            return
        if type(base_start) is not date or type(base_end) is not date or not base_start <= base_end < start:
            raise AnalyticsContractError("Baseline dates must be supplied together and precede the current period")
        if type(period.baseline_days) is not int or period.baseline_days != (base_end - base_start).days + 1:
            raise AnalyticsContractError("Baseline day count must match its boundaries")


@dataclass(frozen=True, slots=True)
class DiagnosticFinding:
    """A verified factual observation, speculative hypothesis, or recommended action."""

    label: FindingLabel
    summary: str
    metric_name: str
    date_basis: str
    evidence_ids: tuple[str, ...]
    eligible_rows: int
    excluded_rows: int = 0
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SegmentDecomposition:
    """Exact two-effect rate-change decomposition components for a single segment."""

    segment_value: str
    current_numerator: Decimal | int
    current_denominator: Decimal | int | None
    baseline_numerator: Decimal | int
    baseline_denominator: Decimal | int | None
    current_rate: Decimal | None
    baseline_rate: Decimal | None
    rate_change: Decimal | None
    numerator_effect: Decimal
    denominator_effect: Decimal
    total_effect: Decimal
    status: str = "MATCHED"  # "MATCHED", "NEW_SEGMENT", "ABSENT_SEGMENT"


@dataclass(frozen=True, slots=True)
class DecompositionResult:
    """Structured result of an exact dimensional decomposition across all segments."""

    kpi_key: str
    dimension: BreakdownDimension
    current_value: Decimal | None
    baseline_value: Decimal | None
    total_change: Decimal | None
    segments: tuple[SegmentDecomposition, ...]
    sum_numerator_effects: Decimal
    sum_denominator_effects: Decimal
    reconciled_change: Decimal
    reconciliation_discrepancy: Decimal
    is_reconciled: bool
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class CorrectiveActionItem:
    """Deterministic, evidence-backed operational investigation or check."""

    action_id: str
    observed_issue: str
    evidence_ids: tuple[str, ...]
    possible_contributing_factor: str
    suggested_investigation: str
    accountable_role: str
    follow_up_kpi: str
    measurement_window_days: int
    guardrail_kpis: tuple[str, ...] = ()
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class MetricFreshness:
    """Earliest/latest eligible dates, count and freshness boundaries for a canonical metric."""

    kpi_key: str
    date_basis: str
    view_name: str
    earliest_date: date | None
    latest_date: date | None
    total_records: int
    has_data: bool


@dataclass(frozen=True, slots=True)
class FreshnessMetadata:
    """Holistic SQLite and metric-specific data freshness details."""

    latest_attempt_run_id: str | None
    latest_attempt_status: str | None
    latest_attempt_received_at: str | None
    latest_successful_run_id: str | None
    latest_successful_completed_at: str | None
    is_stale: bool
    latest_business_date: date | None
    metrics: Mapping[str, MetricFreshness] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CarrierRankItem:
    """Deterministic ranking evaluation for a single carrier."""

    rank: int
    carrier_id: str
    carrier_name: str
    priority: str
    rank_metric_value: Decimal | None
    exclusive_otif_pct: Decimal | None = None
    exclusive_on_time_pct: Decimal | None = None
    exclusive_in_full_pct: Decimal | None = None
    exclusive_lines: int = 0
    mixed_lines: int = 0
    shipment_count: int = 0
    average_transit_time: Decimal | None = None
    average_delivery_delay: Decimal | None = None
    total_freight_cost: Decimal | None = None
    total_shipped_kg: Decimal | None = None
    freight_cost_per_kg: Decimal | None = None
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class RouteAnalysisItem:
    """Aggregated operational freight and delivery analytics for an origin-destination route."""

    rank: int
    origin: str
    destination: str
    shipment_count: int
    total_freight_cost: Decimal
    total_shipped_kg: Decimal
    freight_cost_per_kg: Decimal | None
    average_transit_time: Decimal | None
    average_delivery_delay: Decimal | None
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class CustomerDelayItem:
    """Customer-level delivery delay impact and line punctuality metrics."""

    rank: int
    customer_id: str
    customer_name: str
    late_lines: int
    eligible_lines: int
    late_line_rate_pct: Decimal | None
    on_time_delivery_pct: Decimal | None
    delayed_shipment_count: int
    total_delay_days: int
    average_delay_days: Decimal | None
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class CustomerFreightItem:
    """Customer-level freight spending and transportation exposure."""

    rank: int
    customer_id: str
    customer_name: str
    total_freight_cost: Decimal
    total_shipped_kg: Decimal
    freight_cost_per_kg: Decimal | None
    shipment_count: int
    order_line_count: int
    confidence: EvidenceConfidence = EvidenceConfidence.HIGH
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class SupplyChainSummary:
    """Executive logistics and delivery performance health summary."""

    otif_pct: Decimal | None
    on_time_delivery_pct: Decimal | None
    in_full_pct: Decimal | None
    average_delivery_delay: Decimal | None
    total_freight_cost: Decimal | None
    freight_cost_per_kg: Decimal | None
    average_transit_time: Decimal | None
    primary_bottleneck: str
    bottleneck_description: str
    top_delay_reasons: tuple[tuple[str, int], ...] = ()
    top_delayed_customer: str | None = None
    top_freight_route: str | None = None
    limitations: tuple[DataLimitation, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalyticsQueryResult:
    """Structured response returned by the read-only analytics engine."""

    operation: AnalyticsOperationType
    filters_applied: AnalyticsFilters
    items: tuple[AnalyticsEvidenceItem, ...]
    general_limitations: tuple[DataLimitation, ...] = ()
    run_metadata: Mapping[str, Any] = field(default_factory=dict)
    captured_at_utc: str = ""
    comparison: tuple[Any, ...] = ()
    recommendation: Any | None = None
    findings: tuple[DiagnosticFinding, ...] = ()
    decomposition: DecompositionResult | None = None
    actions: tuple[CorrectiveActionItem, ...] = ()
    period_spec: PeriodSpecification | None = None
    freshness: FreshnessMetadata | None = None
    carrier_rankings: tuple[CarrierRankItem, ...] = ()
    route_analyses: tuple[RouteAnalysisItem, ...] = ()
    customer_delay_rankings: tuple[CustomerDelayItem, ...] = ()
    customer_freight_rankings: tuple[CustomerFreightItem, ...] = ()
    supply_chain_summary: SupplyChainSummary | None = None
