from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError
from supply_chain_analytics.ai.models import GenerationStatus, SafeErrorCode
from supply_chain_analytics.ai.service import GenerationOutcome, GenerationResult
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.orchestration.worker import (
    ManualRecoveryRequired,
    OrchestrationRepository,
    OrchestrationService,
    PipelineWorker,
    WorkerUnavailable,
)


def service_for(status: str, *, checkpoint: str | None = None,
                dq_count: int = 0, quarantine_count: int = 0):
    run_id = uuid4()
    state = dict(status=status, file_id=uuid4(), source_type="folder",
                 batch_status=checkpoint, dq_count=dq_count,
                 quarantine_count=quarantine_count)
    repository = Mock()
    repository.state.return_value = state
    repository.reset_interrupted_validation.return_value = True
    service = object.__new__(OrchestrationService)
    service.repository = repository
    service.etl = Mock()
    service.etl.repository.load_input.return_value = SimpleNamespace(archived_path="archive/input.csv")
    service.etl._resolve_archive_path.return_value = "archive/input.csv"
    result = SimpleNamespace(batch_status=BatchStatus.READY_FOR_LOADING)
    service.etl.run.return_value = result
    service.etl.reconstruct.return_value = result
    service.loader = Mock()
    service.loader.load.return_value = SimpleNamespace(status="ANALYTICS_READY",
                                                        reconciliation_passed=True,
                                                        already_loaded=False)
    service.kpis = Mock()
    service.ai = Mock()
    service.ai_repository = Mock()
    service.ai_repository.automatic_attempt.return_value = None
    service.automatic_ai_generation = False
    service.ownership_check = Mock()
    return run_id, service


def test_received_run_uses_m4_then_m5_then_m6() -> None:
    run_id, service = service_for("RECEIVED")
    assert service.process_run(run_id) == "completed_ai_skipped"
    assert service.etl._verify_archive.call_count == 2
    service.etl.run.assert_called_once_with(run_id)
    service.etl.reconstruct.assert_not_called()
    service.loader.load.assert_called_once_with(service.etl.run.return_value)
    service.kpis.get_manufacturing_kpis.assert_called_once_with()


def test_archived_received_run_is_processed_from_persisted_id() -> None:
    run_id, service = service_for("RECEIVED")
    assert service.process_run(run_id) == "completed_ai_skipped"
    service.repository.state.assert_called_with(run_id)


def test_checkpoint_recovery_reconstructs_without_m4_write() -> None:
    run_id, service = service_for("TRANSFORMING", checkpoint="READY_FOR_LOADING")
    assert service.process_run(run_id) == "completed_ai_skipped"
    service.etl.reconstruct.assert_called_once_with(run_id)
    service.etl.run.assert_not_called()
    service.loader.load.assert_called_once_with(service.etl.reconstruct.return_value)


def test_incompatible_checkpoint_requires_manual_recovery() -> None:
    run_id, service = service_for("TRANSFORMING")
    service.etl.reconstruct.side_effect = ETLRecoveryError("SETTINGS_CHANGED", "changed")
    with pytest.raises(ManualRecoveryRequired, match="SETTINGS_CHANGED"):
        service.process_run(run_id)
    service.loader.load.assert_not_called()


def test_interrupted_validation_retries_only_after_clean_evidence() -> None:
    run_id, service = service_for("VALIDATING")
    assert service.process_run(run_id) == "completed_ai_skipped"
    service.repository.reset_interrupted_validation.assert_called_once_with(run_id)
    service.etl.run.assert_called_once_with(run_id)


def test_validation_with_durable_evidence_requires_manual_recovery() -> None:
    run_id, service = service_for("VALIDATING", dq_count=1)
    service.repository.reset_interrupted_validation.return_value = False
    with pytest.raises(ManualRecoveryRequired, match="VALIDATION_EVIDENCE_INCONSISTENT"):
        service.process_run(run_id)
    service.etl.run.assert_not_called()


@pytest.mark.parametrize("status", ["LOADING", "FAILED"])
def test_unsafe_interrupted_state_requires_manual_recovery(status: str) -> None:
    run_id, service = service_for(status)
    with pytest.raises(ManualRecoveryRequired, match="RUN_STATE_UNSAFE"):
        service.process_run(run_id)
    service.loader.load.assert_not_called()


