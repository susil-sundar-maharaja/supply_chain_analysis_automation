"""Small, read-only UI adapter for persisted M8 insights and explicit generation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from typing import Any, Iterable
from uuid import UUID

from supply_chain_analytics.ai.models import (
    GenerationStatus, PersistedGenerationRecord, SafeErrorCode, sha256_json,
)
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.ai.service import AIInsightService, GenerationOutcome, GenerationResult
from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.kpi.models import AnalyticsFilters


FILTER_FIELDS = ("plant_ids", "warehouse_ids", "customer_ids", "product_categories", "carrier_ids")
FILTER_LABELS = {
    "plant_ids": "Plants", "warehouse_ids": "Warehouses", "customer_ids": "Customers",
    "product_categories": "Product categories", "carrier_ids": "Carriers",
}
SCOPE_LABELS = {
    "manufacturing": "Manufacturing", "inventory": "Inventory",
    "delivery_freight": "Delivery & Freight",
}

OUTCOME_MESSAGES = {
    GenerationOutcome.SUCCEEDED: "Insight ready. This is a saved analytical snapshot.",
    GenerationOutcome.PENDING: "An insight request is pending. Check again after it finishes.",
    GenerationOutcome.FAILED: "Insight generation failed. The analytical data is unchanged.",
    GenerationOutcome.STALE: "The request finished after its lease expired. Click Generate Insights to retry.",
    GenerationOutcome.NO_EVIDENCE: "No usable analytical evidence is available for these filters.",
    GenerationOutcome.INVALID_EVIDENCE: "The analytical evidence could not be validated.",
    GenerationOutcome.MISSING_KEY: "AI generation is unavailable because the Groq API key is not configured. Saved insights remain available.",
    GenerationOutcome.FILTER_LIMIT_REACHED: "This run has reached the five filtered-variant limit.",
}
ERROR_MESSAGES = {
    SafeErrorCode.LEASE_EXPIRED: "The pending request lease expired. Click Generate Insights to retry.",
    SafeErrorCode.AUTHENTICATION: "AI provider authentication failed. Check the private configuration.",
    SafeErrorCode.RATE_LIMIT: "The AI provider rate limit was reached. Try again later.",
    SafeErrorCode.TIMEOUT: "The AI provider timed out. Try again later.",
    SafeErrorCode.PROVIDER_UNAVAILABLE: "The AI provider is unavailable. Try again later.",
    SafeErrorCode.INVALID_OUTPUT: "The AI provider returned output that failed validation.",
    SafeErrorCode.PROVIDER_ERROR: "The AI provider request failed. Try again later.",
}


@dataclass(frozen=True, slots=True)
class EvidenceReference:
    evidence_id: str
    kind: str
    lines: tuple[str, ...]


def eligible_run_id() -> UUID | None:
    """Use M7's latest analytically ready run, never the latest failed run."""
    successful = queries.get_run_freshness().get("last_successful")
    if not successful or not successful.get("ingestion_run_id"):
        return None
    return UUID(str(successful["ingestion_run_id"]))


def _repository():
    from supply_chain_analytics.dashboard.sqlite_backend import configured_store, sqlite_selected
    if sqlite_selected():
        from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
        return SQLiteAIInsightRepository(configured_store())
    return AIInsightRepository(queries.get_engine())


def read_history(run_id: UUID) -> tuple[PersistedGenerationRecord, ...]:
    return _repository().history(run_id)


def read_generation(generation_id: UUID) -> PersistedGenerationRecord | None:
    return _repository().get(generation_id)


def generate(run_id: UUID, filters: AnalyticsFilters) -> GenerationResult:
    """Called only by the page's explicit Generate Insights button."""
    from supply_chain_analytics.dashboard.sqlite_backend import configured_store, sqlite_selected
    if sqlite_selected():
        from supply_chain_analytics.sqlite_ops.ai_service import SQLiteAIInsightService
        return SQLiteAIInsightService(configured_store()).generate(run_id, filters)
    return AIInsightService(queries.get_engine()).generate(run_id, filters)


def selected_filter_hash(filters: AnalyticsFilters) -> str:
    """Match M8's canonical filter identity without rebuilding KPI evidence."""
    values = asdict(filters)
    return sha256_json({key: sorted(value) if isinstance(value, tuple) else value
                        for key, value in values.items()})


