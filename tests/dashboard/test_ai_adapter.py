from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from supply_chain_analytics.ai.models import (
    GenerationRequestIdentity, GenerationStatus, InsightFinding,
    PersistedGenerationRecord, SafeErrorCode, TokenUsage, ValidatedInsight,
)
from supply_chain_analytics.ai.generation_core import GenerationOutcome, GenerationResult
from supply_chain_analytics.dashboard import ai_adapter, queries
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.ai_generation_support import make_snapshot


def _record(*, filters=AnalyticsFilters(), status=GenerationStatus.SUCCEEDED):
    snapshot = make_snapshot(filters=filters)
    identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="synthetic-model", prompt_version="test-prompt", schema_version="test-schema",
    )
    now = datetime(2026, 10, 14, tzinfo=timezone.utc)
    finding = InsightFinding("A signal", "Investigate the KPI", ("kpi:otif_pct",))
    return PersistedGenerationRecord(
        generation_id=uuid4(), identity=identity, generation_no=1, status=status,
        evidence_snapshot=snapshot,
        validated_output=ValidatedInsight(finding) if status == GenerationStatus.SUCCEEDED else None,
        created_at=now, started_at=now, lease_expires_at=now + timedelta(minutes=2),
        finished_at=now if status != GenerationStatus.PENDING else None,
        token_usage=TokenUsage(12, 8, 20) if status == GenerationStatus.SUCCEEDED else None,
        safe_error_code=None,
    )


def test_eligible_run_uses_last_successful_not_latest_failed(monkeypatch):
    ready = uuid4()
    monkeypatch.setattr(queries, "get_run_freshness", lambda: {
        "latest": {"ingestion_run_id": uuid4(), "status": "FAILED"},
        "last_successful": {"ingestion_run_id": str(ready)}, "stale": True,
    })
    assert ai_adapter.eligible_run_id() == ready
    monkeypatch.setattr(queries, "get_run_freshness", lambda: {"last_successful": None})
    assert ai_adapter.eligible_run_id() is None


def test_repository_and_service_use_sqlite_store(monkeypatch):
    store = object()
    calls = []

    class FakeRepository:
        def __init__(self, given):
            assert given is store

        def history(self, run_id):
            calls.append(("history", run_id))
            return ()

        def get(self, generation_id):
            calls.append(("get", generation_id))
            return None

    class FakeService:
        def __init__(self, given):
            assert given is store

        def generate(self, run_id, filters):
            calls.append(("generate", run_id, filters))
            return GenerationResult(GenerationOutcome.MISSING_KEY)

    monkeypatch.setattr("supply_chain_analytics.dashboard.sqlite_backend.configured_store", lambda: store)
    monkeypatch.setattr("supply_chain_analytics.sqlite_ops.ai.SQLiteAIInsightRepository", FakeRepository)
    monkeypatch.setattr("supply_chain_analytics.sqlite_ops.ai_service.SQLiteAIInsightService", FakeService)
    run_id, generation_id = uuid4(), uuid4()
    filters = AnalyticsFilters(customer_ids=("C-1",))
    assert ai_adapter.read_history(run_id) == ()
    assert ai_adapter.read_generation(generation_id) is None
    assert ai_adapter.generate(run_id, filters).outcome == GenerationOutcome.MISSING_KEY
    assert calls == [("history", run_id), ("get", generation_id), ("generate", run_id, filters)]


def test_saved_selection_uses_canonical_filter_identity_and_run():
    filters = AnalyticsFilters(customer_ids=("C-2", "C-1"), plant_ids=("P-1",))
    record = _record(filters=filters)
    same_order_independent = AnalyticsFilters(customer_ids=("C-1", "C-2"), plant_ids=("P-1",))
    assert ai_adapter.matches_selection(record, record.identity.run_id, same_order_independent)
    assert not ai_adapter.matches_selection(record, uuid4(), same_order_independent)
    assert not ai_adapter.matches_selection(record, record.identity.run_id, AnalyticsFilters())
    chosen, matched = ai_adapter.displayable_success((record,), record.identity.run_id, AnalyticsFilters())
    assert chosen is record and not matched


def test_saved_evidence_allowlist_keeps_kpi_units_basis_scope_and_excludes_identifiers():
    record = _record(filters=AnalyticsFilters(customer_ids=("PRIVATE-CUSTOMER",)))
    references = ai_adapter.resolve_evidence(record, ("kpi:otif_pct", "missing", "kpi:otif_pct"))
    assert len(references) == 1
    rendered = " ".join(references[0].lines)
    assert "OTIF" in rendered and "percent" in rendered
    assert "Date basis:" in rendered and "eligible rows:" in rendered
    assert "Applicable filter scope: Delivery & Freight" in rendered
    assert "PRIVATE-CUSTOMER" not in rendered
    assert ai_adapter.resolve_evidence(record, ("unknown",)) == ()
    assert "Customers: 1 selected" in ai_adapter.filter_summary(
        {"customer_ids": ["PRIVATE-CUSTOMER"]})
    assert "PRIVATE-CUSTOMER" not in ai_adapter.filter_summary({"customer_ids": ["PRIVATE-CUSTOMER"]})


@pytest.mark.parametrize("outcome", list(GenerationOutcome))
def test_every_generation_outcome_has_safe_message(outcome):
    assert ai_adapter.status_message(GenerationResult(outcome))


@pytest.mark.parametrize("code", list(SafeErrorCode))
def test_every_provider_error_has_safe_message(code):
    message = ai_adapter.status_message(GenerationResult(GenerationOutcome.FAILED, safe_error_code=code))
    assert message == ai_adapter.ERROR_MESSAGES[code]


def test_pending_lease_and_failed_record_status():
    pending = _record(status=GenerationStatus.PENDING)
    assert ai_adapter.record_status_message(pending, now=pending.created_at) == "Pending"
    assert "lease expired" in ai_adapter.record_status_message(
        pending, now=pending.lease_expires_at + timedelta(seconds=1)).lower()
    failed = replace(_record(status=GenerationStatus.FAILED), safe_error_code=SafeErrorCode.RATE_LIMIT)
    assert "rate limit" in ai_adapter.record_status_message(failed).lower()
