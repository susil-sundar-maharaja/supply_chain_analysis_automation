"""P0-D2-2 compatibility, import isolation and deterministic worker checks."""

from datetime import date, datetime, timedelta, timezone
import hashlib
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.ai import evidence_core, generation_core
from supply_chain_analytics.ai import persistence_contracts as contracts
from supply_chain_analytics.ai.models import (
    GenerationContractError, GenerationRequestIdentity, GenerationStatus, SafeErrorCode,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.orchestration import core
from supply_chain_analytics.sqlite_ops.ai import record
from supply_chain_analytics.sqlite_ops.ai_service import SQLiteAIInsightService
from supply_chain_analytics.sqlite_ops.orchestration import (
    SQLiteOrchestrationService, SQLitePipelineWorker,
)
from tests.test_ai_foundation import FakeM6


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import socket

    def forbidden(*args, **kwargs):
        raise AssertionError("Separation checks prohibit database and network I/O")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    try:
        import psycopg

        monkeypatch.setattr(psycopg, "connect", forbidden)
        monkeypatch.setattr(psycopg.Connection, "connect", forbidden)
    except ImportError:
        pass
    try:
        from sqlalchemy.engine import Engine

        monkeypatch.setattr(Engine, "connect", forbidden)
        monkeypatch.setattr(Engine, "begin", forbidden)
    except ImportError:
        pass


@pytest.mark.parametrize("module", [
    "ai.evidence_core", "ai.persistence_contracts", "ai.generation_core",
    "orchestration.core", "sqlite_ops.ai", "sqlite_ops.ai_service",
    "sqlite_ops.orchestration",
])
def test_fresh_import_without_postgresql_modules_or_io(module):
    script = '''
import importlib, importlib.abc, socket, sqlite3, sys
sys.path.insert(0, sys.argv[1])
blocked = (
    'sqlalchemy', 'psycopg', 'alembic',
    'supply_chain_analytics.ai.evidence',
    'supply_chain_analytics.ai.repository',
    'supply_chain_analytics.ai.service',
    'supply_chain_analytics.orchestration.worker',
    'supply_chain_analytics.database.connection',
    'supply_chain_analytics.database.tables',
    'supply_chain_analytics.kpi.service',
    'supply_chain_analytics.etl.pipeline',
    'supply_chain_analytics.etl.repository',
    'supply_chain_analytics.etl.batch_checkpoint',
    'supply_chain_analytics.loading.loader',
    'supply_chain_analytics.loading.repository',
)
class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in blocked):
            raise AssertionError('Forbidden import: ' + fullname)
def forbidden(*args, **kwargs):
    raise AssertionError('Import attempted database or network I/O')
socket.socket.connect = socket.socket.connect_ex = forbidden
socket.create_connection = sqlite3.connect = forbidden
sys.meta_path.insert(0, Blocker())
importlib.import_module('supply_chain_analytics.' + sys.argv[2])
assert not any(n == p or n.startswith(p + '.') for n in sys.modules for p in blocked)
'''
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script,
         str(Path(__file__).resolve().parents[1] / "src"), module],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def golden_snapshot():
    filters = AnalyticsFilters(
        start_date=date(2026, 10, 1), end_date=date(2026, 10, 10),
        plant_ids=("P2", "P1"), warehouse_ids=("W1",), carrier_ids=("K1",),
        customer_ids=("C2", "C1"),
    )
    return evidence_core.assemble_evidence(
        UUID(int=1), filters, FakeM6(), (("MISSING_FIELD", "WARNING", 2),),
        captured_at=datetime(2026, 10, 14, tzinfo=timezone.utc),
    )


def test_evidence_bytes_match_pre_extraction_golden():
    # Captured by executing the original assembly against this fixed fixture
    # before extraction; includes domain scopes, trend facts and DQ facts.
    # FINAL-FIX 2026-11-18: re-pinned after AnalyticsFilters gained origin and
    # destination (2b0f02e). Removing those two None keys reproduces the old
    # pins exactly (52f992e3... filter, f0c1a27f... bytes), so nothing else moved.
    snapshot = golden_snapshot()
    assert snapshot.filter_hash == "b27f68fefde7d6191c283f04e35fb3e086658c149310835296205a4a0ce34cda"
    assert snapshot.evidence_hash == "ecd256acca7f4f9a7209aa90c484c9625f5468cbc7bf1e92d766f6b61554289a"
    assert hashlib.sha256(snapshot.canonical_bytes).hexdigest() == "5760be5906fa45326f5ab5c1dcc4297ba846e0c78f94849df85375fd98a207e6"


