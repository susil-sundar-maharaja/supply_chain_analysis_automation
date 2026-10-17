"""Short-transaction persistence for advisory AI generation attempts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import Engine, case, select, update

from supply_chain_analytics.ai.models import (
    ClaimDisposition, ClaimResult, EvidenceSnapshot, GenerationContractError,
    GenerationRequestIdentity, GenerationStatus, PersistedGenerationRecord,
    SafeErrorCode, TokenUsage, ValidatedInsight, sha256_json,
    jsonb_text_bytes,
)
from supply_chain_analytics.database import tables
from supply_chain_analytics.kpi.models import AnalyticsFilters


LEASE_SECONDS = 120
MAX_FILTERED_VARIANTS = 5
_generations = tables.ai_insight_generations
_runs = tables.ingestion_runs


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
    })


class AIInsightRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def get(self, generation_id: UUID) -> PersistedGenerationRecord | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            )).mappings().one_or_none()
        return _record(row) if row else None

    def history(self, run_id: UUID) -> tuple[PersistedGenerationRecord, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_generations).where(
                _generations.c.ingestion_run_id == run_id
            ).order_by(_generations.c.created_at.desc(),
                       _generations.c.generation_id.desc())).mappings().all()
        return tuple(_record(row) for row in rows)

    def automatic_attempt(self, run_id: UUID) -> PersistedGenerationRecord | None:
        """Find any unfiltered attempt; success wins, then unresolved pending."""
        with self._engine.connect() as connection:
            row = connection.execute(select(_generations).where(
                _generations.c.ingestion_run_id == run_id,
                _generations.c.filter_hash == _unfiltered_hash(),
            ).order_by(case(
                (_generations.c.status == GenerationStatus.SUCCEEDED, 0),
                (_generations.c.status == GenerationStatus.PENDING, 1),
                else_=2,
            ), _generations.c.created_at.desc()).limit(1)).mappings().one_or_none()
        return _record(row) if row else None

    def claim(
        self, snapshot: EvidenceSnapshot, identity: GenerationRequestIdentity,
        *, now: datetime | None = None, automatic: bool = False,
    ) -> ClaimResult:
        current = _utc_now(now)
        if (snapshot.associated_run_id != identity.run_id or
            snapshot.filter_hash != identity.filter_hash or
            snapshot.evidence_hash != identity.evidence_hash):
            raise GenerationContractError("request identity does not match evidence")
        if len(snapshot.canonical_bytes) > 16_384:
            raise GenerationContractError("evidence exceeds persistence limit")
        with self._engine.begin() as connection:
            # Serializes all variant counting and claims for this run.
            run_status = connection.execute(select(_runs.c.status).where(
                _runs.c.ingestion_run_id == identity.run_id
            ).with_for_update()).scalar_one_or_none()
            if run_status not in {"ANALYTICS_READY", "AI_PENDING", "COMPLETED"}:
                raise GenerationContractError("run is not analytics-ready")

            if automatic:
                # The run row lock serializes this check with manual claims.
                # Never replay an old unfiltered attempt, even if its lease or
                # request key changed after an unknown external outcome.
                prior = connection.execute(select(_generations).where(
                    _generations.c.ingestion_run_id == identity.run_id,
                    _generations.c.filter_hash == _unfiltered_hash(),
                ).order_by(case(
                    (_generations.c.status == GenerationStatus.SUCCEEDED, 0),
                    (_generations.c.status == GenerationStatus.PENDING, 1),
                    else_=2,
                ), _generations.c.created_at.desc()).limit(1)).mappings().one_or_none()
                if prior is not None:
                    disposition = {
                        GenerationStatus.SUCCEEDED: ClaimDisposition.REUSED_SUCCESS,
                        GenerationStatus.PENDING: ClaimDisposition.REUSED_PENDING,
                        GenerationStatus.FAILED: ClaimDisposition.REUSED_FAILURE,
                    }[GenerationStatus(prior.status)]
                    return ClaimResult(disposition, _record(prior))

            rows = connection.execute(select(_generations).where(
                _generations.c.request_key == identity.request_key
            ).order_by(_generations.c.generation_no.desc())).mappings().all()
            for row in rows:
                if row.status == GenerationStatus.SUCCEEDED:
                    return ClaimResult(ClaimDisposition.REUSED_SUCCESS, _record(row))
            pending = next((row for row in rows if row.status == GenerationStatus.PENDING), None)
            if pending is not None:
                if pending.lease_expires_at > current:
                    return ClaimResult(ClaimDisposition.REUSED_PENDING, _record(pending))
                connection.execute(update(_generations).where(
                    _generations.c.generation_id == pending.generation_id,
                    _generations.c.status == GenerationStatus.PENDING,
                ).values(status=GenerationStatus.FAILED,
                         finished_at=max(current, pending.started_at),
                         safe_error_code=SafeErrorCode.LEASE_EXPIRED))

            if identity.filter_hash != _unfiltered_hash():
                variants = set(connection.execute(select(_generations.c.filter_hash).where(
                    _generations.c.ingestion_run_id == identity.run_id,
                    _generations.c.filter_hash != _unfiltered_hash(),
                ).distinct()).scalars())
                if identity.filter_hash not in variants and len(variants) >= MAX_FILTERED_VARIANTS:
                    return ClaimResult(ClaimDisposition.FILTER_LIMIT_REACHED)

            number = max((row.generation_no for row in rows), default=0) + 1
            generation_id = uuid4()
            connection.execute(_generations.insert().values(
                generation_id=generation_id, ingestion_run_id=identity.run_id,
                request_key=identity.request_key, filter_hash=identity.filter_hash,
                evidence_hash=identity.evidence_hash, generation_no=number,
                status=GenerationStatus.PENDING,
                evidence_snapshot=snapshot.as_dict(), model_id=identity.model_id,
                prompt_version=identity.prompt_version, schema_version=identity.schema_version,
                created_at=current, started_at=current,
                lease_expires_at=current + timedelta(seconds=LEASE_SECONDS),
            ))
            row = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            )).mappings().one()
            return ClaimResult(ClaimDisposition.CREATED, _record(row))

    def mark_succeeded(
        self, generation_id: UUID, output: ValidatedInsight,
        usage: TokenUsage | None = None, *, now: datetime | None = None,
    ) -> PersistedGenerationRecord:
        current = _utc_now(now)
        if not isinstance(output, ValidatedInsight):
            raise GenerationContractError("successful output must be validated")
        with self._engine.begin() as connection:
            row = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            ).with_for_update()).mappings().one_or_none()
            if row is None or row.status != GenerationStatus.PENDING or row.lease_expires_at <= current:
                raise GenerationContractError("generation is not active")
            output.validate_for(EvidenceSnapshot.from_dict(row.evidence_snapshot))
            serialized = output.as_dict()
            if jsonb_text_bytes(serialized) > 16_384:
                raise GenerationContractError("validated output exceeds database limit")
            connection.execute(update(_generations).where(
                _generations.c.generation_id == generation_id,
                _generations.c.status == GenerationStatus.PENDING,
            ).values(
                status=GenerationStatus.SUCCEEDED, validated_output=serialized,
                finished_at=max(current, row.started_at),
                prompt_tokens=usage.prompt_tokens if usage else None,
                completion_tokens=usage.completion_tokens if usage else None,
                total_tokens=usage.total_tokens if usage else None,
            ))
            saved = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            )).mappings().one()
            return _record(saved)

    def mark_failed(
        self, generation_id: UUID, code: SafeErrorCode, *, now: datetime | None = None,
    ) -> PersistedGenerationRecord:
        current = _utc_now(now)
        if not isinstance(code, SafeErrorCode):
            raise GenerationContractError("failure code must be a safe classification")
        with self._engine.begin() as connection:
            row = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            ).with_for_update()).mappings().one_or_none()
            if row is None or row.status != GenerationStatus.PENDING or row.lease_expires_at <= current:
                raise GenerationContractError("generation is not active")
            connection.execute(update(_generations).where(
                _generations.c.generation_id == generation_id,
                _generations.c.status == GenerationStatus.PENDING,
            ).values(status=GenerationStatus.FAILED,
                     safe_error_code=code, finished_at=max(current, row.started_at)))
            saved = connection.execute(select(_generations).where(
                _generations.c.generation_id == generation_id
            )).mappings().one()
            return _record(saved)
