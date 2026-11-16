"""Backend-independent optional AI policy and bounded worker lifecycle."""
from __future__ import annotations

import logging
from queue import Empty, Full
from time import monotonic
from uuid import UUID

from supply_chain_analytics.ai.models import GenerationStatus, SafeErrorCode
from supply_chain_analytics.ai.generation_core import GenerationOutcome, GenerationResult
from supply_chain_analytics.kpi.models import AnalyticsFilters

LOGGER = logging.getLogger(__name__)
_RECORDED_AI_FAILURES = {
    SafeErrorCode.AUTHENTICATION, SafeErrorCode.RATE_LIMIT, SafeErrorCode.INVALID_OUTPUT,
}


class ManualRecoveryRequired(RuntimeError):
    """A persisted state cannot be replayed without operator review."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class WorkerUnavailable(RuntimeError):
    """Automation cannot safely start or retain its exclusive worker session."""


class OrchestrationServiceCore:
    """Adapters supply repositories, AI service and ownership assertion."""

    def _finish_loaded_run(self, run_id: UUID, status: str) -> str:
        self.ownership_check()
        if status == "ANALYTICS_READY":
            if not self.automatic_ai_generation:
                if not self.repository.transition(run_id, "ANALYTICS_READY", "COMPLETED"):
                    raise ManualRecoveryRequired("RUN_STATE_CHANGED")
                return "completed_ai_skipped"
            if not self.repository.transition(run_id, "ANALYTICS_READY", "AI_PENDING"):
                raise ManualRecoveryRequired("RUN_STATE_CHANGED")
        elif status != "AI_PENDING":
            raise ManualRecoveryRequired("RUN_STATE_UNSAFE_" + status)

        prior = self.ai_repository.automatic_attempt(run_id)
        if prior is None:
            if not self.automatic_ai_generation:
                raise ManualRecoveryRequired("AI_DISABLED_PENDING")
            self.ownership_check()
            result = self.ai.generate(run_id, AnalyticsFilters(), automatic=True)
        elif prior.status == GenerationStatus.SUCCEEDED:
            result = GenerationResult(GenerationOutcome.SUCCEEDED, prior)
        elif prior.status == GenerationStatus.FAILED:
            result = GenerationResult(GenerationOutcome.FAILED, prior, prior.safe_error_code)
        else:
            raise ManualRecoveryRequired("AI_OUTCOME_UNRESOLVED")

        self.ownership_check()
        if result.outcome == GenerationOutcome.SUCCEEDED and result.record is not None:
            outcome = "completed_ai_succeeded"
        elif (result.outcome == GenerationOutcome.FAILED and result.record is not None
              and result.record.safe_error_code in _RECORDED_AI_FAILURES):
            outcome = "completed_ai_failed"
        else:
            raise ManualRecoveryRequired("AI_OUTCOME_UNRESOLVED")
        if not self.repository.transition(run_id, "AI_PENDING", "COMPLETED"):
            raise ManualRecoveryRequired("RUN_STATE_CHANGED")
        return outcome


class PipelineWorkerCore:
    """Adapters acquire ownership before start; assertions guard every attempt."""

    def _assert_lock(self) -> None:
        raise NotImplementedError

    def _release_lock(self) -> None:
        """Backend cleanup after the loop; SQLite releases its lease after join."""

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def enqueue(self, run_id: UUID) -> bool:
        try:
            self.queue.put_nowait(run_id)
            return True
        except Full:
            LOGGER.warning("stage=orchestration outcome=deferred failure_code=QUEUE_FULL",
                           extra={"run_id": str(run_id)})
            return False

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join()
        self._thread = None

    def _attempt(self, run_id: UUID) -> None:
        self._assert_lock()
        try:
            outcome = self.service.process_run(run_id)
            self._assert_lock()
            LOGGER.info("stage=orchestration outcome=%s", outcome,
                        extra={"run_id": str(run_id)})
        except ManualRecoveryRequired as exc:
            LOGGER.error("stage=orchestration outcome=manual_recovery_required failure_code=%s",
                         exc.code, extra={"run_id": str(run_id)})
        except Exception as exc:
            self._assert_lock()
            code = getattr(exc, "code", type(exc).__name__)
            LOGGER.error("stage=orchestration outcome=failed failure_code=%s",
                         code, extra={"run_id": str(run_id)})

    def _work(self) -> None:
        last_sweep = 0.0
        try:
            self._assert_lock()
            if self.service.repository.has_loaded_runs():
                try:
                    self.service.kpis.get_manufacturing_kpis()
                except Exception:
                    LOGGER.error("stage=kpi_readiness outcome=failed failure_code=KPI_QUERY_FAILED",
                                 extra={"run_id": "-"})
            while not self._stop.is_set():
                self._assert_lock()
                if monotonic() - last_sweep >= self.sweep_seconds:
                    for run_id in self.service.repository.incomplete_runs():
                        if self._stop.is_set():
                            break
                        self._attempt(run_id)
                    last_sweep = monotonic()
                try:
                    run_id = self.queue.get(timeout=1.0)
                except Empty:
                    continue
                try:
                    if not self._stop.is_set():
                        self._attempt(run_id)
                finally:
                    self.queue.task_done()
        except Exception:
            LOGGER.error("stage=orchestration outcome=stopped failure_code=WORKER_UNAVAILABLE",
                         extra={"run_id": "-"})
        finally:
            self._release_lock()
