"""Shared AI lifecycle constants, decoding and validation; no database I/O."""
from __future__ import annotations

from datetime import datetime, timezone

from supply_chain_analytics.ai.models import (
    EvidenceSnapshot, GenerationContractError, GenerationRequestIdentity,
    GenerationStatus, PersistedGenerationRecord, SafeErrorCode, TokenUsage,
    ValidatedInsight, sha256_json,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters

LEASE_SECONDS = 120
MAX_FILTERED_VARIANTS = 5


def _utc_now(now: datetime | None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None or value.utcoffset() is None:
        raise GenerationContractError("transition time must be timezone-aware")
    return value


def _record(row) -> PersistedGenerationRecord:
    return PersistedGenerationRecord(
        generation_id=row.generation_id,
        identity=GenerationRequestIdentity(
            row.ingestion_run_id, row.filter_hash, row.evidence_hash,
            row.model_id, row.prompt_version, row.schema_version,
        ),
        generation_no=row.generation_no,
        status=GenerationStatus(row.status),
        evidence_snapshot=EvidenceSnapshot.from_dict(row.evidence_snapshot),
        validated_output=(ValidatedInsight.from_dict(row.validated_output)
                          if row.validated_output is not None else None),
        created_at=row.created_at, started_at=row.started_at,
        lease_expires_at=row.lease_expires_at, finished_at=row.finished_at,
        token_usage=(TokenUsage(row.prompt_tokens, row.completion_tokens, row.total_tokens)
                     if row.total_tokens is not None else None),
        safe_error_code=SafeErrorCode(row.safe_error_code) if row.safe_error_code else None,
    )


def _unfiltered_hash() -> str:
    value = AnalyticsFilters()
    return sha256_json({
        "start_date": value.start_date, "end_date": value.end_date,
        "plant_ids": [], "warehouse_ids": [], "customer_ids": [],
        "product_categories": [], "carrier_ids": [],
        "origin": value.origin, "destination": value.destination,
    })


def validate_claim(snapshot: EvidenceSnapshot, identity: GenerationRequestIdentity) -> None:
    """Require the exact request evidence within the existing persistence bound."""
    if (snapshot.associated_run_id != identity.run_id or
        snapshot.filter_hash != identity.filter_hash or
        snapshot.evidence_hash != identity.evidence_hash):
        raise GenerationContractError("request identity does not match evidence")
    if len(snapshot.canonical_bytes) > 16_384:
        raise GenerationContractError("evidence exceeds persistence limit")
