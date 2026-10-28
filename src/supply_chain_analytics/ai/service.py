"""M8-B on-demand generation over M8-A evidence and lifecycle contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import logging
from typing import Protocol
from uuid import UUID

from sqlalchemy import Engine, select

from supply_chain_analytics.ai.evidence import build_evidence
from supply_chain_analytics.ai.models import (
    ClaimDisposition, EvidenceContractError, EvidenceSnapshot,
    GenerationContractError, GenerationRequestIdentity, PersistedGenerationRecord,
    SafeErrorCode, TokenUsage, ValidatedInsight, canonical_json,
)
from supply_chain_analytics.ai.prompts import (
    OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, DiagnosticStage, EvidenceValidationError,
    FindingValidationReason, OutputValidationError, validate_evidence, validate_response,
)
from supply_chain_analytics.ai.provider import (
    MODEL_ID, GroqProvider, MissingGroqKey, ProviderFailure, ProviderResult,
)
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.kpi.models import AnalyticsFilters


LOGGER = logging.getLogger(__name__)


class GenerationOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    PENDING = "PENDING"
    FAILED = "FAILED"
    STALE = "STALE"
    NO_EVIDENCE = "NO_EVIDENCE"
    INVALID_EVIDENCE = "INVALID_EVIDENCE"
    MISSING_KEY = "MISSING_KEY"
    FILTER_LIMIT_REACHED = "FILTER_LIMIT_REACHED"


@dataclass(frozen=True, slots=True)
class GenerationResult:
    outcome: GenerationOutcome
    record: PersistedGenerationRecord | None = None
    safe_error_code: SafeErrorCode | None = None
    diagnostic_stage: DiagnosticStage | None = None
    finding_reason: FindingValidationReason | None = None


class InsightProvider(Protocol):
    def generate(self, snapshot: EvidenceSnapshot) -> ProviderResult: ...


class AIInsightService:
    def __init__(
        self, engine: Engine, *, settings: Settings | None = None,
        provider: InsightProvider | None = None,
        repository: AIInsightRepository | None = None,
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._provider = provider
        self._repository = repository or AIInsightRepository(engine)

    def generate(
        self, run_id: UUID, filters: AnalyticsFilters = AnalyticsFilters(), *,
        automatic: bool = False,
    ) -> GenerationResult:
        # Read-only eligibility check precedes provider configuration. The
        # evidence builder independently requires the latest ready run.
        status = self._run_status(run_id)
        if status not in {"ANALYTICS_READY", "AI_PENDING", "COMPLETED"}:
            return GenerationResult(GenerationOutcome.NO_EVIDENCE)

        provider = self._provider
        if provider is None:
            try:
                provider = GroqProvider((self._settings or get_settings()).groq_api_key)
            except MissingGroqKey:
                return GenerationResult(GenerationOutcome.MISSING_KEY)

        try:
            snapshot = self._build_evidence(run_id, filters)
        except EvidenceContractError:
            return GenerationResult(GenerationOutcome.NO_EVIDENCE)
        try:
            validate_evidence(snapshot, run_id)
        except EvidenceValidationError:
            return GenerationResult(GenerationOutcome.INVALID_EVIDENCE)

        identity = GenerationRequestIdentity.for_snapshot(
            snapshot, model_id=MODEL_ID, prompt_version=PROMPT_VERSION,
            schema_version=OUTPUT_SCHEMA_VERSION,
        )
        claim = (self._repository.claim(snapshot, identity, automatic=True) if automatic
                 else self._repository.claim(snapshot, identity))
        if claim.disposition == ClaimDisposition.REUSED_SUCCESS:
            return GenerationResult(GenerationOutcome.SUCCEEDED, claim.record)
        if claim.disposition == ClaimDisposition.REUSED_PENDING:
            return GenerationResult(GenerationOutcome.PENDING, claim.record)
        if claim.disposition == ClaimDisposition.REUSED_FAILURE:
            return GenerationResult(GenerationOutcome.FAILED, claim.record,
                                    claim.record.safe_error_code)
        if claim.disposition == ClaimDisposition.FILTER_LIMIT_REACHED:
            return GenerationResult(GenerationOutcome.FILTER_LIMIT_REACHED)

        assert claim.disposition == ClaimDisposition.CREATED and claim.record is not None
        generation_id = claim.record.generation_id
        try:
            provided = provider.generate(snapshot)
        except ProviderFailure as failure:
            return self._save_failure(
                generation_id, failure.code, failure.diagnostic_stage, failure.finding_reason,
            )
        except Exception:
            # External adapter defects must not mutate the authoritative run.
            # The raw exception is never returned, logged, or persisted.
            return self._save_failure(generation_id, SafeErrorCode.PROVIDER_ERROR)
        try:
            if (not isinstance(provided, ProviderResult)
                or not isinstance(provided.output, ValidatedInsight)
                or (provided.usage is not None and not isinstance(provided.usage, TokenUsage))):
                raise OutputValidationError(DiagnosticStage.SERVICE_REVALIDATION_FAILURE)
            validated = validate_response(canonical_json(provided.output.as_dict()), snapshot)
        except OutputValidationError as exc:
            return self._save_failure(
                generation_id, SafeErrorCode.INVALID_OUTPUT,
                DiagnosticStage.SERVICE_REVALIDATION_FAILURE, exc.reason,
            )
        except (TypeError, ValueError, AttributeError):
            return self._save_failure(
                generation_id, SafeErrorCode.INVALID_OUTPUT,
                DiagnosticStage.SERVICE_REVALIDATION_FAILURE,
            )
        try:
            saved = self._repository.mark_succeeded(
                generation_id, validated, provided.usage,
            )
        except GenerationContractError:
            # A slow or late provider result cannot overwrite a newer attempt.
            return GenerationResult(GenerationOutcome.STALE)
        return GenerationResult(GenerationOutcome.SUCCEEDED, saved)

    def _run_status(self, run_id: UUID) -> str | None:
        with self._engine.connect() as connection:
            return connection.execute(select(tables.ingestion_runs.c.status).where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            )).scalar_one_or_none()

    def _build_evidence(self, run_id: UUID, filters: AnalyticsFilters) -> EvidenceSnapshot:
        return build_evidence(self._engine, run_id, filters)

    def _save_failure(
        self, generation_id: UUID, code: SafeErrorCode,
        diagnostic_stage: DiagnosticStage | None = None,
        finding_reason: FindingValidationReason | None = None,
    ) -> GenerationResult:
        stage = None
        reason = None
        if code == SafeErrorCode.INVALID_OUTPUT:
            stage = (diagnostic_stage if isinstance(diagnostic_stage, DiagnosticStage)
                     else DiagnosticStage.UNCLASSIFIED_VALIDATION_FAILURE)
            if stage in (
                DiagnosticStage.FINDING_VALIDATION_FAILURE,
                DiagnosticStage.SERVICE_REVALIDATION_FAILURE,
            ) and isinstance(finding_reason, FindingValidationReason):
                reason = finding_reason
            LOGGER.warning(
                "AI output rejected stage=%s finding_reason=%s generation_id=%s",
                stage.value, reason.value if reason else "NONE", generation_id,
            )
        try:
            saved = self._repository.mark_failed(generation_id, code)
        except GenerationContractError:
            return GenerationResult(
                GenerationOutcome.STALE, safe_error_code=code, diagnostic_stage=stage,
                finding_reason=reason,
            )
        return GenerationResult(GenerationOutcome.FAILED, saved, code, stage, reason)
