"""Long-running watched-folder adapter for the reusable ingestion service."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from queue import Full, Queue
import signal
from threading import Event, Lock, Thread
import time
from typing import Any, TYPE_CHECKING

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver
from watchdog.observers.polling import PollingObserver

from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.ingestion.errors import IngestionError
from supply_chain_analytics.ingestion.sample_seed import seed_pending_quotes, seed_sample_data
from supply_chain_analytics.orchestration.core import WorkerUnavailable
from supply_chain_analytics.sqlite_ops.configuration import ensure_configured_database
from supply_chain_analytics.utils.logging_config import configure_logging

if TYPE_CHECKING:
    from supply_chain_analytics.ingestion.service import IngestionService
    from supply_chain_analytics.sqlite_ops.orchestration import SQLitePipelineWorker


LOGGER = logging.getLogger(__name__)
_STOP = object()
_QUOTE_SWEEP = object()  # re-apply RECEIVED quote runs, then rescan the quote inbox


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
        quote_service: Any | None = None,
        quote_sweep_seconds: float = 30.0,
        clock: Any = time.monotonic,
    ) -> None:
        self.settings = settings
        self.service = service
        self.pipeline_worker = pipeline_worker
        # Optional QUOTE-M2 quotation intake on this same ingestion thread. Quote
        # runs are never handed to the shipment pipeline, and a quote failure is
        # logged without stopping shipment intake.
        self.quote_service = quote_service
        self.quote_sweep_seconds = quote_sweep_seconds
        self._clock = clock
        self._last_quote_sweep: float | None = None
        self._quote_sweep_queued = False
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
            self._start_quotes(handler)
            self._worker.start()
            self.observer.start()
            self._started = True

            for candidate in self.service.recovery_candidates():
                self.enqueue(candidate)
            for candidate in self.settings.input_folder.iterdir():
                if candidate.is_file() or candidate.is_symlink():
                    self.enqueue(candidate)
            if self.quote_service is not None:
                self._last_quote_sweep = self._clock()
                self.request_quote_sweep()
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

    def _start_quotes(self, handler: CandidateEventHandler) -> None:
        """Prepare and watch the quote inbox; on failure disable quotes, never shipments."""
        if self.quote_service is None:
            return
        try:
            self.quote_service.ensure_directories()
            self.observer.schedule(
                handler, str(self.settings.quote_input_folder), recursive=False
            )
        except Exception as exc:
            LOGGER.error(
                "stage=quote source=quote outcome=disabled failure_code=%s "
                "message=quote folders are unavailable or not private; shipment intake continues",
                getattr(exc, "code", "QUOTE_STARTUP_FAILED"),
                extra={"run_id": "-"},
            )
            self.quote_service = None

    def request_quote_sweep(self) -> bool:
        if self.quote_service is None or self._quote_sweep_queued:
            return False
        self._quote_sweep_queued = True
        try:
            self.queue.put_nowait(_QUOTE_SWEEP)
            return True
        except Full:
            self._quote_sweep_queued = False
            return False

    def tick(self) -> None:
        """Called by the main loop; posts a quote sweep every quote_sweep_seconds."""
        if self.quote_service is None or not self._started:
            return
        current = self._clock()
        if self._last_quote_sweep is None or current - self._last_quote_sweep >= self.quote_sweep_seconds:
            self._last_quote_sweep = current
            try:
                # DEMO-M2: sample quotations are released once the shipment load has created the carriers.
                seed_pending_quotes(self.settings)
            except Exception as exc:  # Never let sample data stop real intake.
                LOGGER.warning("stage=sample source=quote outcome=deferred failure_code=%s",
                               type(exc).__name__, extra={"run_id": "-"})
            self.request_quote_sweep()

    def _is_quote_path(self, path: Path) -> bool:
        if self.quote_service is None:
            return False
        # Resolve only the directory: a link in the quote inbox stays a quote candidate
        # (and is rejected there), never a shipment candidate.
        return path.parent.resolve(strict=False) == self.settings.quote_input_folder.resolve(strict=False)

    def _process_quote(self, path: Path) -> None:
        try:
            self.quote_service.process_and_apply(path)
        except Exception as exc:
            LOGGER.error(
                "stage=quote source=quote filename=%s outcome=failed failure_code=%s",
                path.name,
                getattr(exc, "code", "UNEXPECTED_ERROR"),
                extra={"run_id": "-"},
            )

    def _sweep_quotes(self) -> None:
        self._quote_sweep_queued = False
        try:
            self.quote_service.apply_pending()
        except Exception as exc:
            LOGGER.error(
                "stage=quote source=quote outcome=sweep_failed failure_code=%s",
                getattr(exc, "code", "UNEXPECTED_ERROR"),
                extra={"run_id": "-"},
            )
        try:
            candidates = sorted(
                (p for p in self.settings.quote_input_folder.iterdir()
                 if p.is_file() or p.is_symlink()),
                key=lambda p: (p.lstat().st_mtime_ns, p.name),
            )
        except OSError:
            LOGGER.error(
                "stage=quote source=quote outcome=scan_failed failure_code=QUOTE_INBOX_UNREADABLE",
                extra={"run_id": "-"},
            )
            return
        for candidate in candidates:
            self._process_quote(candidate)

    def _work(self) -> None:
        while True:
            item = self.queue.get()
            try:
                if item is _STOP:
                    return
                if item is _QUOTE_SWEEP:
                    if self.quote_service is not None:
                        self._sweep_quotes()
                    continue
                path = Path(item)
                if self._is_quote_path(path):
                    self._process_quote(path)  # never enqueued to the pipeline
                    continue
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
                if item is not _STOP and item is not _QUOTE_SWEEP:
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
    """Build SQLite backend; unsupported backend selection must fail clearly."""
    if settings.application_backend != "sqlite":
        raise ValueError(f"Unsupported backend {settings.application_backend!r}; only 'sqlite' is supported.")
    if settings.sqlite_journal_mode != "WAL":
        raise ValueError("SQLite automation requires WAL journal policy")
    from supply_chain_analytics.sqlite_ops.configuration import configured_store
    from supply_chain_analytics.sqlite_ops.orchestration import SQLitePipelineWorker
    from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
    from supply_chain_analytics.sqlite_ops.intake import SQLiteIngestionService
    from supply_chain_analytics.sqlite_ops.reliability import LeasedStore
    from supply_chain_analytics.quotes.intake import QuoteIntakeService
    from supply_chain_analytics.quotes.repository import QuoteRepository
    worker = SQLitePipelineWorker(configured_store(settings), settings)
    # Quotes share the watcher's lease; apply waits up to 5 s for an M5 writer, else
    # the run stays RECEIVED and the periodic sweep retries it.
    quote_store = LeasedStore(worker.store.path, worker.store.root, worker.store.scratch_root,
                              'WAL', 5000, worker.owner.lease)
    return FolderWatcher(settings,
        SQLiteIngestionService(settings, SQLiteIngestionRepository(worker.store)),
        pipeline_worker=worker,
        quote_service=QuoteIntakeService(settings, QuoteRepository(quote_store))), None


def _run() -> int:
    settings = get_settings()
    configure_logging(settings)
    if ensure_configured_database(settings):
        LOGGER.info("stage=storage source=sqlite outcome=created", extra={"run_id": "-"})
    seed_sample_data(settings)  # DEMO-M2: once, into empty storage, before the first scan.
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
            watcher.tick()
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
    """Report safe startup errors; a new empty database is created only when none exists."""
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
