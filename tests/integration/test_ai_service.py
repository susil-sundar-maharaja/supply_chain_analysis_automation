"""M8-B lifecycle against test-owned PostgreSQL rows and a fake provider."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text

from supply_chain_analytics.ai.models import (
    GenerationRequestIdentity, GenerationStatus, InsightFinding, SafeErrorCode,
    TokenUsage, ValidatedInsight,
)
from supply_chain_analytics.ai.prompts import (
    OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, DiagnosticStage, FindingValidationReason,
    validate_response, validate_structured_response,
)
from supply_chain_analytics.ai.provider import (
    MODEL_ID, GroqProvider, ProviderFailure, ProviderResult,
)
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.ai.service import AIInsightService, GenerationOutcome
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.ai_generation_support import finding, insight, make_snapshot, sdk_response
from tests.integration._database import require_integration_database


def coded_insight(**changes):
    value = {
        "executive_summary": {
            "observation_code": "EXEC_KPI_AVAILABLE",
            "uncertainty_code": "NONE",
            "evidence_ids": ["kpi:otif_pct"],
        },
        "positive_signals": [], "risks": [], "possible_drivers": [],
        "recommended_checks": [], "data_quality_caveats": [],
    }
    value.update(changes)
    return value


@pytest.fixture
def own_run(monkeypatch):
    engine = create_database_engine(connect_args={"connect_timeout": 5}, pool_timeout=5)
    require_integration_database(engine)
    run_id = uuid4()
    with engine.connect() as connection:
        assert connection.execute(text("select current_database()")).scalar_one() == "supply_chain_analytics"
        assert connection.execute(text("select inet_server_port()")).scalar_one() != 5432
        assert connection.execute(text("select version_num from alembic_version")).scalar_one() == "d4f82c9a17b3"
    with engine.begin() as connection:
        connection.execute(tables.ingestion_runs.insert().values(
            ingestion_run_id=run_id, source_type="M8_TEST",
            original_filename="m8b-test-only.csv", status="ANALYTICS_READY",
        ))
    monkeypatch.setattr(
        "supply_chain_analytics.ai.service.build_evidence",
        lambda unused_engine, requested_run, filters: make_snapshot(requested_run, filters),
    )
    try:
        yield engine, run_id
    finally:
        with engine.begin() as connection:
            connection.execute(tables.ai_insight_generations.delete().where(
                tables.ai_insight_generations.c.ingestion_run_id == run_id
            ))
            connection.execute(tables.ingestion_runs.delete().where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            ))
        engine.dispose()


class FakeProvider:
    def __init__(self, failure=None):
        self.calls = 0
        self.failure = failure

    def generate(self, snapshot):
        self.calls += 1
        if self.failure:
            raise ProviderFailure(self.failure)
        return ProviderResult(
            validate_structured_response(json.dumps(coded_insight()), snapshot),
            TokenUsage(11, 7, 18),
        )


def _identity(snapshot):
    return GenerationRequestIdentity.for_snapshot(
        snapshot, model_id=MODEL_ID, prompt_version=PROMPT_VERSION,
        schema_version=OUTPUT_SCHEMA_VERSION,
    )


def test_success_persists_reuses_and_preserves_business_state(own_run):
    engine, run_id = own_run
    provider = FakeProvider()
    service = AIInsightService(engine, provider=provider)
    with engine.connect() as connection:
        orders_before = connection.execute(select(func.count()).select_from(tables.orders)).scalar_one()
    first = service.generate(run_id)
    second = service.generate(run_id)
    assert first.outcome == second.outcome == GenerationOutcome.SUCCEEDED
    assert first.record.generation_id == second.record.generation_id
    assert first.record.status == GenerationStatus.SUCCEEDED
    assert first.record.token_usage == TokenUsage(11, 7, 18)
    assert provider.calls == 1
    assert len(AIInsightRepository(engine).history(run_id)) == 1
    with engine.connect() as connection:
        assert connection.execute(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )).scalar_one() == "ANALYTICS_READY"
        assert connection.execute(select(func.count()).select_from(tables.orders)).scalar_one() == orders_before


def test_failure_persists_safe_code_and_retry_succeeds(own_run):
    engine, run_id = own_run
    provider = FakeProvider(SafeErrorCode.TIMEOUT)
    service = AIInsightService(engine, provider=provider)
    failed = service.generate(run_id)
    assert failed.outcome == GenerationOutcome.FAILED
    assert failed.record.status == GenerationStatus.FAILED
    assert failed.record.safe_error_code == SafeErrorCode.TIMEOUT
    provider.failure = None
    success = service.generate(run_id)
    assert success.outcome == GenerationOutcome.SUCCEEDED
    assert success.record.generation_no == 2
    assert provider.calls == 2


def test_previous_schema_history_remains_readable_after_new_success(own_run):
    engine, run_id = own_run
    snapshot = make_snapshot(run_id)
    repository = AIInsightRepository(engine)
    old_identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id=MODEL_ID, prompt_version="m8b-prompt-v4",
        schema_version="m8b-output-v2",
    )
    old_claim = repository.claim(snapshot, old_identity)
    old_output = validate_response(json.dumps(insight()), snapshot)
    old_record = repository.mark_succeeded(old_claim.record.generation_id, old_output)
    current = AIInsightService(engine, provider=FakeProvider()).generate(run_id)
    assert current.outcome == GenerationOutcome.SUCCEEDED
    assert current.record.generation_id != old_record.generation_id
    assert current.record.identity.schema_version == "m8b-output-v3"
    assert repository.get(old_record.generation_id).validated_output == old_output
    assert len(repository.history(run_id)) == 2


def test_mocked_groq_codes_render_and_persist_without_business_mutation(own_run):
    engine, run_id = own_run
    calls = []
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)

    def create(**kwargs):
        calls.append(kwargs)
        return sdk_response(json.dumps(coded_insight()), usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=create),
    ))
    provider = GroqProvider(SecretStr("synthetic-test-key"), client=client)
    with engine.connect() as connection:
        orders_before = connection.execute(select(func.count()).select_from(tables.orders)).scalar_one()
    result = AIInsightService(engine, provider=provider).generate(run_id)
    assert result.outcome == GenerationOutcome.SUCCEEDED
    assert result.record.identity.prompt_version == "m8b-prompt-v5"
    assert result.record.identity.schema_version == "m8b-output-v3"
    assert result.record.validated_output.executive_summary.title == "Analytical snapshot"
    assert result.record.token_usage == TokenUsage(11, 7, 18)
    assert AIInsightRepository(engine).get(result.record.generation_id).validated_output
    assert len(calls) == 1
    with engine.connect() as connection:
        assert connection.execute(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id,
        )).scalar_one() == "ANALYTICS_READY"
        assert connection.execute(select(func.count()).select_from(tables.orders)).scalar_one() == orders_before


def test_pending_and_expired_lease(own_run):
    engine, run_id = own_run
    repo = AIInsightRepository(engine)
    snapshot = make_snapshot(run_id)
    first = repo.claim(snapshot, _identity(snapshot))
    provider = FakeProvider()
    service = AIInsightService(engine, provider=provider)
    pending = service.generate(run_id)
    assert pending.outcome == GenerationOutcome.PENDING
    assert pending.record.generation_id == first.record.generation_id
    assert provider.calls == 0
    past = datetime.now(timezone.utc) - timedelta(seconds=123)
    with engine.begin() as connection:
        connection.execute(tables.ai_insight_generations.update().where(
            tables.ai_insight_generations.c.generation_id == first.record.generation_id
        ).values(created_at=past, started_at=past,
                 lease_expires_at=past + timedelta(seconds=120)))
    renewed = service.generate(run_id)
    assert renewed.outcome == GenerationOutcome.SUCCEEDED
    assert renewed.record.generation_no == 2
    assert repo.get(first.record.generation_id).safe_error_code == SafeErrorCode.LEASE_EXPIRED
    assert provider.calls == 1


def test_concurrent_request_reuses_pending_claim(own_run):
    engine, run_id = own_run
    entered, release = Event(), Event()

    class BlockingProvider(FakeProvider):
        def generate(self, snapshot):
            entered.set()
            assert release.wait(10)
            return super().generate(snapshot)

    provider = BlockingProvider()
    service = AIInsightService(engine, provider=provider)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(service.generate, run_id)
        assert entered.wait(10)
        second = service.generate(run_id)
        assert second.outcome == GenerationOutcome.PENDING
        release.set()
        complete = first.result(timeout=10)
    assert complete.outcome == GenerationOutcome.SUCCEEDED
    assert provider.calls == 1


def test_missing_key_stops_before_claim(own_run):
    engine, run_id = own_run
    settings = Settings(_env_file=None, groq_api_key=None)
    service = AIInsightService(engine, settings=settings)
    result = service.generate(run_id)
    assert result.outcome == GenerationOutcome.MISSING_KEY
    assert AIInsightRepository(engine).history(run_id) == ()


def test_service_rejects_unvalidated_injected_provider_output(own_run, caplog):
    engine, run_id = own_run

    class InvalidProvider:
        def generate(self, snapshot):
            return ProviderResult(ValidatedInsight(InsightFinding(
                "Invented value", "Value is 99", ("kpi:otif_pct",),
            )), None)

    result = AIInsightService(engine, provider=InvalidProvider()).generate(run_id)
    assert result.outcome == GenerationOutcome.FAILED
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.diagnostic_stage == DiagnosticStage.SERVICE_REVALIDATION_FAILURE
    assert result.record.validated_output is None
    assert "stage=SERVICE_REVALIDATION_FAILURE" in caplog.text
    assert "Value is 99" not in caplog.text


def test_mocked_groq_failure_logs_only_allowlisted_stage(own_run, caplog):
    engine, run_id = own_run
    secret_marker = "synthetic-secret-marker"
    customer_marker = "synthetic-customer-marker"
    invalid = coded_insight()
    invalid["executive_summary"]["observation_code"] = customer_marker
    reply = sdk_response(json.dumps(invalid))
    completions = SimpleNamespace(create=lambda **kwargs: reply)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = GroqProvider(SecretStr(secret_marker), client=client)
    with caplog.at_level("WARNING", logger="supply_chain_analytics.ai.service"):
        result = AIInsightService(engine, provider=provider).generate(run_id)
    assert result.outcome == GenerationOutcome.FAILED
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.diagnostic_stage == DiagnosticStage.FINDING_VALIDATION_FAILURE
    assert result.finding_reason == FindingValidationReason.OBSERVATION_CODE_INVALID
    assert result.record.validated_output is None
    assert result.record.token_usage is None
    assert "stage=FINDING_VALIDATION_FAILURE" in caplog.text
    assert "finding_reason=OBSERVATION_CODE_INVALID" in caplog.text
    assert str(result.record.generation_id) in caplog.text
    assert secret_marker not in caplog.text
    assert customer_marker not in caplog.text
    with engine.connect() as connection:
        assert connection.execute(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )).scalar_one() == "ANALYTICS_READY"
        assert connection.execute(select(tables.ai_insight_generations.c.validated_output).where(
            tables.ai_insight_generations.c.generation_id == result.record.generation_id
        )).scalar_one() is None


def test_unknown_stage_uses_safe_fallback(own_run, caplog):
    engine, run_id = own_run
    secret_marker = "synthetic-secret-marker"

    class InvalidStageProvider:
        def generate(self, snapshot):
            raise ProviderFailure(SafeErrorCode.INVALID_OUTPUT, secret_marker)

    with caplog.at_level("WARNING", logger="supply_chain_analytics.ai.service"):
        result = AIInsightService(engine, provider=InvalidStageProvider()).generate(run_id)
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.diagnostic_stage == DiagnosticStage.UNCLASSIFIED_VALIDATION_FAILURE
    assert "stage=UNCLASSIFIED_VALIDATION_FAILURE" in caplog.text
    assert secret_marker not in caplog.text
