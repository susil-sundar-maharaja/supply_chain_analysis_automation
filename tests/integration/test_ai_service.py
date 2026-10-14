"""M8-B lifecycle against test-owned PostgreSQL rows and a fake provider."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from supply_chain_analytics.ai.models import (
    GenerationRequestIdentity, GenerationStatus, InsightFinding, SafeErrorCode,
    TokenUsage, ValidatedInsight,
)
from supply_chain_analytics.ai.prompts import (
    OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, validate_response,
)
from supply_chain_analytics.ai.provider import MODEL_ID, ProviderFailure, ProviderResult
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.ai.service import AIInsightService, GenerationOutcome
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.ai_generation_support import insight, make_snapshot
from tests.integration._database import require_integration_database


@pytest.fixture
def own_run(monkeypatch):
    engine = create_database_engine()
    require_integration_database(engine)
    run_id = uuid4()
    with engine.connect() as connection:
        assert connection.execute(text("select current_database()")).scalar_one() == "supply_chain_analytics"
        assert connection.execute(text("select version_num from alembic_version")).scalar_one() == "a91d6e4c2b8f"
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
            validate_response(json.dumps(insight()), snapshot), TokenUsage(11, 7, 18),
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


def test_service_rejects_unvalidated_injected_provider_output(own_run):
    engine, run_id = own_run

    class InvalidProvider:
        def generate(self, snapshot):
            return ProviderResult(ValidatedInsight(InsightFinding(
                "Invented value", "Value is 99", ("kpi:otif_pct",),
            )), None)

    result = AIInsightService(engine, provider=InvalidProvider()).generate(run_id)
    assert result.outcome == GenerationOutcome.FAILED
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.record.validated_output is None
