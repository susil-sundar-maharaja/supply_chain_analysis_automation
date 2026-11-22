"""Deterministic Python templates and statement catalog for Answer generation.

Governed by PRD §16.2–§16.5:
- Python renders English from templates deterministically.
- All numbers, dates, units, and rankings come exclusively from code-generated evidence.
- The LLM emits only codes and evidence IDs, never arbitrary prose or numbers.
- Detokenization is performed strictly at the final render step.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
import logging
from typing import Any, Callable, Mapping, Sequence

from supply_chain_analytics.chatbot.contracts import DataLimitation
from supply_chain_analytics.chatbot.evidence import EvidenceStore, TurnEvidenceRecord
from supply_chain_analytics.chatbot.tokenization import TOKEN_PATTERN, TokenCatalog, detokenize_text
from supply_chain_analytics.config.settings import Settings, get_settings

logger = logging.getLogger(__name__)


class StatementCode(StrEnum):
    """Closed catalog of approved statement codes for Answer LLM selection."""

    KPI_VALUE = "KPI_VALUE"
    KPI_COMPARISON = "KPI_COMPARISON"
    KPI_BREAKDOWN_ITEM = "KPI_BREAKDOWN_ITEM"
    KPI_TREND_POINT = "KPI_TREND_POINT"
    DIAGNOSTIC_FACT = "DIAGNOSTIC_FACT"
    DIAGNOSTIC_HYPOTHESIS = "DIAGNOSTIC_HYPOTHESIS"
    DIAGNOSTIC_ACTION = "DIAGNOSTIC_ACTION"
    DECOMPOSITION_SEGMENT_EFFECT = "DECOMPOSITION_SEGMENT_EFFECT"
    CARRIER_SINGLE_RATE = "CARRIER_SINGLE_RATE"
    CARRIER_RANK_ITEM = "CARRIER_RANK_ITEM"
    CARRIER_STALE_WARNING = "CARRIER_STALE_WARNING"
    CARRIER_VEHICLE_NOTE = "CARRIER_VEHICLE_NOTE"
    CARRIER_ESTIMATED_TOTAL = "CARRIER_ESTIMATED_TOTAL"
    CARRIER_EXCLUDED_NOTICE = "CARRIER_EXCLUDED_NOTICE"
    NO_DATA = "NO_DATA"
    DATA_LIMITATION = "DATA_LIMITATION"
    TRUNCATED_EVIDENCE = "TRUNCATED_EVIDENCE"


@dataclass(frozen=True, slots=True)
class StatementDefinition:
    """Specification of an approved statement code and its deterministic rendering logic."""

    code: StatementCode
    description: str
    required_fields: tuple[str, ...]
    renderer: Callable[[TurnEvidenceRecord | None, Sequence[TurnEvidenceRecord]], str]


def _format_value(val: Any, unit: str) -> str:
    """Format numeric values consistently with unit."""
    if val is None:
        return "N/A"
    if isinstance(val, Decimal):
        val_str = f"{val:.2f}"
    else:
        val_str = str(val)
    if unit == "%":
        return f"{val_str}%"
    if unit:
        return f"{val_str} {unit}".strip()
    return val_str


def _render_kpi_value(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    metric = primary.metric_name
    val_str = _format_value(primary.value, primary.unit)
    if primary.period_start and primary.period_end:
        return f"{metric} was {val_str} from {primary.period_start} to {primary.period_end}."
    return f"{metric} was {val_str}."


def _render_kpi_comparison(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    metric = primary.metric_name
    details = primary.details
    abs_chg = details.get("absolute_change")
    pct_chg = details.get("percentage_change")
    comp_val = details.get("comparison_value")

    if abs_chg is not None and pct_chg is not None:
        pct_sign = f"{float(pct_chg):+.2f}%" if float(pct_chg) != 0 else "0.00%"
        return f"{metric} changed by {abs_chg} ({pct_sign}) compared to the baseline period."
    if comp_val is not None:
        return f"{metric} was {_format_value(primary.value, primary.unit)} compared to baseline {comp_val}."
    return f"{metric} was {_format_value(primary.value, primary.unit)}."


def _render_kpi_breakdown_item(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    metric = primary.metric_name
    dim = primary.dimension or "segment"
    val = primary.dimension_value or "all"
    val_str = _format_value(primary.value, primary.unit)
    return f"For {dim} {val}, {metric} was {val_str}."


def _render_kpi_trend_point(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    metric = primary.metric_name
    val_str = _format_value(primary.value, primary.unit)
    if primary.period_start and primary.period_end:
        return f"For interval {primary.period_start} to {primary.period_end}, {metric} was {val_str}."
    return f"{metric} trend point was {val_str}."


def _render_diagnostic_fact(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    summary = primary.details.get("summary") or primary.metric_name
    return f"Observed finding: {summary}"


def _render_diagnostic_hypothesis(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    factor = primary.details.get("possible_factor") or primary.details.get("summary") or primary.metric_name
    # PRD §16.5 item 5: Worded strictly as "possible", never as definite cause
    return f"Possible contributing factor: {factor}"


def _render_diagnostic_action(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    inv = details.get("suggested_investigation", primary.metric_name)
    role = details.get("accountable_role", "Operations")
    window = details.get("measurement_window_days", 14)
    return f"Recommended investigation: {inv} (Accountable: {role}, follow up within {window} days)."


def _render_decomposition_segment(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    seg = details.get("segment_value") or primary.dimension_value or "segment"
    effect = details.get("total_effect") or primary.value or "0.00"
    return f"Segment {seg} contributed {effect} to the rate change."


def _carrier_label(primary: TurnEvidenceRecord) -> str:
    """Opaque carrier token for display; never a raw carrier ID (detokenized once at the final render)."""
    token = primary.details.get("carrier_token")
    if isinstance(token, str) and TOKEN_PATTERN.fullmatch(token):
        return token
    filter_value = primary.filters.get("carrier")
    if isinstance(filter_value, str) and TOKEN_PATTERN.fullmatch(filter_value):
        return filter_value
    return "unspecified"


def _first_detail(details: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if details.get(key) is not None:
            return details[key]
    return None


def _render_carrier_single_rate(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    carr = _carrier_label(primary)
    rate = details.get("metric_value") or primary.value or "N/A"
    count = _first_detail(details, "eligible_shipments", "shipment_count")
    unit = primary.unit or "currency/kg"
    base = f"Carrier {carr} freight cost is {rate} {unit}"
    if count is not None:
        base += f" across {count} shipments"
    return base + "."


_RANK_UNITS = {"cost": "₹/kg", "speed": "hours", "otif": "%"}


def _render_carrier_rank(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    rank = details.get("rank", 1)
    priority = details.get("priority", "cost")
    carr = _carrier_label(primary)
    metric_val = details.get("metric_value") or primary.value or "N/A"
    try:  # CHAT-FIX-1: two decimals (the verifier accepts the .2f form of the evidence value).
        metric_val = f"{Decimal(str(metric_val)):.2f}"
    except (ArithmeticError, ValueError):
        pass
    unit = primary.unit or _RANK_UNITS.get(str(priority), "₹/kg")
    count = _first_detail(details, "shipment_count", "eligible_shipments")
    earliest, latest = details.get("earliest_date"), details.get("latest_date")
    date_range = details.get("date_range") or (f"{earliest} to {latest}" if earliest and latest else None)

    value_text = f"{metric_val}{unit}" if unit == "%" else f"{metric_val} {unit}"
    base = f"Rank {rank} carrier for {priority} is {carr} at {value_text}"
    if count is not None:
        base += f" based on latest {count} shipments"
    if date_range:
        base += f" ({date_range})"
    quote = details.get("quote")
    if isinstance(quote, Mapping) and quote.get("text"):
        base += f"; {quote['text']}"
    return base + "."


def _render_carrier_stale_warning(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    carr = _carrier_label(primary)
    latest_date = _first_detail(details, "latest_date", "latest_shipment_date") or "previous period"
    months = details.get("stale_months")
    window = f"{months} months" if months is not None else "the configured recency window"
    return f"Rate evidence for carrier {carr} is older than {window} (latest shipment: {latest_date})."


def _render_carrier_vehicle_note(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Direct comparison may not be like-for-like due to differing vehicle types."
    note = primary.details.get("note") or "Direct comparison may not be like-for-like due to differing vehicle types."
    return note


def _render_carrier_estimated_total(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    details = primary.details
    carr = _carrier_label(primary)
    qty = details.get("quantity_kg", "N/A")
    total = details.get("estimated_total") or primary.value or "N/A"
    unit = primary.unit or "currency"
    # PRD §16.3: optional and labelled a history-based estimate, not a quote
    return f"History-based estimated freight for {qty} kg with {carr} is {total} {unit} (estimate only, not a formal quote)."


def _render_carrier_excluded(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Carrier was omitted from comparison due to zero recorded shipments on this route."
    carr = _carrier_label(primary)
    return f"Carrier {carr} was omitted from comparison due to zero recorded shipments on this route."


def _render_no_data(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    return "Information not available in data."


def _render_data_limitation(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    if primary is None:
        return "Information not available in data."
    desc = primary.details.get("description", "A data limitation applies to this metric.")
    return f"Data limitation: {desc}"


def _render_truncated_evidence(primary: TurnEvidenceRecord | None, others: Sequence[TurnEvidenceRecord]) -> str:
    return "Notice: Some evidence details were omitted to fit context limits."


_CATALOG_TEMPLATE: dict[StatementCode, StatementDefinition] = {
    StatementCode.KPI_VALUE: StatementDefinition(
        code=StatementCode.KPI_VALUE,
        description="Factual report of a single KPI value, unit, and period.",
        required_fields=("value", "metric_name"),
        renderer=_render_kpi_value,
    ),
    StatementCode.KPI_COMPARISON: StatementDefinition(
        code=StatementCode.KPI_COMPARISON,
        description="Factual report of period-over-period KPI change.",
        required_fields=("metric_name",),
        renderer=_render_kpi_comparison,
    ),
    StatementCode.KPI_BREAKDOWN_ITEM: StatementDefinition(
        code=StatementCode.KPI_BREAKDOWN_ITEM,
        description="Factual report of a metric for a specific dimensional segment.",
        required_fields=("dimension", "dimension_value", "value"),
        renderer=_render_kpi_breakdown_item,
    ),
    StatementCode.KPI_TREND_POINT: StatementDefinition(
        code=StatementCode.KPI_TREND_POINT,
        description="Factual report of a trend time point.",
        required_fields=("metric_name", "value"),
        renderer=_render_kpi_trend_point,
    ),
    StatementCode.DIAGNOSTIC_FACT: StatementDefinition(
        code=StatementCode.DIAGNOSTIC_FACT,
        description="Verified diagnostic fact observed by a diagnosis recipe.",
        required_fields=(),
        renderer=_render_diagnostic_fact,
    ),
    StatementCode.DIAGNOSTIC_HYPOTHESIS: StatementDefinition(
        code=StatementCode.DIAGNOSTIC_HYPOTHESIS,
        description="Unverified potential contributing factor (worded strictly as possible hypothesis).",
        required_fields=(),
        renderer=_render_diagnostic_hypothesis,
    ),
    StatementCode.DIAGNOSTIC_ACTION: StatementDefinition(
        code=StatementCode.DIAGNOSTIC_ACTION,
        description="Recommended operational investigation authorized by action_catalog.",
        required_fields=(),
        renderer=_render_diagnostic_action,
    ),
    StatementCode.DECOMPOSITION_SEGMENT_EFFECT: StatementDefinition(
        code=StatementCode.DECOMPOSITION_SEGMENT_EFFECT,
        description="Segment contribution to rate change from exact mathematical decomposition.",
        required_fields=(),
        renderer=_render_decomposition_segment,
    ),
    StatementCode.CARRIER_SINGLE_RATE: StatementDefinition(
        code=StatementCode.CARRIER_SINGLE_RATE,
        description="Single carrier rate without ranking when only one carrier has evidence.",
        required_fields=(),
        renderer=_render_carrier_single_rate,
    ),
    StatementCode.CARRIER_RANK_ITEM: StatementDefinition(
        code=StatementCode.CARRIER_RANK_ITEM,
        description="Carrier ranking item for cost, speed, or OTIF based on the latest shipments in the PRD 16.3 recency basis (count stated in the text).",
        required_fields=(),
        renderer=_render_carrier_rank,
    ),
    StatementCode.CARRIER_STALE_WARNING: StatementDefinition(
        code=StatementCode.CARRIER_STALE_WARNING,
        description="Warning that carrier rate evidence is older than {stale_months} months.",
        required_fields=(),
        renderer=_render_carrier_stale_warning,
    ),
    StatementCode.CARRIER_VEHICLE_NOTE: StatementDefinition(
        code=StatementCode.CARRIER_VEHICLE_NOTE,
        description="Cautionary note when comparison involves differing vehicle types.",
        required_fields=(),
        renderer=_render_carrier_vehicle_note,
    ),
    StatementCode.CARRIER_ESTIMATED_TOTAL: StatementDefinition(
        code=StatementCode.CARRIER_ESTIMATED_TOTAL,
        description="History-based estimated freight cost for requested quantity (not a quote).",
        required_fields=(),
        renderer=_render_carrier_estimated_total,
    ),
    StatementCode.CARRIER_EXCLUDED_NOTICE: StatementDefinition(
        code=StatementCode.CARRIER_EXCLUDED_NOTICE,
        description="Notice that a carrier was omitted due to zero shipments on route.",
        required_fields=(),
        renderer=_render_carrier_excluded,
    ),
    StatementCode.NO_DATA: StatementDefinition(
        code=StatementCode.NO_DATA,
        description="Deterministic indication that requested information is not available in data.",
        required_fields=(),
        renderer=_render_no_data,
    ),
    StatementCode.DATA_LIMITATION: StatementDefinition(
        code=StatementCode.DATA_LIMITATION,
        description="Explicit disclosure of analytical boundary or missing input.",
        required_fields=(),
        renderer=_render_data_limitation,
    ),
    StatementCode.TRUNCATED_EVIDENCE: StatementDefinition(
        code=StatementCode.TRUNCATED_EVIDENCE,
        description="Disclosure that evidence was truncated to fit context limits.",
        required_fields=(),
        renderer=_render_truncated_evidence,
    ),
}


def build_statement_catalog(settings: Settings | None = None) -> dict[StatementCode, StatementDefinition]:
    """Approved statement catalog with descriptions that follow the configured carrier stale window."""
    months = (settings or get_settings()).chatbot_carrier_stale_months
    return {
        code: replace(spec, description=spec.description.replace("{stale_months}", str(months)))
        for code, spec in _CATALOG_TEMPLATE.items()
    }


STATEMENT_CATALOG: dict[StatementCode, StatementDefinition] = build_statement_catalog()


def render_statement(statement: Any, store: EvidenceStore) -> str:
    """Render a single AnswerStatement into English text from Python templates."""
    raw_code = getattr(statement, "statement_code", None)
    if raw_code is None:
        return "Information not available in data."

    try:
        stmt_code = StatementCode(raw_code)
    except (ValueError, TypeError):
        logger.warning("Unknown statement code '%s'; falling back to NO_DATA", raw_code)
        return "Information not available in data."

    spec = STATEMENT_CATALOG.get(stmt_code)
    if spec is None:
        return "Information not available in data."

    ev_ids = getattr(statement, "evidence_ids", ())
    if not ev_ids:
        # Certain statements like NO_DATA, CARRIER_VEHICLE_NOTE, TRUNCATED_EVIDENCE do not require IDs
        if stmt_code in (
            StatementCode.NO_DATA,
            StatementCode.CARRIER_VEHICLE_NOTE,
            StatementCode.TRUNCATED_EVIDENCE,
        ):
            return spec.renderer(None, ())
        return "Information not available in data."

    # Look up evidence records
    records: list[TurnEvidenceRecord] = []
    for ev_id in ev_ids:
        rec = store.get(ev_id)
        if rec is not None:
            records.append(rec)

    if not records and stmt_code != StatementCode.NO_DATA:
        return "Information not available in data."

    primary = records[0] if records else None
    others = tuple(records[1:]) if len(records) > 1 else ()
    return spec.renderer(primary, others)


def render_answer(
    statements: Sequence[Any],
    store: EvidenceStore,
    limitations: Sequence[DataLimitation] = (),
) -> str:
    """Render a sequence of statements into cohesive English text."""
    if not statements:
        return "Information not available in data."

    rendered_parts: list[str] = []
    for stmt in statements:
        line = render_statement(stmt, store).strip()
        if line and line not in rendered_parts:
            rendered_parts.append(line)

    # Append limitations if any and not already mentioned
    for lim in limitations:
        lim_text = f"Notice: {lim.description}"
        if lim.description.strip() in rendered_parts:
            continue  # the same sentence is already in the answer (e.g. a NO_DATA statement)
        if lim_text not in rendered_parts:
            rendered_parts.append(lim_text)

    return " ".join(rendered_parts)


def detokenize_rendered_text(text: str, catalog: TokenCatalog) -> str:
    """Detokenize opaque tokens in rendered text at the final render step."""
    return detokenize_text(text, catalog)
