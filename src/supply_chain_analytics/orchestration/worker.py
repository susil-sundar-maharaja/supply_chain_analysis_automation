"""Single-worker, PostgreSQL-backed handoff through optional M8 insights."""

from __future__ import annotations

import logging
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from typing import Callable, Iterator
from uuid import UUID

from sqlalchemy import Engine, func, select, text, tuple_
from sqlalchemy.engine import Connection

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ai.models import GenerationStatus, SafeErrorCode
from supply_chain_analytics.ai.repository import AIInsightRepository
from supply_chain_analytics.ai.service import AIInsightService, GenerationOutcome, GenerationResult
from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError, ETLTechnicalError
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.kpi.service import KPIService
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.loading.loader import DataLoader


LOGGER = logging.getLogger(__name__)
_WORKER_LOCK = 1295597874  # Stable application-wide PostgreSQL bigint advisory lock.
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


class OrchestrationRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def preflight(self) -> None:
        try:
            with self.engine.connect() as connection:
                available = connection.scalar(text("SELECT to_regclass('ops.etl_checkpoints')"))
                if available is None:
                    raise WorkerUnavailable(
                        "M9-A1 checkpoint table ops.etl_checkpoints is unavailable; apply migration d4f82c9a17b3 before starting automation"
                    )
                revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
                if revision != "d4f82c9a17b3":
                    raise WorkerUnavailable(
                        "Database schema is not at the verified M9-A1 revision d4f82c9a17b3"
                    )
        except WorkerUnavailable:
            raise
        except Exception as exc:
            raise WorkerUnavailable("PostgreSQL schema preflight failed") from exc

    def incomplete_runs(self) -> Iterator[UUID]:
        """Page durable work without retaining all historical runs in memory."""
        cursor = None
        while True:
            statement = select(
                tables.ingestion_runs.c.ingestion_run_id,
                tables.ingestion_runs.c.received_at,
            ).where(
                tables.ingestion_runs.c.source_type == "folder",
                tables.ingestion_runs.c.completed_at.is_(None),
                tables.ingestion_runs.c.status.in_((
                    "RECEIVED", "VALIDATING", "TRANSFORMING", "LOADING",
                    "ANALYTICS_READY", "AI_PENDING",
                )),
            )
            if cursor is not None:
                statement = statement.where(tuple_(
                    tables.ingestion_runs.c.received_at,
                    tables.ingestion_runs.c.ingestion_run_id,
                ) > cursor)
            statement = statement.order_by(
                tables.ingestion_runs.c.received_at,
                tables.ingestion_runs.c.ingestion_run_id,
            ).limit(64)
            with self.engine.connect() as connection:
                page = connection.execute(statement).all()
            if not page:
                return
            for row in page:
                yield row.ingestion_run_id
            cursor = (page[-1].received_at, page[-1].ingestion_run_id)

    def has_loaded_runs(self) -> bool:
        with self.engine.connect() as connection:
            return connection.scalar(select(tables.ingestion_runs.c.ingestion_run_id)
                                     .where(tables.ingestion_runs.c.status.in_(
                                         ("ANALYTICS_READY", "AI_PENDING", "COMPLETED")))
                                     .limit(1)) is not None

    def transition(self, run_id: UUID, expected: str, new: str) -> bool:
        if (expected, new) not in {
            ("ANALYTICS_READY", "AI_PENDING"),
            ("ANALYTICS_READY", "COMPLETED"),
            ("AI_PENDING", "COMPLETED"),
        }:
            raise ValueError("invalid orchestration run transition")
        values = {"status": new}
        if new == "COMPLETED":
            values["completed_at"] = func.now()
        with self.engine.begin() as connection:
            changed = connection.execute(tables.ingestion_runs.update().where(
                tables.ingestion_runs.c.ingestion_run_id == run_id,
                tables.ingestion_runs.c.source_type == "folder",
                tables.ingestion_runs.c.status == expected,
            ).values(**values))
        return changed.rowcount == 1

    def state(self, run_id: UUID) -> dict | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(
                    tables.ingestion_runs.c.status,
                    tables.ingestion_runs.c.file_id,
                    tables.ingestion_runs.c.source_type,
                    tables.etl_checkpoints.c.batch_status,
                    select(func.count()).select_from(tables.data_quality_events)
                    .where(tables.data_quality_events.c.ingestion_run_id == run_id)
                    .scalar_subquery().label("dq_count"),
                    select(func.count()).select_from(tables.quarantined_records)
                    .where(tables.quarantined_records.c.ingestion_run_id == run_id)
                    .scalar_subquery().label("quarantine_count"),
                )
                .outerjoin(tables.etl_checkpoints,
                           tables.etl_checkpoints.c.ingestion_run_id == tables.ingestion_runs.c.ingestion_run_id)
                .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
            ).mappings().one_or_none()
        return dict(row) if row else None

    def reset_interrupted_validation(self, run_id: UUID) -> bool:
        """Retry only when M4 left no durable evidence of a completed attempt."""
        with self.engine.begin() as connection:
            run = connection.execute(
                select(tables.ingestion_runs.c.status)
                .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
                .with_for_update()
            ).one_or_none()
            if run is None or run.status != "VALIDATING":
                return False
            checkpoint = connection.scalar(
                select(tables.etl_checkpoints.c.ingestion_run_id)
                .where(tables.etl_checkpoints.c.ingestion_run_id == run_id)
            )
            dq = connection.scalar(select(func.count()).select_from(tables.data_quality_events)
                                   .where(tables.data_quality_events.c.ingestion_run_id == run_id))
            quarantine = connection.scalar(select(func.count()).select_from(tables.quarantined_records)
                                           .where(tables.quarantined_records.c.ingestion_run_id == run_id))
            if checkpoint is not None or dq or quarantine:
                return False
            connection.execute(tables.ingestion_runs.update()
                               .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
                               .values(status="RECEIVED"))
            return True


