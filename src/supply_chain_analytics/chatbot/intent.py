"""Untrusted interpretation and session-only conversation contracts."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from supply_chain_analytics.chatbot.contracts import AnalyticsQueryRequest, AnalyticsQueryResult
from supply_chain_analytics.chatbot.periods import PeriodSpecification


class IntentKind(StrEnum):
    KPI_VALUE = "kpi_value"
    TREND = "trend"
    BREAKDOWN = "breakdown"
    COMPARE_CARRIERS = "compare_carriers"
    RECOMMEND_CARRIER = "recommend_carrier"
    DIAGNOSE = "diagnose_kpi"
    CLARIFY = "clarify"
    UNSUPPORTED = "unsupported"
    CARRIER_RANKING = "carrier_ranking"
    ROUTE_ANALYSIS = "route_analysis"
    CUSTOMER_DELAY_RANKING = "customer_delay_ranking"
    CUSTOMER_FREIGHT_RANKING = "customer_freight_ranking"
    SUPPLY_CHAIN_SUMMARY = "supply_chain_summary"
    COMPARE_PERIODS = "compare_periods"


@dataclass(frozen=True, slots=True)
class InterpretedIntent:
    kind: IntentKind
    kpi_key: str | None = None
    customer: str | None = None
    carriers: tuple[str, ...] = ()
    start_date: str | None = None
    end_date: str | None = None
    relative_period: str | None = None
    dimension: str | None = None
    priority: str = "balanced"


@dataclass(frozen=True, slots=True)
class ValidatedAnalyticsPlan:
    request: AnalyticsQueryRequest
    intent: IntentKind
    inherited: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationResponse:
    message: str
    plan: ValidatedAnalyticsPlan | None = None
    evidence: AnalyticsQueryResult | None = None
    clarification: bool = False


@dataclass(slots=True)
class SessionContext:
    customer_id: str | None = None
    carrier_ids: tuple[str, ...] = ()
    start_date: str | None = None
    end_date: str | None = None
    relative_period: str | None = None
    period_spec: PeriodSpecification | None = None
    turns: list[ConversationResponse] = field(default_factory=list)
    question_texts: list[str | None] = field(default_factory=list)
    tokens_reserved: int = 0
    submitted_ids: set[str] = field(default_factory=set)
    responses_by_id: dict[str, ConversationResponse] = field(default_factory=dict)
    physical_attempts: int = 0
    # CHAT-FIX-1: (original question, matched phrase, candidate customer IDs) awaiting a code reply.
    pending_customer_choice: tuple[str, str, tuple[str, ...]] | None = None
    # CHAT-FIX-2: (original question, the customer's dispatch plants) awaiting a plant-name reply.
    pending_origin_choice: tuple[str, tuple[str, ...]] | None = None
    kpi_key: str | None = None
    last_intent: InterpretedIntent | None = None

    def reset(self) -> None:
        self.customer_id = None
        self.carrier_ids = ()
        self.start_date = self.end_date = None
        self.relative_period = None
        self.period_spec = None
        self.kpi_key = None
        self.last_intent = None

    def clear(self) -> None:
        self.reset()
        self.turns.clear()
        self.question_texts.clear()
        self.submitted_ids.clear()
        self.responses_by_id.clear()
