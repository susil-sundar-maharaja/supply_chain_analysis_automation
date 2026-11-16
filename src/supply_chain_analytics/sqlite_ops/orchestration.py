"""SQLite watcher automation using bounded M4/M5 and the existing M9 AI policy."""
from __future__ import annotations

from collections.abc import Iterator
from threading import Event, Thread
from queue import Queue
from uuid import UUID
from typing import TYPE_CHECKING

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import BatchStatus
from supply_chain_analytics.orchestration.core import (
    OrchestrationServiceCore, PipelineWorkerCore, ManualRecoveryRequired,
)
from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
from supply_chain_analytics.sqlite_ops.ai_service import SQLiteAIInsightService
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, now

if TYPE_CHECKING:
    from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker


class SQLiteOrchestrationRepository:
    def __init__(self, store: SQLiteOperationalStore) -> None:
        self.store = store

    def incomplete_runs(self) -> Iterator[UUID]:
        cursor = ('', '')
        while True:
            with self.store.transaction() as db:
                rows = db.execute("""SELECT ingestion_run_id,received_at FROM ingestion_runs
                    WHERE source_type='folder' AND completed_at IS NULL
                    AND status IN ('RECEIVED','VALIDATING','TRANSFORMING','LOADING','ANALYTICS_READY','AI_PENDING')
                    AND (received_at,ingestion_run_id)>(?,?)
                    ORDER BY received_at,ingestion_run_id LIMIT 64""", cursor).fetchall()
            if not rows:
                return
            for row in rows:
                yield UUID(row['ingestion_run_id'])
            cursor = (rows[-1]['received_at'], rows[-1]['ingestion_run_id'])

    def has_loaded_runs(self) -> bool:
        with self.store.transaction() as db:
            return db.execute("SELECT 1 FROM ingestion_runs WHERE status IN ('ANALYTICS_READY','AI_PENDING','COMPLETED') LIMIT 1").fetchone() is not None

    def transition(self, run_id: UUID, expected: str, new: str) -> bool:
        if (expected, new) not in {('ANALYTICS_READY','AI_PENDING'), ('ANALYTICS_READY','COMPLETED'), ('AI_PENDING','COMPLETED')}:
            raise ValueError('Invalid orchestration transition')
        with self.store.transaction(write=True) as db:
            return db.execute("UPDATE ingestion_runs SET status=?,completed_at=? WHERE ingestion_run_id=? AND source_type='folder' AND status=?",
                (new, now() if new == 'COMPLETED' else None, str(run_id), expected)).rowcount == 1


class SQLiteOrchestrationService(OrchestrationServiceCore):
    """Reuse M9's guarded optional AI completion without a PostgreSQL engine."""
    def __init__(self, worker: SQLiteWorker, settings: Settings, *, provider=None) -> None:
        self.worker = worker
        self.repository = SQLiteOrchestrationRepository(worker.store)
        self.kpis = SQLiteKPIService(worker.store)
        self.ai = SQLiteAIInsightService(worker.store, settings=settings, provider=provider)
        self.ai_repository = SQLiteAIInsightRepository(worker.store)
        self.automatic_ai_generation = settings.automatic_ai_generation
        self.ownership_check = worker.lease.assert_owned

    def process_run(self, run_id: UUID) -> str:
        self.ownership_check()
        with self.worker.store.transaction() as db:
            row = db.execute('SELECT source_type,status FROM ingestion_runs WHERE ingestion_run_id=?', (str(run_id),)).fetchone()
        if row is None or row['source_type'] != 'folder':
            raise ManualRecoveryRequired('RUN_NOT_FOUND_OR_NOT_FOLDER')
        status = row['status']
        if status == 'COMPLETED':
            return 'already_completed'
        if status in {'DUPLICATE','REJECTED'}:
            return 'skipped'
        if status not in {'ANALYTICS_READY','AI_PENDING'}:
            result = self.worker.process(run_id)
            if result.batch_status == BatchStatus.REJECTED:
                return 'rejected'
            status = 'ANALYTICS_READY'
        self.kpis.get_executive_kpis()
        return self._finish_loaded_run(run_id, status)


class SQLitePipelineWorker(PipelineWorkerCore):
    """Reuse bounded M9 queue/sweeps; kernel lease replaces advisory session lock.

    Acquire synchronously before intake starts. Release only after the worker
    thread and ingestion have stopped. All intake transactions share this lease.
    """
    def __init__(self, store: SQLiteOperationalStore, settings: Settings, *, queue_size=64, sweep_seconds=30.0, provider=None) -> None:
        # Protected ETL/checkpoint imports remain in the backend until P0-D2-3.
        from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, LeasedStore

        self.owner = SQLiteWorker(store, settings)
        self.settings, self.provider = settings, provider
        self.store = LeasedStore(store.path, store.root, store.scratch_root, 'WAL', 250, self.owner.lease)
        self.queue = Queue(maxsize=queue_size)
        self.sweep_seconds = sweep_seconds
        self._stop = Event()
        self._thread = None
        self._entered = False

    def start(self) -> None:
        if self.is_alive:
            return
        if self._entered:
            raise RuntimeError('Stop the failed SQLite worker before restarting')
        try:
            self.owner.__enter__()
            self._entered = True
            self.service = SQLiteOrchestrationService(self.owner, self.settings, provider=self.provider)
            self._stop.clear()
            self._thread = Thread(target=self._work, name='sqlite-orchestration', daemon=False)
            self._thread.start()
        except BaseException:
            if self._entered:
                self.owner.__exit__(None, None, None)
                self._entered = False
            raise

    def _assert_lock(self) -> None:
        self.owner.lease.assert_owned()

    def stop(self) -> None:
        try:
            super().stop()
        finally:
            if self._entered:
                self.owner.__exit__(None, None, None)
                self._entered = False
