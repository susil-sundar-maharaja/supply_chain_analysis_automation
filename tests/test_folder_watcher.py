from __future__ import annotations

from pathlib import Path
from threading import Event
from typing import Any
from types import SimpleNamespace
from uuid import uuid4

from watchdog.events import FileCreatedEvent, FileModifiedEvent, FileMovedEvent
from watchdog.observers.polling import PollingObserver
import sys
import pytest
if sys.platform == "win32":
    from watchdog.observers.read_directory_changes import WindowsApiObserver

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ingestion.folder_watcher import (
    CandidateEventHandler,
    FolderWatcher,
    create_observer,
)


class FakeObserver:
    def __init__(self) -> None:
        self.scheduled: tuple[Any, str, bool] | None = None
        self.started = False
        self.stopped = False
        self.joined = False

    def schedule(self, handler: Any, path: str, recursive: bool) -> None:
        self.scheduled = (handler, path, recursive)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def join(self) -> None:
        self.joined = True


class FakeService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.processed: list[Path] = []
        self.processed_event = Event()

    def ensure_directories(self) -> None:
        self.settings.input_folder.mkdir(parents=True, exist_ok=True)

    def recovery_candidates(self) -> list[Path]:
        return []

    def process(self, path: Path) -> None:
        self.processed.append(path)
        self.processed_event.set()


class FakePipelineWorker:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.received = []

    def start(self) -> None:
        self.started = True

    def enqueue(self, run_id) -> bool:
        self.received.append(run_id)
        return True

    def stop(self) -> None:
        self.stopped = True


def settings_for(tmp_path: Path, *, polling: bool = False) -> Settings:
    return Settings(
        _env_file=None,
        input_folder=tmp_path / "inbox",
        archive_folder=tmp_path / "archive",
        rejected_folder=tmp_path / "rejected",
        log_folder=tmp_path / "logs",
        folder_watcher_use_polling=polling,
    )


def test_handler_only_enqueues_created_modified_and_moved(tmp_path: Path) -> None:
    seen: list[Path] = []
    handler = CandidateEventHandler(seen.append)
    handler.on_created(FileCreatedEvent(str(tmp_path / "one.csv")))
    handler.on_modified(FileModifiedEvent(str(tmp_path / "two.csv")))
    handler.on_moved(
        FileMovedEvent(str(tmp_path / "old.tmp"), str(tmp_path / "three.csv"))
    )
    assert [path.name for path in seen] == ["one.csv", "two.csv", "three.csv"]


def test_repeated_events_are_deduplicated_while_queued(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    service = FakeService(settings)
    watcher = FolderWatcher(settings, service, observer=FakeObserver())
    candidate = settings.input_folder / "orders.csv"
    assert watcher.enqueue(candidate)
    assert not watcher.enqueue(candidate)


def test_startup_scan_uses_same_queue_and_clean_stop(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    settings.input_folder.mkdir()
    candidate = settings.input_folder / "existing.csv"
    candidate.write_text("a,b\n", encoding="utf-8")
    service = FakeService(settings)
    observer = FakeObserver()
    watcher = FolderWatcher(settings, service, observer=observer)
    watcher.start()
    assert service.processed_event.wait(2)
    watcher.stop()
    assert service.processed == [candidate]
    assert observer.scheduled is not None and observer.scheduled[2] is False
    assert observer.started and observer.stopped and observer.joined
    assert not watcher._worker.is_alive()


def test_polling_observer_selection(tmp_path: Path) -> None:
    observer = create_observer(settings_for(tmp_path, polling=True))
    try:
        assert isinstance(observer, PollingObserver)
    finally:
        observer.stop()


def test_only_new_received_run_is_handed_to_pipeline(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    run_id = uuid4()
    service = FakeService(settings)
    results = iter((
        SimpleNamespace(run_id=run_id, ready_for_future_etl=True),
        SimpleNamespace(run_id=uuid4(), ready_for_future_etl=False),
    ))
    service.process = lambda path: next(results)
    pipeline = FakePipelineWorker()
    watcher = FolderWatcher(settings, service, observer=FakeObserver(),
                            pipeline_worker=pipeline)
    watcher.start()
    watcher.enqueue(settings.input_folder / "first.csv")
    watcher.enqueue(settings.input_folder / "duplicate.csv")
    watcher.queue.join()
    watcher.stop()
    assert pipeline.received == [run_id]
    assert pipeline.started and pipeline.stopped


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native observer")
def test_native_windows_observer_is_default(tmp_path: Path) -> None:
    observer = create_observer(settings_for(tmp_path))
    try:
        assert isinstance(observer, WindowsApiObserver)
    finally:
        observer.stop()


def test_run_ensures_database_before_creating_watcher(monkeypatch: pytest.MonkeyPatch) -> None:
    from supply_chain_analytics.ingestion import folder_watcher

    calls: list[str] = []
    settings = SimpleNamespace()
    monkeypatch.setattr(folder_watcher, "get_settings", lambda: settings)
    monkeypatch.setattr(folder_watcher, "configure_logging", lambda s: None)

    def ensure(received: Any) -> bool:
        assert received is settings
        calls.append("ensure")
        return True

    class StopNow(Exception):
        pass

    def create(received: Any) -> Any:
        calls.append("create_watcher")
        raise StopNow

    def seed(received: Any) -> bool:
        assert received is settings
        calls.append("seed")
        return True

    monkeypatch.setattr(folder_watcher, "ensure_configured_database", ensure)
    monkeypatch.setattr(folder_watcher, "seed_sample_data", seed)
    monkeypatch.setattr(folder_watcher, "create_watcher", create)
    with pytest.raises(StopNow):
        folder_watcher._run()
    # DEMO-M2: sample data is copied after the database exists, before any scan starts.
    assert calls == ["ensure", "seed", "create_watcher"]


def test_main_reports_creation_lock_timeout_safely(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from supply_chain_analytics.ingestion import folder_watcher
    from supply_chain_analytics.sqlite_ops.reliability import WorkerOwnershipError

    monkeypatch.setattr(folder_watcher, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(folder_watcher, "configure_logging", lambda s: None)

    def refuse(_settings: Any) -> bool:
        raise WorkerOwnershipError("Another process is creating the SQLite database /secret/path")

    monkeypatch.setattr(folder_watcher, "ensure_configured_database", refuse)
    assert folder_watcher.main() == 2
    assert "/secret/path" not in capsys.readouterr().err