class OrchestrationService:
    """One run at a time; all M4/M5 persistence stays in the existing services."""

    def __init__(self, engine: Engine, settings: Settings,
                 repository: OrchestrationRepository | None = None,
                 ownership_check: Callable[[], None] | None = None) -> None:
        self.repository = repository or OrchestrationRepository(engine)
        self.etl = ETLPipeline(settings, ETLRepository(engine))
        self.loader = DataLoader(engine)
        self.kpis = KPIService(engine)
        self.ai = AIInsightService(engine, settings=settings)
        self.ai_repository = AIInsightRepository(engine)
        self.automatic_ai_generation = settings.automatic_ai_generation
        self.ownership_check = ownership_check or (lambda: None)

    def process_run(self, run_id: UUID) -> str:
        state = self.repository.state(run_id)
        if state is None or state["source_type"] != "folder":
            raise ManualRecoveryRequired("RUN_NOT_FOUND_OR_NOT_FOLDER")
        status = state["status"]
        if status == "ANALYTICS_READY":
            self.ownership_check()
            self.kpis.get_manufacturing_kpis()
            return self._finish_loaded_run(run_id, status)
        if status == "AI_PENDING":
            return self._finish_loaded_run(run_id, status)
        if status == "COMPLETED":
            return "already_completed"
        if status in {"DUPLICATE", "REJECTED"}:
            return "skipped"
        if status == "VALIDATING":
            if state["file_id"] is None:
                raise ManualRecoveryRequired("ARCHIVE_NOT_REGISTERED")
            # Verify the immutable M3 archive before resetting an interrupted M4 attempt.
            self._verify_archive(run_id)
            if not self.repository.reset_interrupted_validation(run_id):
                raise ManualRecoveryRequired("VALIDATION_EVIDENCE_INCONSISTENT")
            status = "RECEIVED"
            state = self.repository.state(run_id)
        if status == "RECEIVED":
            if state["file_id"] is None:
                raise ManualRecoveryRequired("ARCHIVE_NOT_REGISTERED")
            if state["batch_status"] is not None or state["dq_count"] or state["quarantine_count"]:
                raise ManualRecoveryRequired("UNEXPECTED_M4_EVIDENCE")
            self._verify_archive(run_id)
            result = self.etl.run(run_id)
            # Detect an archive change during normal M4 before handing rows to M5.
            self._verify_archive(run_id)
        elif status == "TRANSFORMING":
            # M9-A1 verifies archive, code/settings, accepted rows, counts and DQ.
            try:
                result = self.etl.reconstruct(run_id)
            except ETLRecoveryError as exc:
                raise ManualRecoveryRequired(exc.code) from exc
        else:
            raise ManualRecoveryRequired("RUN_STATE_UNSAFE_" + status)
        if result.batch_status == BatchStatus.REJECTED:
            return "rejected"
        self.ownership_check()
        load_result = self.loader.load(result)
        if load_result.status != "ANALYTICS_READY" or not load_result.reconciliation_passed:
            raise ManualRecoveryRequired("M5_RECONCILIATION_INVALID")
        self.ownership_check()
        # M6 remains the only authority for KPI calculations.
        self.kpis.get_manufacturing_kpis()
        return self._finish_loaded_run(run_id, "ANALYTICS_READY")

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

    def _verify_archive(self, run_id: UUID) -> None:
        try:
            etl_input = self.etl.repository.load_input(run_id)
            archive = self.etl._resolve_archive_path(etl_input.archived_path)
            self.etl._verify_archive(archive, etl_input)
        except (ETLRecoveryError, ETLTechnicalError) as exc:
            raise ManualRecoveryRequired(exc.code) from exc