@pytest.mark.parametrize("status", ["DUPLICATE", "REJECTED", "COMPLETED"])
def test_terminal_state_never_reloads(status: str) -> None:
    run_id, service = service_for(status)
    assert service.process_run(run_id) in {"skipped", "already_completed"}
    service.etl.run.assert_not_called()
    service.loader.load.assert_not_called()


def test_received_with_legacy_evidence_is_rejected() -> None:
    run_id, service = service_for("RECEIVED", dq_count=1)
    with pytest.raises(ManualRecoveryRequired, match="UNEXPECTED_M4_EVIDENCE"):
        service.process_run(run_id)


def test_archive_corruption_stops_before_m4() -> None:
    run_id, service = service_for("RECEIVED")
    service.etl._verify_archive.side_effect = ETLRecoveryError("ARCHIVE_INTEGRITY_MISMATCH", "changed")
    with pytest.raises(ManualRecoveryRequired, match="ARCHIVE_INTEGRITY_MISMATCH"):
        service.process_run(run_id)
    service.etl.run.assert_not_called()


def test_loading_failure_does_not_run_kpis() -> None:
    run_id, service = service_for("RECEIVED")
    service.loader.load.side_effect = RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        service.process_run(run_id)
    service.kpis.get_manufacturing_kpis.assert_not_called()


def test_kpi_failure_does_not_retry_loading() -> None:
    run_id, service = service_for("RECEIVED")
    service.kpis.get_manufacturing_kpis.side_effect = RuntimeError("query failed")
    with pytest.raises(RuntimeError, match="query failed"):
        service.process_run(run_id)
    service.loader.load.assert_called_once()


def test_m5_already_loaded_race_is_safe() -> None:
    run_id, service = service_for("TRANSFORMING")
    service.loader.load.return_value.already_loaded = True
    assert service.process_run(run_id) == "completed_ai_skipped"
    service.kpis.get_manufacturing_kpis.assert_called_once()


def test_schema_preflight_rejects_missing_checkpoint_table() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.return_value = None
    with pytest.raises(WorkerUnavailable, match="ops.etl_checkpoints"):
        OrchestrationRepository(engine).preflight()


def test_worker_rejects_lost_database_connection() -> None:
    worker = object.__new__(PipelineWorker)
    worker._lock_pid = 123
    worker._lock_connection = Mock()
    worker._lock_connection.scalar.side_effect = OSError("connection lost")
    with pytest.raises(WorkerUnavailable, match="lock session was lost"):
        worker._assert_lock()


def test_lost_lock_after_m4_stops_before_loading() -> None:
    run_id, service = service_for("RECEIVED")
    service.ownership_check.side_effect = WorkerUnavailable("lock lost")
    with pytest.raises(WorkerUnavailable, match="lock lost"):
        service.process_run(run_id)
    service.etl.run.assert_called_once_with(run_id)
    service.loader.load.assert_not_called()


def test_bounded_queue_defers_to_durable_database_sweep() -> None:
    worker = object.__new__(PipelineWorker)
    from queue import Queue
    worker.queue = Queue(maxsize=1)
    assert worker.enqueue(uuid4())
    assert not worker.enqueue(uuid4())


def test_disabled_ai_completes_without_provider_or_history() -> None:
    run_id, service = service_for("ANALYTICS_READY")
    assert service.process_run(run_id) == "completed_ai_skipped"
    service.repository.transition.assert_called_once_with(run_id, "ANALYTICS_READY", "COMPLETED")
    service.ai.generate.assert_not_called()
    service.ai_repository.automatic_attempt.assert_not_called()


def test_automatic_ai_success_completes_once() -> None:
    run_id, service = service_for("ANALYTICS_READY")
    service.automatic_ai_generation = True
    saved = SimpleNamespace(status=GenerationStatus.SUCCEEDED, safe_error_code=None)
    service.ai.generate.return_value = GenerationResult(GenerationOutcome.SUCCEEDED, saved)
    assert service.process_run(run_id) == "completed_ai_succeeded"
    service.ai.generate.assert_called_once_with(run_id, AnalyticsFilters(), automatic=True)
    assert service.repository.transition.call_args_list == [
        ((run_id, "ANALYTICS_READY", "AI_PENDING"),),
        ((run_id, "AI_PENDING", "COMPLETED"),),
    ]
    service.repository.state.return_value["status"] = "COMPLETED"
    assert service.process_run(run_id) == "already_completed"
    service.ai.generate.assert_called_once()


