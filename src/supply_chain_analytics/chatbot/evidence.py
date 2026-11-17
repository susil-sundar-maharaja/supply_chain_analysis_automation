"""Code-generated evidence IDs, EvidenceBuilder, EvidenceStore, and EvidenceValidator.

Governed by PRD §16.2 and §16.5:
- Code recipes perform diagnosis, decomposition, and ranking; LLM only selects/explains.
- Corrective actions come strictly from action_catalog; LLM invents no causes.
- Each evidence item has a code-generated ID (E1, E2, ...) with KPI, value, period, filters, source step.
- EvidenceValidator checks:
  1. Evidence IDs exist in EvidenceStore
  2. IDs belong strictly to this turn (no cross-turn leaks)
  3. Matches question entity and period
  4. Causal claims require is_supported=True (recipe verified; otherwise "possible")
  5. Corrective actions originate from action_catalog
- Missing or mismatched evidence yields supported parts + DataLimitation ("information not available in data").
- System faults never leak to LLM or user; feedback provides structured error codes for retries.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import json
import logging
import re
from typing import Any, Mapping, Sequence

from supply_chain_analytics.chatbot.action_catalog import match_actions
from supply_chain_analytics.chatbot.contracts import (
    AnalyticsEvidenceItem,
    AnalyticsQueryResult,
    CarrierRankItem,
    CorrectiveActionItem,
    CustomerDelayItem,
    CustomerFreightItem,
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    EvidenceKind,
    FindingLabel,
    RouteAnalysisItem,
    SegmentDecomposition,
    SupplyChainSummary,
)
from supply_chain_analytics.chatbot.executor import (
    PlanExecutionResult,
    ToolExecutionResult,
)
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog, mentions_catalog_entity
from supply_chain_analytics.chatbot.tool_capabilities import (
    CARRIER_SCOPABLE_TOOLS,
    CUSTOMER_ROW_TOOLS,
    CUSTOMER_SCOPABLE_TOOLS,
    ENTITY_ARGUMENTS,
    METADATA_TOOLS,
)
from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.quotes.lookup import format_quote

logger = logging.getLogger(__name__)


REDACTED = "<redacted>"
_TOKENIZED_DIMENSIONS = frozenset({"customer", "carrier"})
_RAW_DIMENSIONS = frozenset({"plant", "warehouse", "product", "product_category", "vehicle_type", "week", "month"})
_REDACTED_DIMENSIONS = frozenset({"supplier"})
# Filter keys printed raw (internal categorical master data, dates, enums) and keys never shown to the Answer LLM.
_PROMPT_CATEGORICAL_FILTER_KEYS = frozenset({
    "kpi_key", "start_date", "end_date", "plant_id", "warehouse_id", "product_category", "domain", "interval",
    "dimension", "entity_type", "origin", "destination", "priority", "quantity", "current_start", "current_end",
    "baseline_start", "baseline_end",
})
_PROMPT_OMITTED_FILTER_KEYS = frozenset({"query_text"})
_PROMPT_ENTITY_KEYS = {**ENTITY_ARGUMENTS, "carrier": "carrier"}


def _prompt_entity(kind: str, raw: Any, catalog: TokenCatalog | None) -> str:
    """Existing catalog token for a customer/carrier ID; ``<redacted>`` when none exists. Never registers."""
    text = str(raw)
    if catalog is None:
        return REDACTED
    if catalog.has_token(text):
        return text
    token = catalog.get_customer_token(text) if kind == "customer" else catalog.get_carrier_token(text)
    return token or REDACTED


def _prompt_dimension_value(dimension: str, value: Any, catalog: TokenCatalog | None) -> str:
    if dimension in _TOKENIZED_DIMENSIONS:
        return _prompt_entity(dimension, value, catalog)
    return str(value) if dimension in _RAW_DIMENSIONS else REDACTED


def _prompt_filter(key: str, value: Any, catalog: TokenCatalog | None) -> str | None:
    if key in _PROMPT_ENTITY_KEYS:
        kind = _PROMPT_ENTITY_KEYS[key]
        if isinstance(value, (list, tuple, set)):
            return f"{key}=" + ", ".join(_prompt_entity(kind, v, catalog) for v in value)
        return f"{key}={_prompt_entity(kind, value, catalog)}"
    if key in _PROMPT_CATEGORICAL_FILTER_KEYS:
        return f"{key}={value}"
    return None


@dataclass(frozen=True, slots=True)
class TurnEvidenceRecord:
    """Immutable, code-generated evidence record per PRD §16.2 & §16.5 item 5."""

    evidence_id: str
    turn_id: str
    source_step: int
    source_tool: str
    metric_name: str
    value: Decimal | int | str | None
    unit: str
    kpi_key: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    filters: Mapping[str, Any] = field(default_factory=dict)
    dimension: str | None = None
    dimension_value: str | None = None
    evidence_kind: str = "METRIC"
    is_supported: bool = True
    confidence: str = "HIGH"
    limitations: tuple[DataLimitation, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EvidenceStore:
    """Immutable collection of code-generated evidence for a single turn."""

    records: tuple[TurnEvidenceRecord, ...] = ()
    total_bytes: int = 0
    limitations: tuple[DataLimitation, ...] = ()

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(r.evidence_id for r in self.records)

    @property
    def has_evidence(self) -> bool:
        return len(self.records) > 0

    def __len__(self) -> int:
        return len(self.records)

    def __iter__(self):
        return iter(self.records)

    def get(self, evidence_id: str) -> TurnEvidenceRecord | None:
        for r in self.records:
            if r.evidence_id == evidence_id:
                return r
        return None

    def by_kpi(self, kpi_key: str) -> tuple[TurnEvidenceRecord, ...]:
        return tuple(r for r in self.records if r.kpi_key == kpi_key)

    def by_tool(self, tool_name: str) -> tuple[TurnEvidenceRecord, ...]:
        return tuple(r for r in self.records if r.source_tool == tool_name)

    def format_for_context(self, catalog: TokenCatalog | None = None) -> str:
        """Render compact context for the Answer LLM (PRD 16.5 item 6: the LLM sees tokens, never raw IDs).

        Customer and carrier IDs are projected to their existing catalog tokens, or ``<redacted>`` when none exists
        (always so without a catalog). Pure: records and catalog are never changed.
        """
        lines = []
        for r in self.records:
            parts = [f"[{r.evidence_id}] {r.metric_name}"]
            entity_fields: list[str] = []  # entity-bearing text only: metric names and units are never scanned
            if r.value is not None:
                value = _prompt_entity("carrier", r.value, catalog) if r.evidence_kind == "CARRIER_RANKING" else r.value
                parts.append(f"= {value} {r.unit}".strip())
                entity_fields.append(str(value))
            if r.dimension and r.dimension_value:
                dim_value = _prompt_dimension_value(r.dimension, r.dimension_value, catalog)
                parts.append(f"({r.dimension}: {dim_value})")
                entity_fields.append(dim_value)
            if r.period_start and r.period_end:
                parts.append(f"period: {r.period_start} to {r.period_end}")
            if r.filters:
                filt_strs = [s for k, v in r.filters.items() if v is not None and (s := _prompt_filter(k, v, catalog))]
                if filt_strs:
                    parts.append(f"filters: {', '.join(filt_strs)}")
                    entity_fields.extend(s.split("=", 1)[1] for s in filt_strs)
            if not r.is_supported:
                parts.append("(status: possible hypothesis)")
            line = " | ".join(parts)
            if catalog is not None and any(mentions_catalog_entity(f, catalog) for f in entity_fields):
                line = f"[{r.evidence_id}] <redacted record>"
            lines.append(line)
        return "\n".join(lines)


def _quote_details(quotes: Mapping[str, Any], carrier_id: str) -> dict[str, Any]:
    """Code-read quote for a ranked carrier (numbers and text come from the quote table, never the LLM)."""
    if carrier_id not in quotes:
        return {}
    quote = quotes[carrier_id]
    if quote is None:
        return {"quote": {"text": format_quote(None)}}
    return {"quote": {"source": quote.source, "rate": str(quote.rate), "extra": str(quote.extra),
                      "all_in": str(quote.all_in), "text": format_quote(quote)}}


class _CarrierTokens:
    """Per-turn lookup of opaque carrier tokens; registers carriers the question did not mention."""

    def __init__(self, catalog: TokenCatalog | None, known_carriers: Mapping[str, str]) -> None:
        self._catalog = catalog
        self._known = known_carriers

    def token_for(self, carrier_id: str) -> str | None:
        if self._catalog is None:
            return None
        token = self._catalog.get_carrier_token(carrier_id)
        if token is None and self._known.get(carrier_id):
            token = self._catalog.register_carrier(carrier_id, self._known[carrier_id])
        return token


class EvidenceBuilder:
    """Deterministic evidence extractor assigning sequential IDs (E1, E2, ...)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def build(
        self,
        execution_result: PlanExecutionResult,
        turn_context: TurnContext,
        query_filters: AnalyticsFilters | None = None,
        token_catalog: TokenCatalog | None = None,
        known_carriers: Mapping[str, str] | None = None,
    ) -> EvidenceStore:
        """Extract and assign sequential evidence IDs from executed plan results.

        With a token_catalog, carrier records carry an opaque carrier_token (registered from known_carriers when the
        carrier was not mentioned in the question) so rendered text never holds a raw carrier ID.
        """
        carrier_tokens = _CarrierTokens(token_catalog, known_carriers or {})
        records: list[TurnEvidenceRecord] = []
        counter = 1

        for step_idx, step_res in enumerate(execution_result.step_results):
            tool = step_res.tool
            args = step_res.args

            # 1. Standard AnalyticsEvidenceItems
            for item in step_res.items:
                ev_id = f"E{counter}"
                counter += 1

                # Infer kpi_key from args or metadata
                kpi_key = args.get("kpi_key")
                if not kpi_key:
                    for k, meta in META.items():
                        if meta[0] == item.metric_name:
                            kpi_key = k
                            break

                dim_str = item.dimension.value if item.dimension else None
                dim_val_str = str(item.dimension_value) if item.dimension_value is not None else None

                rec = TurnEvidenceRecord(
                    evidence_id=ev_id,
                    turn_id=turn_context.turn_id,
                    source_step=step_idx,
                    source_tool=tool,
                    metric_name=item.metric_name,
                    value=item.calculated_value,
                    unit=item.unit,
                    kpi_key=kpi_key,
                    period_start=item.period_start,
                    period_end=item.period_end,
                    filters=dict(args),
                    dimension=dim_str,
                    dimension_value=dim_val_str,
                    evidence_kind=item.evidence_kind.value if hasattr(item.evidence_kind, "value") else str(item.evidence_kind),
                    is_supported=True,
                    confidence=item.confidence.value if hasattr(item.confidence, "value") else str(item.confidence),
                    limitations=item.limitations,
                    details={
                        "date_basis": item.date_basis,
                        "eligible_rows": item.supporting_evidence.eligible_rows,
                        "excluded_rows": item.supporting_evidence.excluded_rows,
                        "numerator": str(item.supporting_evidence.numerator) if item.supporting_evidence.numerator is not None else None,
                        "denominator": str(item.supporting_evidence.denominator) if item.supporting_evidence.denominator is not None else None,
                        "comparison_value": str(item.supporting_evidence.comparison_value) if item.supporting_evidence.comparison_value is not None else None,
                        "absolute_change": str(item.supporting_evidence.absolute_change) if item.supporting_evidence.absolute_change is not None else None,
                    },
                )
                records.append(rec)

            # 2. Rich payload extraction (Diagnostic findings, decomposition, actions, carrier ranks)
            raw = step_res.raw_payload
            if isinstance(raw, AnalyticsQueryResult):
                records, counter = self._extract_query_result(
                    raw, records, counter, turn_context, step_idx, tool, args, carrier_tokens)

        # Enforce size calculation and evidence byte limit (PRD §16.5 item 4, hard cap 16 KB)
        max_bytes = self._settings.chatbot_max_evidence_bytes
        all_limitations = list(execution_result.limitations)
        
        def _serialize_len(recs: Sequence[TurnEvidenceRecord]) -> int:
            return len(
                json.dumps(
                    [
                        {
                            "id": r.evidence_id,
                            "metric": r.metric_name,
                            "val": str(r.value),
                            "unit": r.unit,
                            "start": str(r.period_start),
                            "end": str(r.period_end),
                            "tool": r.source_tool,
                        }
                        for r in recs
                    ]
                ).encode("utf-8")
            )

        total_bytes = _serialize_len(records)
        final_records = list(records)

        if total_bytes > max_bytes:
            # Truncate records until it fits within max_bytes
            while final_records and _serialize_len(final_records) > max_bytes:
                final_records.pop()
            
            all_limitations.append(
                DataLimitation(
                    code="TRUNCATED_EVIDENCE_SIZE",
                    description=f"Evidence payload ({total_bytes} bytes) exceeded {max_bytes} byte limit and was truncated to {len(final_records)} records.",
                    impact="Some historical evidence details were omitted to fit context limits.",
                )
            )
            total_bytes = _serialize_len(final_records)

        return EvidenceStore(
            records=tuple(final_records),
            total_bytes=total_bytes,
            limitations=tuple(all_limitations),
        )

    def _extract_query_result(
        self,
        raw: AnalyticsQueryResult,
        records: list[TurnEvidenceRecord],
        counter: int,
        turn_context: TurnContext,
        step_idx: int,
        tool: str,
        args: dict[str, Any],
        carrier_tokens: "_CarrierTokens | None" = None,
    ) -> tuple[list[TurnEvidenceRecord], int]:
        """Extract diagnostic findings, decompositions, actions, and operational items."""
        # A. Diagnostic findings
        for finding in raw.findings:
            ev_id = f"E{counter}"
            counter += 1
            is_supported = (finding.label == FindingLabel.FACT)
            rec = TurnEvidenceRecord(
                evidence_id=ev_id,
                turn_id=turn_context.turn_id,
                source_step=step_idx,
                source_tool=tool,
                metric_name=finding.metric_name,
                value=finding.summary,
                unit="",
                kpi_key=args.get("kpi_key"),
                filters=dict(args),
                evidence_kind=finding.label.value if hasattr(finding.label, "value") else str(finding.label),
                is_supported=is_supported,
                confidence=finding.confidence.value if hasattr(finding.confidence, "value") else str(finding.confidence),
                limitations=finding.limitations,
                details={
                    "date_basis": finding.date_basis,
                    "eligible_rows": finding.eligible_rows,
                    "excluded_rows": finding.excluded_rows,
                    "underlying_evidence_ids": list(finding.evidence_ids),
                    **finding.details,
                },
            )
            records.append(rec)

        # B. Segment Decomposition
        if raw.decomposition and raw.decomposition.segments:
            decomp = raw.decomposition
            for seg in decomp.segments:
                ev_id = f"E{counter}"
                counter += 1
                rec = TurnEvidenceRecord(
                    evidence_id=ev_id,
                    turn_id=turn_context.turn_id,
                    source_step=step_idx,
                    source_tool=tool,
                    metric_name=f"{decomp.kpi_key} segment impact",
                    value=seg.total_effect,
                    unit="effect",
                    kpi_key=decomp.kpi_key,
                    dimension=decomp.dimension.value,
                    dimension_value=seg.segment_value,
                    evidence_kind="DECOMPOSITION",
                    is_supported=True,
                    confidence="HIGH",
                    details={
                        "current_rate": str(seg.current_rate),
                        "baseline_rate": str(seg.baseline_rate),
                        "numerator_effect": str(seg.numerator_effect),
                        "denominator_effect": str(seg.denominator_effect),
                        "total_effect": str(seg.total_effect),
                        "status": seg.status,
                    },
                )
                records.append(rec)

        # C. Corrective actions from action_catalog
        for action in raw.actions:
            ev_id = f"E{counter}"
            counter += 1
            rec = TurnEvidenceRecord(
                evidence_id=ev_id,
                turn_id=turn_context.turn_id,
                source_step=step_idx,
                source_tool=tool,
                metric_name=f"Corrective Action: {action.action_id}",
                value=action.suggested_investigation,
                unit="",
                kpi_key=action.follow_up_kpi,
                filters=dict(args),
                evidence_kind="RECOMMENDATION",
                is_supported=True,
                confidence=action.confidence.value if hasattr(action.confidence, "value") else str(action.confidence),
                limitations=action.limitations,
                details={
                    "action_id": action.action_id,
                    "observed_issue": action.observed_issue,
                    "possible_contributing_factor": action.possible_contributing_factor,
                    "accountable_role": action.accountable_role,
                    "measurement_window_days": action.measurement_window_days,
                    "guardrail_kpis": list(action.guardrail_kpis),
                    "supporting_evidence_ids": list(action.evidence_ids),
                },
            )
            records.append(rec)

        # D. Carrier comparison measures
        if raw.comparison:
            for m in raw.comparison:
                ev_id = f"E{counter}"
                counter += 1
                rec = TurnEvidenceRecord(
                    evidence_id=ev_id,
                    turn_id=turn_context.turn_id,
                    source_step=step_idx,
                    source_tool=tool,
                    metric_name=m.key,
                    value=m.raw,
                    unit=m.unit,
                    kpi_key=m.key,
                    filters=dict(args),
                    evidence_kind="CARRIER_MEASURE",
                    is_supported=True,
                    confidence="HIGH",
                    details={
                        "carrier_id": m.carrier_id,
                        "carrier_token": (carrier_tokens.token_for(m.carrier_id) if carrier_tokens else None),
                        "stale_months": self._settings.chatbot_carrier_stale_months,
                        "origin": m.origin,
                        "destination": m.destination,
                        "eligible_shipments": m.eligible,
                        "earliest_date": m.earliest_date.isoformat() if m.earliest_date else None,
                        "latest_date": m.latest_date.isoformat() if m.latest_date else None,
                        "is_stale": m.is_stale,
                        "estimated_total": str(m.estimated_total) if m.estimated_total is not None else None,
                        "underlying_carrier_evidence_id": m.evidence_id,
                    },
                )
                records.append(rec)

        # E. Carrier recommendation rankings
        if raw.recommendation:
            rec_obj = raw.recommendation
            rankings = getattr(rec_obj, "rankings", {})
            quotes = getattr(rec_obj, "quotes", {})
            for priority_key, rank_entries in rankings.items():
                for rank_entry in rank_entries:
                    ev_id = f"E{counter}"
                    counter += 1
                    rec = TurnEvidenceRecord(
                        evidence_id=ev_id,
                        turn_id=turn_context.turn_id,
                        source_step=step_idx,
                        source_tool=tool,
                        metric_name=f"Carrier Ranking: {priority_key} #{rank_entry.rank}",
                        value=rank_entry.carrier_id,
                        unit="",
                        filters=dict(args),
                        evidence_kind="CARRIER_RANKING",
                        is_supported=True,
                        confidence="HIGH",
                        details={
                            "priority": priority_key,
                            "rank": rank_entry.rank,
                            "carrier_id": rank_entry.carrier_id,
                            "carrier_token": (carrier_tokens.token_for(rank_entry.carrier_id) if carrier_tokens else None),
                            "stale_months": self._settings.chatbot_carrier_stale_months,
                            "shipment_count": rank_entry.shipment_count,
                            "earliest_date": rank_entry.date_range[0].isoformat() if rank_entry.date_range[0] else None,
                            "latest_date": rank_entry.date_range[1].isoformat() if rank_entry.date_range[1] else None,
                            "metric_value": str(rank_entry.value),
                            "underlying_evidence_id": rank_entry.evidence_id,
                            "is_stale": rank_entry.is_stale,
                            **_quote_details(quotes, rank_entry.carrier_id),
                        },
                    )
                    records.append(rec)

        return records, counter


