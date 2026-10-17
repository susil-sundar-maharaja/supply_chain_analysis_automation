"""M8-A PostgreSQL lifecycle tests using only test-owned operational rows."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from supply_chain_analytics.ai.models import (
    ClaimDisposition, EvidenceItem, EvidenceSnapshot, GenerationContractError,
    GenerationRequestIdentity, GenerationStatus, InsightFinding, SafeErrorCode,
    TokenUsage, ValidatedInsight, canonical_json,
)
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from tests.integration._database import require_integration_database


@pytest.fixture
def own_run():
    engine = create_database_engine()
    require_integration_database(engine)
    run_id = uuid4()
    with engine.connect() as connection:
        if connection.execute(text("select current_database()" )).scalar_one() != "supply_chain_analytics":
            pytest.fail("M8-A integration target is not the application database", pytrace=False)
        if connection.execute(text("select inet_server_port()")).scalar_one() == 5432:
            pytest.fail("M8-A integration must not use the primary PostgreSQL port", pytrace=False)
        if connection.execute(text("select version_num from alembic_version")).scalar_one() != "d4f82c9a17b3":
            pytest.fail("M8-A integration requires the verified migration head", pytrace=False)
    with engine.begin() as connection:
        connection.execute(tables.ingestion_runs.insert().values(
            ingestion_run_id=run_id, source_type="M8_TEST", original_filename="m8-test-only.csv",
            status="ANALYTICS_READY",
        ))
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


def _request(run_id, selected="", at=None):
    filters = {
        "start_date": None, "end_date": None, "plant_ids": [], "warehouse_ids": [],
        "customer_ids": [selected] if selected else [],
        "product_categories": [], "carrier_ids": [],
    }
    snapshot = EvidenceSnapshot(
        associated_run_id=run_id, captured_at=at or datetime.now(timezone.utc),
        requested_filters_json=canonical_json(filters), filter_scopes_json="{}",
        items=(EvidenceItem.from_facts("kpi:otif_pct", "kpi", {"value": "95", "unit": "percent"}),),
    )
    identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="test-model", prompt_version="p1", schema_version="s1"
    )
    return snapshot, identity


def test_claim_transitions_reuse_and_retry(own_run):
    engine, run_id = own_run
    repo = AIInsightRepository(engine)
    now = datetime.now(timezone.utc)
    snapshot, identity = _request(run_id, at=now)
    with engine.connect() as connection:
        orders_before = connection.execute(select(func.count()).select_from(tables.orders)).scalar_one()
    with pytest.raises(GenerationContractError, match="does not match"):
        repo.claim(snapshot, replace(identity, run_id=uuid4()), now=now)
    first = repo.claim(snapshot, identity, now=now)
    assert first.disposition == ClaimDisposition.CREATED
    assert repo.claim(snapshot, identity, now=now).disposition == ClaimDisposition.REUSED_PENDING
    failed = repo.mark_failed(first.record.generation_id, SafeErrorCode.TIMEOUT, now=now + timedelta(seconds=1))
    assert failed.status == GenerationStatus.FAILED
    second = repo.claim(snapshot, identity, now=now + timedelta(seconds=2))
    assert second.record.generation_no == 2
    output = ValidatedInsight(InsightFinding("Summary", "Observed KPI", ("kpi:otif_pct",)))
    succeeded = repo.mark_succeeded(second.record.generation_id, output, TokenUsage(2, 3, 5), now=now + timedelta(seconds=3))
    assert succeeded.status == GenerationStatus.SUCCEEDED
    assert repo.claim(snapshot, identity, now=now + timedelta(seconds=4)).disposition == ClaimDisposition.REUSED_SUCCESS
    assert len(repo.history(run_id)) == 2
    with pytest.raises(GenerationContractError):
        repo.mark_failed(second.record.generation_id, SafeErrorCode.TIMEOUT, now=now + timedelta(seconds=4))
    with engine.connect() as connection:
        assert connection.execute(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )).scalar_one() == "ANALYTICS_READY"
        assert connection.execute(select(func.count()).select_from(tables.orders)).scalar_one() == orders_before


def test_expired_lease_and_late_worker_rejected(own_run):
    engine, run_id = own_run
    repo = AIInsightRepository(engine)
    now = datetime.now(timezone.utc)
    snapshot, identity = _request(run_id, at=now)
    first = repo.claim(snapshot, identity, now=now)
    replacement = repo.claim(snapshot, identity, now=now + timedelta(seconds=121))
    assert replacement.record.generation_no == 2
    assert repo.get(first.record.generation_id).safe_error_code == SafeErrorCode.LEASE_EXPIRED
    with pytest.raises(GenerationContractError):
        repo.mark_succeeded(first.record.generation_id,
                            ValidatedInsight(InsightFinding("Summary", "Late", ("kpi:otif_pct",))),
                            now=now + timedelta(seconds=122))


def test_five_filtered_variants_and_concurrent_claim(own_run):
    engine, run_id = own_run
    repo = AIInsightRepository(engine)
    unfiltered = _request(run_id)
    assert repo.claim(*unfiltered).disposition == ClaimDisposition.CREATED
    requests = [_request(run_id, f"customer-{index}") for index in range(6)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        duplicate = list(executor.map(lambda _: repo.claim(*requests[0]), range(2)))
    assert {item.disposition for item in duplicate} == {ClaimDisposition.CREATED, ClaimDisposition.REUSED_PENDING}
    for snapshot, identity in requests[1:5]:
        assert repo.claim(snapshot, identity).disposition == ClaimDisposition.CREATED
    assert repo.claim(*requests[5]).disposition == ClaimDisposition.FILTER_LIMIT_REACHED
    assert repo.claim(*requests[0]).disposition == ClaimDisposition.REUSED_PENDING
    assert len(repo.history(run_id)) == 6