def test_persistence_decodes_both_backend_rows_identically():
    import json

    snapshot = golden_snapshot()
    identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="test", prompt_version="p1", schema_version="s1",
    )
    instant = snapshot.captured_at
    values = dict(
        generation_id=UUID(int=2), ingestion_run_id=identity.run_id,
        filter_hash=identity.filter_hash, evidence_hash=identity.evidence_hash,
        model_id=identity.model_id, prompt_version=identity.prompt_version,
        schema_version=identity.schema_version, generation_no=1, status="FAILED",
        evidence_snapshot=snapshot.as_dict(), validated_output=None,
        created_at=instant, started_at=instant,
        lease_expires_at=instant + timedelta(seconds=120), finished_at=instant,
        prompt_tokens=11, completion_tokens=7, total_tokens=18,
        safe_error_code="AUTHENTICATION",
    )
    expected = contracts._record(SimpleNamespace(**values))
    sqlite_values = {
        key: str(value) if isinstance(value, UUID) else
        value.isoformat() if isinstance(value, datetime) else value
        for key, value in values.items()
    }
    sqlite_values["evidence_snapshot"] = json.dumps(snapshot.as_dict())
    assert record(sqlite_values) == contracts._record(SimpleNamespace(**values)) == expected
    assert expected.status == GenerationStatus.FAILED
    assert expected.safe_error_code == SafeErrorCode.AUTHENTICATION
    assert expected.token_usage.total_tokens == 18
    assert record(None) is None
    contracts.validate_claim(snapshot, identity)
    with pytest.raises(GenerationContractError, match="identity"):
        contracts.validate_claim(snapshot, GenerationRequestIdentity(
            uuid4(), identity.filter_hash, identity.evidence_hash, "test", "p1", "s1",
        ))
    with pytest.raises(GenerationContractError, match="timezone-aware"):
        contracts._utc_now(datetime(2026, 10, 14))
    # Preserve existing acceptance of aware non-UTC offsets; codecs own UTC encoding.
    offset = instant.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert contracts._utc_now(offset) is offset


def bare_worker():
    item = core.PipelineWorkerCore()
    item._stop = Event()
    item._thread = None
    item.queue = Queue(maxsize=1)
    item.sweep_seconds = 30
    item.service = Mock()
    item.service.repository.has_loaded_runs.return_value = False
    item.service.repository.incomplete_runs.return_value = ()
    item._assert_lock = Mock()
    item._release_lock = Mock()
    return item


def test_bounded_queue_sweep_then_notification_and_cleanup(monkeypatch):
    item = bare_worker()
    swept, notified = uuid4(), uuid4()
    assert item.enqueue(notified)
    assert not item.enqueue(uuid4())
    item.service.repository.incomplete_runs.return_value = (swept,)
    processed = []

    def process(run_id):
        processed.append(run_id)
        if run_id == notified:
            item._stop.set()
        return "completed_ai_skipped"

    item.service.process_run.side_effect = process
    monkeypatch.setattr(core, "monotonic", lambda: 100.0)
    item._work()
    assert processed == [swept, notified]
    assert item.queue.unfinished_tasks == 0
    item._release_lock.assert_called_once_with()


def test_lock_loss_stops_before_next_attempt_and_cleans_up(monkeypatch, caplog):
    item = bare_worker()
    item.service.repository.incomplete_runs.return_value = (uuid4(), uuid4())
    lost = False

    def check():
        if lost:
            raise core.WorkerUnavailable("lost")

    def process(run_id):
        nonlocal lost
        lost = True
        raise RuntimeError("injected processing failure")

    item._assert_lock = check
    item.service.process_run.side_effect = process
    monkeypatch.setattr(core, "monotonic", lambda: 100.0)
    item._work()
    assert item.service.process_run.call_count == 1
    assert "WORKER_UNAVAILABLE" in caplog.text
    item._release_lock.assert_called_once_with()


def test_stop_joins_active_work_before_sqlite_lease_release():
    item = object.__new__(SQLitePipelineWorker)
    item._stop = Event()
    item._entered = True
    finished = Event()
    started = Event()
    item.owner = Mock()

    def work():
        started.set()
        assert item._stop.wait(5)
        finished.set()

    def release(*args):
        assert finished.is_set()
        assert item._thread is None

    item.owner.__exit__ = Mock(side_effect=release)
    item._thread = Thread(target=work)
    item._thread.start()
    try:
        assert started.wait(5)
        assert item.is_alive
    finally:
        item.stop()
    assert finished.is_set() and not item.is_alive and not item._entered
    item.stop()
    item.owner.__exit__.assert_called_once_with(None, None, None)
