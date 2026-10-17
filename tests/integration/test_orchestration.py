from __future__ import annotations

from pathlib import Path
import hashlib
import json
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select, text

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ai.models import ClaimDisposition, GenerationRequestIdentity, SafeErrorCode
from supply_chain_analytics.ai.prompts import OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, validate_structured_response
from supply_chain_analytics.ai.provider import MODEL_ID, ProviderFailure, ProviderResult
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.ai.service import AIInsightService, GenerationOutcome
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.ingestion.repository import IngestionRepository
from supply_chain_analytics.ingestion.service import IngestionService
from supply_chain_analytics.ingestion.folder_watcher import FolderWatcher
from supply_chain_analytics.orchestration.worker import (
    ManualRecoveryRequired,
    OrchestrationRepository,
    OrchestrationService,
    PipelineWorker,
    WorkerUnavailable,
)
from tests.etl.conftest import make_raw_rows
from tests.ai_generation_support import make_snapshot
from tests.integration._database import require_integration_database


@pytest.fixture(scope="module")
def engine():
    engine = create_database_engine()
    require_integration_database(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    root = tmp_path / uuid4().hex
    return Settings(
        _env_file=None,
        input_folder=root / "inbox",
        archive_folder=root / "archive",
        rejected_folder=root / "rejected",
        log_folder=root / "logs",
        file_stability_interval_seconds=0.01,
        file_stability_required_checks=2,
        file_stability_timeout_seconds=1.0,
    )


def _write_candidate(settings: Settings, name: str) -> Path:
    settings.input_folder.mkdir(parents=True, exist_ok=True)
    path = settings.input_folder / name
    rows = make_raw_rows(3)
    base = 8_000_000 + int(hashlib.sha256(str(settings.input_folder.parent).encode()).hexdigest()[:6], 16) % 900_000
    for offset in range(3):
        sequence = base + offset
        rows.iloc[offset, rows.columns.get_loc("order_id")] = f"ORD{sequence:07d}"
        rows.iloc[offset, rows.columns.get_loc("order_line_id")] = f"ORD{sequence:07d}-01"
        rows.iloc[offset, rows.columns.get_loc("production_order_id")] = f"PROD{sequence:07d}"
        rows.iloc[offset, rows.columns.get_loc("shipment_id")] = f"SHP{sequence:07d}"
    rows.to_csv(path, index=False)
    return path


def _ingest(engine, settings: Settings, name: str):
    ingestion = IngestionService(settings, IngestionRepository(engine))
    ingestion.ensure_directories()
    path = _write_candidate(settings, name)
    return ingestion.process(path)


def _count(connection, table, run_id) -> int:
    return int(connection.scalar(select(func.count()).select_from(table)
                                 .where(table.c.ingestion_run_id == run_id)))


def test_csv_to_analytics_restart_recovery_and_duplicate(engine, settings: Settings) -> None:
    repository = OrchestrationRepository(engine)
    repository.preflight()
    first = _ingest(engine, settings, "first.csv")
    assert first.status == "RECEIVED" and first.run_id is not None
    assert first.run_id in repository.incomplete_runs()

    service = OrchestrationService(engine, settings)
    assert service.process_run(first.run_id) == "completed_ai_skipped"
    with engine.connect() as connection:
        run = connection.execute(select(tables.ingestion_runs)
                                 .where(tables.ingestion_runs.c.ingestion_run_id == first.run_id)
                                 ).mappings().one()
        assert run.status == "COMPLETED"
        assert run.accepted_row_count == 3
        assert _count(connection, tables.etl_checkpoints, first.run_id) == 1
        dq_before = _count(connection, tables.data_quality_events, first.run_id)
        lines_before = _count(connection, tables.order_lines, first.run_id)
        assert lines_before == 3

    restarted = OrchestrationService(engine, settings)
    assert restarted.process_run(first.run_id) == "already_completed"
    duplicate = _ingest(engine, settings, "duplicate.csv")
    assert duplicate.status == "DUPLICATE"
    assert restarted.process_run(duplicate.run_id) == "skipped"
    with engine.connect() as connection:
        assert _count(connection, tables.etl_checkpoints, first.run_id) == 1
        assert _count(connection, tables.data_quality_events, first.run_id) == dq_before
        assert _count(connection, tables.order_lines, first.run_id) == lines_before


def test_completed_m4_checkpoint_reconstructs_without_new_dq(engine, settings: Settings) -> None:
    from supply_chain_analytics.etl.pipeline import ETLPipeline
    from supply_chain_analytics.etl.repository import ETLRepository

    first = _ingest(engine, settings, "checkpoint.csv")
    ETLPipeline(settings, ETLRepository(engine)).run(first.run_id)
    with engine.connect() as connection:
        before = _count(connection, tables.data_quality_events, first.run_id)
    assert OrchestrationService(engine, settings).process_run(first.run_id) == "completed_ai_skipped"
    with engine.connect() as connection:
        assert _count(connection, tables.data_quality_events, first.run_id) == before
        assert _count(connection, tables.etl_checkpoints, first.run_id) == 1


def test_worker_lock_contention_and_clean_shutdown(engine, settings: Settings) -> None:
    first = PipelineWorker(engine, settings, sweep_seconds=60)
    second = PipelineWorker(engine, settings, sweep_seconds=60)
    first.start()
    try:
        with pytest.raises(WorkerUnavailable, match="advisory lock"):
            second.start()
        assert first.is_alive
    finally:
        first.stop()
    second.start()
    try:
        assert second.is_alive
    finally:
        second.stop()


def test_worker_startup_recovers_archived_received_run(engine, settings: Settings) -> None:
    first = _ingest(engine, settings, "startup.csv")
    worker = PipelineWorker(engine, settings, sweep_seconds=60)
    worker.start()
    try:
        deadline = monotonic() + 15
        while monotonic() < deadline:
            with engine.connect() as connection:
                status = connection.scalar(select(tables.ingestion_runs.c.status)
                                           .where(tables.ingestion_runs.c.ingestion_run_id == first.run_id))
            if status == "COMPLETED":
                break
            sleep(0.1)
        assert status == "COMPLETED"
    finally:
        worker.stop()


def test_interrupted_validation_without_evidence_retries_safely(engine, settings: Settings) -> None:
    first = _ingest(engine, settings, "validation.csv")
    with engine.begin() as connection:
        connection.execute(tables.ingestion_runs.update()
                           .where(tables.ingestion_runs.c.ingestion_run_id == first.run_id)
                           .values(status="VALIDATING"))
    assert OrchestrationService(engine, settings).process_run(first.run_id) == "completed_ai_skipped"
    with engine.connect() as connection:
        assert _count(connection, tables.etl_checkpoints, first.run_id) == 1


def test_legacy_missing_checkpoint_is_manual_only(engine, settings: Settings) -> None:
    first = _ingest(engine, settings, "legacy.csv")
    with engine.begin() as connection:
        connection.execute(tables.ingestion_runs.update()
                           .where(tables.ingestion_runs.c.ingestion_run_id == first.run_id)
                           .values(status="TRANSFORMING"))
    with pytest.raises(ManualRecoveryRequired, match="CHECKPOINT_MISSING"):
        OrchestrationService(engine, settings).process_run(first.run_id)
    with engine.connect() as connection:
        assert _count(connection, tables.order_lines, first.run_id) == 0


def test_archive_corruption_is_manual_only(engine, settings: Settings) -> None:
    first = _ingest(engine, settings, "corrupt.csv")
    archive = settings.archive_folder / Path(first.archived_path).relative_to("archive")
    archive.write_text("corrupt", encoding="utf-8")
    with pytest.raises(ManualRecoveryRequired, match="ARCHIVE_INTEGRITY_MISMATCH"):
        OrchestrationService(engine, settings).process_run(first.run_id)
    with engine.connect() as connection:
        assert _count(connection, tables.etl_checkpoints, first.run_id) == 0


def test_worker_stops_after_lock_connection_loss(engine, settings: Settings) -> None:
    worker = PipelineWorker(engine, settings, sweep_seconds=60)
    worker.start()
    try:
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT pg_terminate_backend(:pid)"),
                                     {"pid": worker._lock_pid})
        deadline = monotonic() + 5
        while worker.is_alive and monotonic() < deadline:
            sleep(0.1)
        assert not worker.is_alive
    finally:
        worker.stop()