@pytest.mark.parametrize("code,completed", [
    (SafeErrorCode.AUTHENTICATION, True),
    (SafeErrorCode.RATE_LIMIT, True),
    (SafeErrorCode.INVALID_OUTPUT, True),
    (SafeErrorCode.TIMEOUT, False),
    (SafeErrorCode.PROVIDER_UNAVAILABLE, False),
    (SafeErrorCode.PROVIDER_ERROR, False),
])
def test_recorded_ai_failure_classifies_ambiguous_outcomes(code, completed) -> None:
    run_id, service = service_for("AI_PENDING")
    service.automatic_ai_generation = True
    saved = SimpleNamespace(status=GenerationStatus.FAILED, safe_error_code=code)
    service.ai_repository.automatic_attempt.return_value = saved
    if completed:
        assert service.process_run(run_id) == "completed_ai_failed"
        service.repository.transition.assert_called_once_with(run_id, "AI_PENDING", "COMPLETED")
    else:
        with pytest.raises(ManualRecoveryRequired, match="AI_OUTCOME_UNRESOLVED"):
            service.process_run(run_id)
        service.repository.transition.assert_not_called()
    service.ai.generate.assert_not_called()


@pytest.mark.parametrize("status", [GenerationStatus.PENDING, GenerationStatus.SUCCEEDED])
def test_restart_reuses_prior_ai_attempt_without_provider(status) -> None:
    run_id, service = service_for("AI_PENDING")
    service.automatic_ai_generation = True
    service.ai_repository.automatic_attempt.return_value = SimpleNamespace(
        status=status, safe_error_code=None,
    )
    if status == GenerationStatus.PENDING:
        with pytest.raises(ManualRecoveryRequired, match="AI_OUTCOME_UNRESOLVED"):
            service.process_run(run_id)
        service.repository.transition.assert_not_called()
    else:
        assert service.process_run(run_id) == "completed_ai_succeeded"
    service.ai.generate.assert_not_called()


def test_interrupted_ai_without_claim_can_resume_once() -> None:
    run_id, service = service_for("AI_PENDING")
    service.automatic_ai_generation = True
    saved = SimpleNamespace(status=GenerationStatus.SUCCEEDED, safe_error_code=None)
    service.ai.generate.return_value = GenerationResult(GenerationOutcome.SUCCEEDED, saved)
    assert service.process_run(run_id) == "completed_ai_succeeded"
    service.ai.generate.assert_called_once_with(run_id, AnalyticsFilters(), automatic=True)


def test_disabling_ai_during_pending_state_does_not_start_provider() -> None:
    run_id, service = service_for("AI_PENDING")
    with pytest.raises(ManualRecoveryRequired, match="AI_DISABLED_PENDING"):
        service.process_run(run_id)
    service.ai.generate.assert_not_called()
    service.repository.transition.assert_not_called()


@pytest.mark.parametrize("outcome", [
    GenerationOutcome.MISSING_KEY, GenerationOutcome.NO_EVIDENCE,
    GenerationOutcome.INVALID_EVIDENCE, GenerationOutcome.STALE,
])
def test_ai_without_record_stays_pending_for_review(outcome) -> None:
    run_id, service = service_for("AI_PENDING")
    service.automatic_ai_generation = True
    service.ai.generate.return_value = GenerationResult(outcome)
    with pytest.raises(ManualRecoveryRequired, match="AI_OUTCOME_UNRESOLVED"):
        service.process_run(run_id)
    service.repository.transition.assert_not_called()


def test_guarded_transition_failure_stops_processing() -> None:
    run_id, service = service_for("ANALYTICS_READY")
    service.repository.transition.return_value = False
    with pytest.raises(ManualRecoveryRequired, match="RUN_STATE_CHANGED"):
        service.process_run(run_id)
    service.ai.generate.assert_not_called()


def test_lock_loss_after_ai_result_leaves_run_pending_for_recovery() -> None:
    run_id, service = service_for("AI_PENDING")
    service.automatic_ai_generation = True
    saved = SimpleNamespace(status=GenerationStatus.SUCCEEDED, safe_error_code=None)
    service.ai.generate.return_value = GenerationResult(GenerationOutcome.SUCCEEDED, saved)
    service.ownership_check.side_effect = [None, None, WorkerUnavailable("lock lost")]
    with pytest.raises(WorkerUnavailable, match="lock lost"):
        service.process_run(run_id)
    service.ai.generate.assert_called_once()
    service.repository.transition.assert_not_called()
