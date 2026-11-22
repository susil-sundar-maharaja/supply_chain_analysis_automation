"""S11: folder watcher integration for quotes (DESIGN 5, option C3; watcher last).

Quote files are routed by inbox, processed on the existing ingestion thread, never
enqueued to the shipment pipeline; startup and periodic sweeps re-apply RECEIVED runs
and rescan the quote inbox; a quote failure never stops shipment intake.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.ingestion import folder_watcher
from supply_chain_analytics.ingestion.folder_watcher import FolderWatcher
from supply_chain_analytics.quotes.intake import QuoteIntakeService
from supply_chain_analytics.quotes.repository import QuoteRepository

from tests.quotes.conftest import build_xlsx
from tests.quotes.quote_support import TODAY, make_quote_env


class RecordingObserver:
    def __init__(self):
        self.scheduled = []
        self.started = self.stopped = False

    def schedule(self, handler, path, recursive):
        self.scheduled.append((path, recursive))

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def join(self):
        pass


class ShipmentService:
    def __init__(self, settings):
        self.settings = settings
        self.processed = []

    def ensure_directories(self):
        self.settings.input_folder.mkdir(mode=0o700, exist_ok=True)

    def recovery_candidates(self):
        return []

    def process(self, path):
        self.processed.append(Path(path).name)
        return SimpleNamespace(run_id=uuid4(), ready_for_future_etl=True)


class QuoteService:
    def __init__(self, settings, *, fail=False, unsafe=False):
        self.settings, self.fail, self.unsafe = settings, fail, unsafe
        self.processed, self.sweeps = [], 0

    def ensure_directories(self):
        if self.unsafe:
            raise ETLTechnicalError("SCRATCH_PARENT_ACL", "parent is group writable")
        self.settings.quote_input_folder.mkdir(mode=0o700, exist_ok=True)

    def apply_pending(self):
        self.sweeps += 1
        if self.fail:
            raise RuntimeError("quote database defect")
        return []

    def process_and_apply(self, path):
        self.processed.append(Path(path).name)
        if self.fail:
            raise RuntimeError("quote defect")
        return SimpleNamespace(status="APPLIED", receipt=SimpleNamespace(run_id=uuid4(), ready_for_future_etl=True))


class Pipeline:
    def __init__(self):
        self.received = []

    def start(self):
        pass

    def stop(self):
        pass

    def enqueue(self, run_id):
        self.received.append(run_id)
        return True


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value


@pytest.fixture
def settings(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / "quotes").mkdir(mode=0o700)
    from supply_chain_analytics.config.settings import Settings
    return Settings(_env_file=None, input_folder=tmp_path / "inbox", archive_folder=tmp_path / "archive",
                    rejected_folder=tmp_path / "rejected", log_folder=tmp_path / "logs",
                    quote_input_folder=tmp_path / "quotes" / "inbox",
                    quote_archive_folder=tmp_path / "quotes" / "archive",
                    quote_rejected_folder=tmp_path / "quotes" / "rejected")


def build(settings, quote_service, *, clock=None, observer=None):
    shipments, pipeline = ShipmentService(settings), Pipeline()
    watcher = FolderWatcher(settings, shipments, observer=observer or RecordingObserver(),
                            pipeline_worker=pipeline, quote_service=quote_service,
                            quote_sweep_seconds=30.0, clock=clock or Clock())
    return watcher, shipments, pipeline


def test_quote_inbox_is_watched_and_routed_without_pipeline_enqueue(settings):
    quotes = QuoteService(settings)
    observer = RecordingObserver()
    watcher, shipments, pipeline = build(settings, quotes, observer=observer)
    watcher.start()
    try:
        watcher.enqueue(settings.quote_input_folder / "CAR001.xlsx")
        watcher.enqueue(settings.input_folder / "orders.csv")
        watcher.queue.join()
    finally:
        watcher.stop()
    assert sorted(observer.scheduled) == sorted([(str(settings.input_folder), False),
                                                 (str(settings.quote_input_folder), False)])
    assert quotes.processed == ["CAR001.xlsx"] and shipments.processed == ["orders.csv"]
    assert len(pipeline.received) == 1  # only the shipment run


def test_startup_sweep_applies_pending_and_scans_existing_quote_files(settings):
    settings.quote_input_folder.mkdir(mode=0o700)
    (settings.quote_input_folder / "waiting.xlsx").write_bytes(b"x")
    quotes = QuoteService(settings)
    watcher, _shipments, pipeline = build(settings, quotes)
    watcher.start()
    try:
        watcher.queue.join()
    finally:
        watcher.stop()
    assert quotes.sweeps == 1 and quotes.processed == ["waiting.xlsx"] and pipeline.received == []


def test_periodic_sweep_runs_every_quote_sweep_seconds(settings):
    clock = Clock()
    quotes = QuoteService(settings)
    watcher, _s, _p = build(settings, quotes, clock=clock)
    watcher.start()
    try:
        watcher.queue.join()
        clock.value += 10
        watcher.tick()
        watcher.queue.join()
        assert quotes.sweeps == 1
        clock.value += 21
        watcher.tick()
        watcher.queue.join()
        assert quotes.sweeps == 2
    finally:
        watcher.stop()


def test_quote_failures_never_stop_shipment_intake(settings, caplog):
    quotes = QuoteService(settings, fail=True)
    watcher, shipments, pipeline = build(settings, quotes)
    with caplog.at_level(logging.ERROR, logger=folder_watcher.__name__):
        watcher.start()
        try:
            watcher.enqueue(settings.quote_input_folder / "bad.xlsx")
            watcher.queue.join()
            watcher.enqueue(settings.input_folder / "orders.csv")
            watcher.queue.join()
            assert watcher._worker.is_alive()
        finally:
            watcher.stop()
    assert shipments.processed == ["orders.csv"] and len(pipeline.received) == 1
    assert any("stage=quote" in r.getMessage() for r in caplog.records)


def test_unsafe_quote_folders_disable_quotes_but_shipments_still_start(settings, caplog):
    quotes = QuoteService(settings, unsafe=True)
    observer = RecordingObserver()
    watcher, shipments, _p = build(settings, quotes, observer=observer)
    with caplog.at_level(logging.ERROR, logger=folder_watcher.__name__):
        watcher.start()
        try:
            watcher.enqueue(settings.input_folder / "orders.csv")
            watcher.queue.join()
        finally:
            watcher.stop()
    assert observer.scheduled == [(str(settings.input_folder), False)]
    assert shipments.processed == ["orders.csv"] and quotes.sweeps == 0
    assert any("stage=quote" in r.getMessage() and "disabled" in r.getMessage() for r in caplog.records)


def test_symlink_in_quote_inbox_is_routed_to_quotes_not_to_shipments(settings, tmp_path):
    quotes = QuoteService(settings)
    watcher, shipments, _p = build(settings, quotes)
    watcher.start()
    try:
        watcher.queue.join()  # let the startup sweep finish so it cannot also pick up the link
        outside = tmp_path / "elsewhere.xlsx"
        outside.write_bytes(b"x")
        link = settings.quote_input_folder / "link.xlsx"
        link.symlink_to(outside)
        watcher.enqueue(link)
        watcher.queue.join()
    finally:
        watcher.stop()
    assert quotes.processed == ["link.xlsx"] and shipments.processed == []


def test_real_quote_service_applies_a_dropped_workbook_on_the_watcher_thread(tmp_path):
    from tests.quotes.quote_support import load_shipments
    env = make_quote_env(tmp_path)
    load_shipments(env)
    service = QuoteIntakeService(env.settings, QuoteRepository(env.store), today=lambda: TODAY)
    watcher, shipments, pipeline = build(env.settings, service)
    watcher.start()
    try:
        path = env.settings.quote_input_folder / "CAR901.xlsx"
        path.write_bytes(build_xlsx([["CAR901", None, "Pune", "Mumbai", 14, 0, None, "2026-09-05"]]))
        watcher.enqueue(path)
        watcher.queue.join()
    finally:
        watcher.stop()
    with env.store.transaction() as db:
        assert [tuple(r) for r in db.execute("SELECT status FROM quote_intake_runs")] == [("APPLIED",)]
        assert db.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 1  # the shipment fixture only
    assert pipeline.received == [] and shipments.processed == []


def test_create_watcher_wires_a_quote_service_sharing_the_worker_lease(tmp_path):
    root, scratch = tmp_path / "permanent", tmp_path / "scratch"
    env = make_quote_env(tmp_path, sqlite_path=root / "business.sqlite", sqlite_root=root,
                         sqlite_scratch_root=scratch, sqlite_journal_mode="WAL")
    watcher, engine = folder_watcher.create_watcher(env.settings)
    quote_service = watcher.quote_service
    assert engine is None and isinstance(quote_service, QuoteIntakeService)
    assert quote_service.settings.input_folder == env.settings.quote_input_folder
    store = quote_service.quote_repository.store
    assert store.lease is watcher.pipeline_worker.owner.lease and store.busy_timeout_ms == 5000
    assert store.journal_mode == "WAL" and store.path == env.settings.sqlite_path


def test_periodic_sweep_first_releases_pending_sample_quotes(settings, monkeypatch):
    # DEMO-M2: sample quotations wait for loaded carriers; the 30 s sweep releases them, then sweeps.
    calls = []
    monkeypatch.setattr(folder_watcher, "seed_pending_quotes", lambda s: calls.append(s) or False)
    clock = Clock()
    quotes = QuoteService(settings)
    watcher, _s, _p = build(settings, quotes, clock=clock)
    watcher.start()
    try:
        watcher.queue.join()
        clock.value += 31
        watcher.tick()
        watcher.queue.join()
        assert calls == [settings] and quotes.sweeps == 2
    finally:
        watcher.stop()


def test_pending_sample_quote_failure_never_stops_the_sweep(settings, monkeypatch, caplog):
    def boom(_settings):
        raise OSError("disk")
    monkeypatch.setattr(folder_watcher, "seed_pending_quotes", boom)
    clock = Clock()
    quotes = QuoteService(settings)
    watcher, _s, _p = build(settings, quotes, clock=clock)
    watcher.start()
    try:
        watcher.queue.join()
        clock.value += 31
        watcher.tick()
        watcher.queue.join()
        assert quotes.sweeps == 2
    finally:
        watcher.stop()