def test_durable_sweep_pages_beyond_queue_capacity(engine) -> None:
    run_ids = [uuid4() for _ in range(65)]
    try:
        with engine.begin() as connection:
            connection.execute(insert(tables.ingestion_runs), [
                dict(ingestion_run_id=run_id, source_type="folder",
                     source_identifier=f"m9a2-page:{run_id}",
                     original_filename=f"{run_id}.csv", status="RECEIVED")
                for run_id in run_ids
            ])
        observed = set(OrchestrationRepository(engine).incomplete_runs())
        assert set(run_ids) <= observed
    finally:
        with engine.begin() as connection:
            connection.execute(delete(tables.ingestion_runs)
                               .where(tables.ingestion_runs.c.ingestion_run_id.in_(run_ids)))


def test_folder_watcher_runs_full_automated_pipeline(engine, settings: Settings) -> None:
    class Observer:
        def schedule(self, *args, **kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def join(self):
            pass

    name = f"automated-{uuid4().hex}.csv"
    _write_candidate(settings, name)
    watcher = FolderWatcher(
        settings,
        IngestionService(settings, IngestionRepository(engine)),
        observer=Observer(),
        pipeline_worker=PipelineWorker(engine, settings, sweep_seconds=60),
    )
    watcher.start()
    try:
        deadline = monotonic() + 15
        status = None
        while monotonic() < deadline:
            with engine.connect() as connection:
                status = connection.scalar(select(tables.ingestion_runs.c.status)
                                           .where(tables.ingestion_runs.c.original_filename == name))
            if status == "COMPLETED":
                break
            sleep(0.1)
        assert status == "COMPLETED"
    finally:
        watcher.stop()


class _FakeAIProvider:
    def __init__(self, failure: SafeErrorCode | None = None) -> None:
        self.calls = 0
        self.failure = failure

    def generate(self, snapshot):
        self.calls += 1
        if self.failure:
            raise ProviderFailure(self.failure)
        coded = {
            "executive_summary": {"observation_code": "EXEC_KPI_AVAILABLE",
                                  "uncertainty_code": "NONE", "evidence_ids": ["kpi:otif_pct"]},
            "positive_signals": [], "risks": [], "possible_drivers": [],
            "recommended_checks": [], "data_quality_caveats": [],
        }
        return ProviderResult(validate_structured_response(json.dumps(coded), snapshot), None)


def _automatic_service(engine, settings, provider, monkeypatch):
    monkeypatch.setattr("supply_chain_analytics.ai.service.build_evidence",
                        lambda unused_engine, run_id, filters: make_snapshot(run_id, filters))
    service = OrchestrationService(engine, settings)
    service.automatic_ai_generation = True
    service.ai = AIInsightService(engine, provider=provider)
    return service


def test_auto_ai_success_and_restart_reuse_in_isolated_database(engine, settings, monkeypatch) -> None:
    first = _ingest(engine, settings, "auto-success.csv")
    provider = _FakeAIProvider()
    service = _automatic_service(engine, settings, provider, monkeypatch)
    assert service.process_run(first.run_id) == "completed_ai_succeeded"
    assert provider.calls == 1
    with engine.connect() as connection:
        run = connection.execute(select(tables.ingestion_runs.c.status, tables.ingestion_runs.c.completed_at)
                                 .where(tables.ingestion_runs.c.ingestion_run_id == first.run_id)).one()
        assert run.status == "COMPLETED" and run.completed_at is not None
        assert _count(connection, tables.ai_insight_generations, first.run_id) == 1
    restarted = _automatic_service(engine, settings, provider, monkeypatch)
    assert restarted.process_run(first.run_id) == "already_completed"
    assert AIInsightService(engine, provider=provider).generate(first.run_id).outcome == GenerationOutcome.SUCCEEDED
    assert provider.calls == 1


def test_auto_timeout_remains_pending_and_restart_never_replays(engine, settings, monkeypatch) -> None:
    first = _ingest(engine, settings, "auto-timeout.csv")
    provider = _FakeAIProvider(SafeErrorCode.TIMEOUT)
    service = _automatic_service(engine, settings, provider, monkeypatch)
    with pytest.raises(ManualRecoveryRequired, match="AI_OUTCOME_UNRESOLVED"):
        service.process_run(first.run_id)
    assert provider.calls == 1
    with engine.connect() as connection:
        assert connection.scalar(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == first.run_id)) == "AI_PENDING"
        assert _count(connection, tables.ai_insight_generations, first.run_id) == 1
    restarted = _automatic_service(engine, settings, provider, monkeypatch)
    with pytest.raises(ManualRecoveryRequired, match="AI_OUTCOME_UNRESOLVED"):
        restarted.process_run(first.run_id)
    assert provider.calls == 1