@dataclass(frozen=True, slots=True)
class CandidateClaim:
    """A claim or statement assertion to be validated against turn evidence."""

    claim_id: str
    evidence_ids: tuple[str, ...] = ()
    statement_code: str | None = None
    claim_type: str = "FACT"  # "FACT", "CAUSE", "ACTION", "METRIC"
    kpi_key: str | None = None
    entity_mentions: tuple[str, ...] = ()
    period_start: date | None = None
    period_end: date | None = None
    is_causal: bool = False


@dataclass(frozen=True, slots=True)
class EvidenceValidationInput:
    """Input contract for EvidenceValidator per PRD §16.2 & §16.5."""

    claims: Sequence[CandidateClaim]
    evidence_store: EvidenceStore
    turn_context: TurnContext
    expected_entities: Mapping[str, Any] = field(default_factory=dict)
    expected_period_start: date | None = None
    expected_period_end: date | None = None


@dataclass(frozen=True, slots=True)
class EvidenceValidationResult:
    """Output contract for EvidenceValidator per PRD §16.2 & §16.5."""

    is_valid: bool
    validated_claims: tuple[CandidateClaim, ...] = ()
    rejected_claims: tuple[tuple[CandidateClaim, str], ...] = ()
    limitations: tuple[DataLimitation, ...] = ()
    error_codes: tuple[str, ...] = ()
    feedback_for_model: str | None = None