class PipelineWorker:
    """Bounded notification queue plus durable PostgreSQL recovery sweep."""

    def __init__(self, engine: Engine, settings: Settings, *, queue_size: int = 64,
                 sweep_seconds: float = 30.0,
                 service: OrchestrationService | None = None) -> None:
        self.engine = engine
        self.service = service or OrchestrationService(engine, settings)
        self.service.ownership_check = self._assert_lock
        self.queue: Queue[UUID] = Queue(maxsize=queue_size)
        self.sweep_seconds = sweep_seconds
        self._stop = Event()
        self._thread: Thread | None = None
        self._lock_connection: Connection | None = None
        self._lock_pid: int | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.service.repository.preflight()
        connection = None
        try:
            connection = self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            locked = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _WORKER_LOCK})
            if not locked:
                connection.close()
                raise WorkerUnavailable("Another M9-A2 worker owns the PostgreSQL advisory lock")
            self._lock_pid = connection.scalar(text("SELECT pg_backend_pid()"))
            self._lock_connection = connection
        except WorkerUnavailable:
            raise
        except Exception as exc:
            if connection is not None:
                connection.close()
            raise WorkerUnavailable("Unable to acquire PostgreSQL worker lock") from exc
        self._stop.clear()
        self._thread = Thread(target=self._work, name="pipeline-orchestration", daemon=False)
        self._thread.start()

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

    def _assert_lock(self) -> None:
        try:
            if self._lock_connection is None or self._lock_connection.scalar(text("SELECT pg_backend_pid()")) != self._lock_pid:
                raise WorkerUnavailable("PostgreSQL worker lock session was lost")
            owned = self._lock_connection.scalar(text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = pg_backend_pid() "
                "AND locktype = 'advisory' AND granted AND classid = 0 "
                "AND objid = :key AND objsubid = 1)"
            ), {"key": _WORKER_LOCK})
            if not owned:
                raise WorkerUnavailable("PostgreSQL worker lock session was lost")
        except Exception as exc:
            raise WorkerUnavailable("PostgreSQL worker lock session was lost") from exc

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
            if self._lock_connection is not None:
                try:
                    self._lock_connection.scalar(text("SELECT pg_advisory_unlock(:key)"), {"key": _WORKER_LOCK})
                except Exception:
                    pass
                self._lock_connection.close()
                self._lock_connection = None