@pytest.mark.parametrize("code", [
    SafeErrorCode.AUTHENTICATION, SafeErrorCode.RATE_LIMIT, SafeErrorCode.INVALID_OUTPUT,
])
def test_recorded_known_ai_failure_completes_without_replay(engine, settings, monkeypatch, code) -> None:
    first = _ingest(engine, settings, f"auto-failure-{code.value.lower()}.csv")
    provider = _FakeAIProvider(code)
    service = _automatic_service(engine, settings, provider, monkeypatch)
    assert service.process_run(first.run_id) == "completed_ai_failed"
    assert provider.calls == 1
    with engine.connect() as connection:
        assert connection.scalar(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == first.run_id)) == "COMPLETED"
        assert connection.scalar(select(tables.ai_insight_generations.c.safe_error_code).where(
            tables.ai_insight_generations.c.ingestion_run_id == first.run_id)) == code
    assert _automatic_service(engine, settings, provider, monkeypatch).process_run(first.run_id) == "already_completed"
    assert provider.calls == 1


def test_expired_claim_is_not_automatically_replayed(engine, settings) -> None:
    first = _ingest(engine, settings, "expired-claim.csv")
    assert OrchestrationService(engine, settings).process_run(first.run_id) == "completed_ai_skipped"
    snapshot = make_snapshot(first.run_id)
    identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id=MODEL_ID, prompt_version=PROMPT_VERSION,
        schema_version=OUTPUT_SCHEMA_VERSION,
    )
    repository = AIInsightRepository(engine)
    original = repository.claim(snapshot, identity)
    past = datetime.now(timezone.utc) - timedelta(minutes=3)
    with engine.begin() as connection:
        connection.execute(tables.ai_insight_generations.update().where(
            tables.ai_insight_generations.c.generation_id == original.record.generation_id
        ).values(created_at=past, started_at=past, lease_expires_at=past + timedelta(seconds=120)))
    resumed = repository.claim(snapshot, identity, automatic=True)
    assert resumed.disposition == ClaimDisposition.REUSED_PENDING
    assert resumed.record.generation_id == original.record.generation_id
    with engine.connect() as connection:
        assert _count(connection, tables.ai_insight_generations, first.run_id) == 1