# Trend tools emit one record per bucket; each bucket carries its own sub-period inside the requested range.
_TREND_TOOLS = frozenset({"kpi_trend", "all_kpi_trends"})

_EVIDENCE_ID_RE = re.compile(r"^E\d{1,4}$")


def _evidence_id_label(ev_id: Any) -> str | None:
    """Return the ID when it has the code-generated shape (E1, E2, ...); untrusted LLM text is never echoed."""
    return ev_id if isinstance(ev_id, str) and _EVIDENCE_ID_RE.fullmatch(ev_id) else None


def _filter_matches(filter_value: Any, expected: Any) -> bool:
    if isinstance(filter_value, (list, tuple, set)):
        return str(expected).strip() in {str(v).strip() for v in filter_value}
    return str(filter_value).strip() == str(expected).strip()


def _entity_scope(rec: TurnEvidenceRecord, entity_type: str, expected: Any) -> tuple[bool, Any]:
    """Decide whether a record is scoped to the expected entity.

    Returns (scoped, filter_to_compare). A customer/carrier filter counts only when the cited tool really
    applies it (the executor passes any argument through, so the plan's filter alone proves nothing). Rows of
    customer rankings and breakdowns by the entity dimension are always judged by ``dimension_value``.
    Master lookups and freshness are exempt.
    """
    if rec.source_tool in METADATA_TOOLS:
        return True, None
    if rec.dimension == entity_type or (entity_type == "customer" and rec.source_tool in CUSTOMER_ROW_TOOLS):
        matches = rec.dimension_value is not None and str(rec.dimension_value).strip() == str(expected).strip()
        return matches, None
    if entity_type == "customer":
        value = rec.filters.get("customer") if rec.source_tool in CUSTOMER_SCOPABLE_TOOLS else None
    elif entity_type == "carrier":
        value = (rec.filters.get("carrier") or rec.filters.get("carriers")) if rec.source_tool in CARRIER_SCOPABLE_TOOLS else None
    else:
        value = rec.filters.get(entity_type)
    if value is None or value == [] or value == ():
        return False, None
    return True, value


