"""Long-running watched-folder adapter for the reusable ingestion service."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from queue import Full, Queue
import signal
from threading import Event, Lock, Thread
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver
from watchdog.observers.polling import PollingObserver

from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.ingestion.errors import IngestionError
from supply_chain_analytics.ingestion.repository import IngestionRepository
from supply_chain_analytics.ingestion.service import IngestionService
from supply_chain_analytics.orchestration.worker import PipelineWorker, WorkerUnavailable
from supply_chain_analytics.utils.logging_config import configure_logging


LOGGER = logging.getLogger(__name__)
_STOP = object()


class CandidateEventHandler(FileSystemEventHandler):
    """Translate filesystem notifications into queue requests only."""

    def __init__(self, enqueue: Any) -> None:
        self.enqueue = enqueue

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.enqueue(Path(event.src_path))

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.enqueue(Path(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.enqueue(Path(event.dest_path))


class FolderWatcher:
    """Bounded, path-deduplicating, single-worker folder watcher."""

    def __init__(
        self,
        settings: Settings,
        service: IngestionService,
        *,
        observer: BaseObserver | None = None,
        queue_size: int = 1024,
        pipeline_worker: PipelineWorker | None = None,
    ) -> None:
        self.settings = settings
        self.service = service
        self.pipeline_worker = pipeline_worker
        self.observer = observer or create_observer(settings)
        self.queue: Queue[Path | object] = Queue(maxsize=queue_size)
        self._active_paths: set[str] = set()
        self._active_lock = Lock()
        self._worker = Thread(target=self._work, name="folder-ingestion", daemon=False)
        self._started = False

    def enqueue(self, path: Path) -> bool:
        key = os.path.normcase(str(Path(path).resolve(strict=False)))
        with self._active_lock:
            if key in self._active_paths:
                return False
            self._active_paths.add(key)
        try:
            self.queue.put_nowait(Path(path))
            return True
        except Full:
            with self._active_lock:
                self._active_paths.discard(key)
            LOGGER.error(
                "stage=enqueue source=folder filename=%s outcome=failed "
                "failure_code=QUEUE_FULL",
                Path(path).name,
                extra={"run_id": "-"},
            )
            return False

    def start(self) -> None:
        if self._started:
            return
        self.service.ensure_directories()
        if self.pipeline_worker is not None:
            self.pipeline_worker.start()
        try:
            handler = CandidateEventHandler(self.enqueue)
            self.observer.schedule(
                handler, str(self.settings.input_folder), recursive=False
            )
            self._worker.start()
            self.observer.start()
            self._started = True

            for candidate in self.service.recovery_candidates():
                self.enqueue(candidate)
            for candidate in self.settings.input_folder.iterdir():
                if candidate.is_file() or candidate.is_symlink():
                    self.enqueue(candidate)
        except Exception:
            if self._started:
                self.stop()
            else:
                if self._worker.is_alive():
                    self.queue.put(_STOP)
                    self._worker.join()
                if self.pipeline_worker is not None:
                    self.pipeline_worker.stop()
            raise

    def stop(self) -> None:
        if not self._started:
            return
        self.observer.stop()
        self.observer.join()
        self.queue.put(_STOP)
        self._worker.join()
        if self.pipeline_worker is not None:
            self.pipeline_worker.stop()
        self._started = False

    def _work(self) -> None:
        while True:
            item = self.queue.get()
            try:
                if item is _STOP:
                    return
                path = Path(item)
                try:
                    result = self.service.process(path)
                    if (self.pipeline_worker is not None
                            and result is not None
                            and result.ready_for_future_etl
                            and result.run_id is not None):
                        self.pipeline_worker.enqueue(result.run_id)
                except IngestionError as exc:
                    LOGGER.error(
                        "stage=processing source=folder filename=%s outcome=failed "
                        "failure_code=%s message=%s",
                        path.name,
                        exc.code,
                        exc.safe_message,
                        extra={"run_id": "-"},
                    )
                except Exception:
                    LOGGER.error(
                        "stage=processing source=folder filename=%s outcome=failed "
                        "failure_code=UNEXPECTED_ERROR",
                        path.name,
                        extra={"run_id": "-"},
                    )
            finally:
                if item is not _STOP:
                    key = os.path.normcase(
                        str(Path(item).resolve(strict=False))
                    )
                    with self._active_lock:
                        self._active_paths.discard(key)
                self.queue.task_done()


def create_observer(settings: Settings) -> BaseObserver:
    if settings.folder_watcher_use_polling:
        return PollingObserver(
            timeout=settings.folder_watcher_poll_interval_seconds
        )
    return Observer()


def create_watcher(settings: Settings) -> tuple[FolderWatcher, Any]:
    """Build one selected backend; never initialize storage or fall back."""
    if settings.application_backend == "sqlite":
        if settings.sqlite_journal_mode != "WAL":
            raise ValueError("SQLite automation requires WAL journal policy")
        from supply_chain_analytics.sqlite_ops.configuration import configured_store
        from supply_chain_analytics.sqlite_ops.orchestration import SQLitePipelineWorker
        from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
        from supply_chain_analytics.sqlite_ops.intake import SQLiteIngestionService
        worker = SQLitePipelineWorker(configured_store(settings), settings)
        return FolderWatcher(settings,
            SQLiteIngestionService(settings, SQLiteIngestionRepository(worker.store)),
            pipeline_worker=worker), None
    engine = create_database_engine(settings)
    return FolderWatcher(settings, IngestionService(settings, IngestionRepository(engine)),
        pipeline_worker=PipelineWorker(engine, settings)), engine


def _run() -> int:
    settings = get_settings()
    configure_logging(settings)
    watcher, engine = create_watcher(settings)
    stop_requested = Event()

    def request_stop(_signum: int, _frame: Any) -> None:
        stop_requested.set()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    try:
        watcher.start()
        LOGGER.info(
            "stage=watcher source=folder outcome=started",
            extra={"run_id": "-"},
        )
        while not stop_requested.wait(0.5):
            if watcher.pipeline_worker is not None and not watcher.pipeline_worker.is_alive:
                raise WorkerUnavailable("M9-A2 worker stopped; ingestion watcher is shutting down")
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        if engine is not None:
            engine.dispose()
        LOGGER.info(
            "stage=watcher source=folder outcome=stopped",
            extra={"run_id": "-"},
        )
    return 0


def main() -> int:
    """Report safe startup errors without silently creating storage."""
    import sqlite3
    import sys
    from pydantic import ValidationError
    from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
    from supply_chain_analytics.etl.models import ETLTechnicalError
    from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError
    from supply_chain_analytics.sqlite_ops.configuration import startup_error_message
    try:
        return _run()
    except (SQLiteStorageError, WorkerOwnershipError, ETLTechnicalError,
            sqlite3.DatabaseError, ValidationError, ValueError) as error:
        print(startup_error_message(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