def matches_selection(record: PersistedGenerationRecord, run_id: UUID, filters: AnalyticsFilters) -> bool:
    return record.identity.run_id == run_id and record.identity.filter_hash == selected_filter_hash(filters)


def displayable_success(
    records: Iterable[PersistedGenerationRecord], run_id: UUID, filters: AnalyticsFilters,
) -> tuple[PersistedGenerationRecord | None, bool]:
    successes = [record for record in records
                 if record.status == GenerationStatus.SUCCEEDED and record.validated_output is not None]
    matching = next((record for record in successes if matches_selection(record, run_id, filters)), None)
    if matching is not None:
        return matching, True
    return (successes[0], False) if successes else (None, False)


def status_message(result: GenerationResult) -> str:
    if result.safe_error_code is not None:
        return ERROR_MESSAGES.get(result.safe_error_code, OUTCOME_MESSAGES[GenerationOutcome.FAILED])
    return OUTCOME_MESSAGES.get(result.outcome, "Insight generation is unavailable.")


def record_status_message(record: PersistedGenerationRecord, *, now: datetime | None = None) -> str:
    if record.status == GenerationStatus.SUCCEEDED:
        return "Successful"
    if record.status == GenerationStatus.PENDING:
        current = now or datetime.now(timezone.utc)
        if current >= record.lease_expires_at:
            return ERROR_MESSAGES[SafeErrorCode.LEASE_EXPIRED]
        return "Pending"
    if record.safe_error_code is not None:
        return ERROR_MESSAGES.get(record.safe_error_code, "Failed")
    return "Failed"


def filter_summary(saved_filters: dict[str, Any]) -> str:
    dates = f"Date: {saved_filters.get('start_date') or 'All'} to {saved_filters.get('end_date') or 'All'}"
    counts = ", ".join(f"{FILTER_LABELS[field]}: {len(saved_filters.get(field) or ())} selected"
                       for field in FILTER_FIELDS)
    return f"{dates} · {counts}"


def scope_summary(record: PersistedGenerationRecord) -> tuple[str, ...]:
    scopes = json.loads(record.evidence_snapshot.filter_scopes_json)
    return tuple(f"{SCOPE_LABELS[domain]}: {filter_summary(scopes[domain])}"
                 for domain in SCOPE_LABELS if domain in scopes)


def _text(value: Any) -> str:
    return "No data" if value is None else str(value)


def resolve_evidence(record: PersistedGenerationRecord, evidence_ids: Iterable[str]) -> tuple[EvidenceReference, ...]:
    """Resolve citations exclusively from the saved snapshot with fixed fact allowlists."""
    by_id = {item.evidence_id: item for item in record.evidence_snapshot.items}
    resolved = []
    for evidence_id in dict.fromkeys(evidence_ids):
        item = by_id.get(evidence_id)
        if item is None:
            continue
        facts = json.loads(item.facts_json)
        if item.kind in {"kpi", "breakdown"}:
            lines = (
                f"{_text(facts.get('label'))}: {_text(facts.get('value'))} {_text(facts.get('unit'))}",
                f"Date basis: {_text(facts.get('date_basis'))}; eligible rows: {_text(facts.get('eligible_rows'))}; "
                f"excluded rows: {_text(facts.get('excluded_rows'))}; date-unscoped rows: {_text(facts.get('date_unscoped_rows'))}",
                f"Applicable filter scope: {SCOPE_LABELS.get(facts.get('filter_scope'), 'Unknown')}",
            )
        elif item.kind == "trend":
            lines = (
                f"KPI: {_text(facts.get('key'))}; interval: {_text(facts.get('interval'))}; "
                f"period: {_text(facts.get('period_start'))}; value: {_text(facts.get('value'))}",
                f"Eligible rows: {_text(facts.get('eligible_rows'))}; excluded rows: {_text(facts.get('excluded_rows'))}",
            )
        elif item.kind == "data_quality_count":
            lines = (f"Rule: {_text(facts.get('rule_code'))}; severity: {_text(facts.get('severity'))}; "
                     f"count: {_text(facts.get('count'))}",)
        else:
            continue
        resolved.append(EvidenceReference(evidence_id, item.kind, lines))
    return tuple(resolved)