class EvidenceValidator:
    """Deterministic code evidence validator enforcing PRD §16.2 & §16.5 contracts."""

    def validate(self, input_data: EvidenceValidationInput) -> EvidenceValidationResult:
        """Validate candidate claims against turn evidence."""
        store = input_data.evidence_store
        turn_id = input_data.turn_context.turn_id
        expected_entities = input_data.expected_entities
        exp_start = input_data.expected_period_start
        exp_end = input_data.expected_period_end

        validated: list[CandidateClaim] = []
        rejected: list[tuple[CandidateClaim, str]] = []
        error_codes: list[str] = []
        feedback_messages: list[str] = []
        limitations: list[DataLimitation] = []

        for claim in input_data.claims:
            # 1. Check for evidence IDs presence
            if not claim.evidence_ids:
                rejected.append((claim, "MISSING_EVIDENCE_ID"))
                error_codes.append("MISSING_EVIDENCE_ID")
                feedback_messages.append(f"Claim '{claim.claim_id}' must cite at least one evidence ID.")
                limitations.append(
                    DataLimitation(
                        code="MISSING_EVIDENCE",
                        description=f"Claim '{claim.claim_id}' has no supporting evidence ID.",
                        impact="Information not available in data.",
                    )
                )
                continue

            claim_failed = False

            # 2. Check each cited evidence ID
            for ev_id in claim.evidence_ids:
                rec = store.get(ev_id)
                if rec is None:
                    rejected.append((claim, "UNKNOWN_EVIDENCE_ID"))
                    error_codes.append("UNKNOWN_EVIDENCE_ID")
                    safe_id = _evidence_id_label(ev_id)
                    valid_ids = ', '.join(store.evidence_ids) or 'none'
                    if safe_id is not None:
                        feedback_messages.append(
                            f"Evidence ID '{safe_id}' does not exist in turn evidence. Select valid IDs ({valid_ids})."
                        )
                    else:
                        feedback_messages.append(
                            f"The claim cited an invalid evidence ID. Select valid IDs ({valid_ids})."
                        )
                    limitations.append(
                        DataLimitation(
                            code="MISSING_EVIDENCE",
                            description=f"Evidence ID '{safe_id}' not found." if safe_id else "A cited evidence ID was not found.",
                            impact="Information not available in data.",
                        )
                    )
                    claim_failed = True
                    break

                # 3. Check turn ownership
                if rec.turn_id != turn_id:
                    rejected.append((claim, "CROSS_TURN_EVIDENCE_LEAK"))
                    error_codes.append("CROSS_TURN_EVIDENCE_LEAK")
                    feedback_messages.append(
                        f"Evidence ID '{ev_id}' belongs to a different turn. Cannot cite cross-turn evidence."
                    )
                    claim_failed = True
                    break

                # 4. Check entity matching
                if expected_entities:
                    for entity_type, entity_val in expected_entities.items():
                        if entity_val is not None:
                            # If the evidence has a filter for this entity type, it must match
                            scoped, rec_filter_val = _entity_scope(rec, entity_type, entity_val)
                            if not scoped or (
                                rec_filter_val is not None and not _filter_matches(rec_filter_val, entity_val)
                            ):
                                # Unscoped (portfolio-wide) or differently scoped evidence cannot answer a
                                # question about one specific entity. Feedback never echoes entity values.
                                rejected.append((claim, "ENTITY_MISMATCH"))
                                error_codes.append("ENTITY_MISMATCH")
                                feedback_messages.append(
                                    f"Evidence '{ev_id}' is not scoped to the requested {entity_type}."
                                )
                                claim_failed = True
                                break
                    if claim_failed:
                        break

                # Also check entity mentions on the claim itself
                if claim.entity_mentions and rec.filters:
                    for mention in claim.entity_mentions:
                        # Check if this mention conflicts with evidence filters
                        for f_key, f_val in rec.filters.items():
                            if f_key in ("customer", "carrier") and f_val is not None:
                                if mention != f_val and mention in expected_entities.values() and f_val != mention:
                                    rejected.append((claim, "ENTITY_MISMATCH"))
                                    error_codes.append("ENTITY_MISMATCH")
                                    feedback_messages.append(
                                        f"Claim entity mismatches evidence {f_key} filter."
                                    )
                                    claim_failed = True
                                    break
                    if claim_failed:
                        break

                # 5. Check period matching
                if exp_start and exp_end and rec.period_start and rec.period_end:
                    if (rec.period_start, rec.period_end) != (exp_start, exp_end):
                        # Allow comparison/baseline periods, and trend buckets lying inside the requested range
                        inside_trend = (
                            rec.source_tool in _TREND_TOOLS
                            and exp_start <= rec.period_start and rec.period_end <= exp_end
                        )
                        if rec.source_tool not in ("compare_periods", "diagnose_kpi") and not inside_trend:
                            rejected.append((claim, "PERIOD_MISMATCH"))
                            error_codes.append("PERIOD_MISMATCH")
                            feedback_messages.append(
                                f"Evidence '{ev_id}' period ({rec.period_start} to {rec.period_end}) does not match requested period ({exp_start} to {exp_end})."
                            )
                            claim_failed = True
                            break

                if claim.period_start and claim.period_end and rec.period_start and rec.period_end:
                    if (claim.period_start, claim.period_end) != (rec.period_start, rec.period_end):
                        rejected.append((claim, "PERIOD_MISMATCH"))
                        error_codes.append("PERIOD_MISMATCH")
                        feedback_messages.append(
                            f"Claim period ({claim.period_start} to {claim.period_end}) mismatches evidence period ({rec.period_start} to {rec.period_end})."
                        )
                        claim_failed = True
                        break

                # 6. Check KPI matching
                if claim.kpi_key and rec.kpi_key:
                    if claim.kpi_key != rec.kpi_key:
                        rejected.append((claim, "KPI_MISMATCH"))
                        error_codes.append("KPI_MISMATCH")
                        feedback_messages.append(
                            f"Claim KPI '{claim.kpi_key}' does not match evidence KPI '{rec.kpi_key}'."
                        )
                        claim_failed = True
                        break

                # 7. Check causal claim support
                if claim.is_causal or claim.claim_type == "CAUSE":
                    if not rec.is_supported or rec.evidence_kind == "HYPOTHESIS":
                        rejected.append((claim, "UNSUPPORTED_CAUSAL_CLAIM"))
                        error_codes.append("UNSUPPORTED_CAUSAL_CLAIM")
                        feedback_messages.append(
                            f"Claim '{claim.claim_id}' asserts a definitive cause citing hypothetical or unverified evidence '{ev_id}'. Causal statements must cite supported facts only; otherwise restrict wording to 'possible'."
                        )
                        claim_failed = True
                        break

            # 8. Check action catalog authorization: an ACTION claim needs at least one cited catalog
            # recommendation; other cited records (findings, metrics) are context and got every check above.
            if not claim_failed and claim.claim_type == "ACTION":
                cited = [store.get(ev_id) for ev_id in claim.evidence_ids]
                if not any(r is not None and r.evidence_kind == "RECOMMENDATION" and "action_id" in r.details
                           for r in cited):
                    rejected.append((claim, "UNAUTHORIZED_ACTION"))
                    error_codes.append("UNAUTHORIZED_ACTION")
                    feedback_messages.append(
                        f"Claim '{claim.claim_id}' suggests an action citing '{', '.join(claim.evidence_ids)}', "
                        "none of which is a verified recommendation from action_catalog."
                    )
                    claim_failed = True

            if not claim_failed:
                validated.append(claim)

        is_valid = len(rejected) == 0
        feedback_str = " | ".join(feedback_messages) if feedback_messages else None

        return EvidenceValidationResult(
            is_valid=is_valid,
            validated_claims=tuple(validated),
            rejected_claims=tuple(rejected),
            limitations=tuple(limitations),
            error_codes=tuple(dict.fromkeys(error_codes)),  # Unique preserving order
            feedback_for_model=feedback_str,
        )
