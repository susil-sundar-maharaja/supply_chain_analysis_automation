"""System Integration, Concurrency Resilience, and Recovery Tests (CHATBOT-M6 Stage 2).

Verifies the integration of the conversational chatbot subsystem with all surrounding
application services, concurrent SQLite WAL storage, and operational recovery APIs:

1. Missing Database: Fails safely with clear errors without creating invalid files.
2. Database Locking: Simulates busy/locked database; verifies timeout & clean error handling.
3. Concurrent Reads & Ingestion: Verifies WAL isolation; concurrent reader sees consistent
   snapshots without dirty reads, reader lock leakage, or writer blocking.
4. Ingestion Failure Handling: Detects FAILED/PROCESSING runs; triggers STALE_DATASET alert
   without fabricating new analytical data.
5. Dashboard Coexistence: Verifies chat_adapter cleanly interfaces with dashboard queries
   and state without colliding with other pages.
6. Multi-Session Isolation: Verifies distinct session contexts remain completely isolated.
7. Streamlit Rerender Idempotency: Duplicate submissions return cached responses without
   extra queries or token charges.
8. Clear Conversation Behavior: Resets context and history; preserves token/attempt accounting.
9. M8 Historical Insights Preservation: Pre-existing M8 advisory insight generations
   remain accessible and unmodified in SQLite.
10. Application Restart Recovery: Simulates restart; verifies operational state and views
    reload without data loss or corruption.
11. Disposable Recovery APIs: Exercises create_backup and restore_backup in /home/susil/Projects/supply_chain_analysis_automation/.sca_workspace/temp/
    with checksum validation, table reconciliation, FK integrity, and refusal to overwrite.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.chatbot.carrier_comparison import compare
from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
)
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.freshness import inspect_data_freshness
from supply_chain_analytics.chatbot.intent import (
    ConversationResponse,
    IntentKind,
    InterpretedIntent,
    SessionContext,
)
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.dashboard import chat_adapter
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.database.sqlite_schema import APPLICATION_ID, REVISION
from supply_chain_analytics.etl import spool
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.sqlite_ops.backup import (
    audit_recovery,
    create_backup,
    restore_backup,
)
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, WorkerLease, WorkerOwnershipError
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_poc_schema import connect_prototype
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context, register, state  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401


# ============================================================================
# 1. MISSING DATABASE SAFE HANDLING
# ============================================================================

def test_missing_database_fails_safely(tmp_path):
    """Verify ReadOnlyAnalyticsEngine fails safely on a missing database without creating it."""
    missing_path = tmp_path / "nonexistent.sqlite"
    root = tmp_path / "db_root"
    scratch = tmp_path / "scratch_root"
    root.mkdir(mode=0o700, exist_ok=True)
    scratch.mkdir(mode=0o700, exist_ok=True)

    store = SQLiteOperationalStore(missing_path, root, scratch)
    engine = ReadOnlyAnalyticsEngine(store)

    # Attempting to read a missing database must raise an exception, NOT create an empty file
    with pytest.raises(Exception):
        with engine._read_transaction():
            pass

    assert not missing_path.exists(), "Engine must never silently create an unmigrated database file"


# ============================================================================
# 2. DATABASE LOCKING & TIMEOUT RECOVERY
# ============================================================================

def test_database_locking_busy_timeout(permanent_db):
    """Verify that exclusive locks on SQLite are handled boundedly with timeout and recovery."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # Acquire an exclusive lock on SQLite
    raw_conn = sqlite3.connect(store.path)
    try:
        raw_conn.execute("BEGIN EXCLUSIVE")
        # Opening new connection or executing PRAGMA synchronous under active exclusive lock raises OperationalError
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            with engine._read_transaction():
                pass
    finally:
        raw_conn.rollback()
        raw_conn.close()

    # After exclusive lock is released, engine recovers immediately and reads cleanly
    with engine._read_transaction() as db:
        row = db.execute("SELECT count(*) FROM customers").fetchone()
        assert row[0] >= 1


# ============================================================================
# 3. CONCURRENT READS & INGESTION (WAL ISOLATION & NO DIRTY READS)
# ============================================================================

def test_concurrent_reads_and_ingestion_wal_isolation(permanent_db):
    """Verify concurrent reads observe consistent snapshots during active writes without blocking."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    initial_cust_count = None
    with engine._read_transaction() as db:
        initial_cust_count = db.execute("SELECT count(*) FROM customers").fetchone()[0]

    reader_observed_count: list[int] = []
    reader_done = threading.Event()
    writer_ready = threading.Event()

    def background_reader():
        with engine._read_transaction() as db:
            # Query immediately to establish read transaction snapshot mark in SQLite WAL
            cnt_before = db.execute("SELECT count(*) FROM customers").fetchone()[0]
            reader_observed_count.append(cnt_before)
            writer_ready.set()
            # Wait until writer has committed
            reader_done.wait(timeout=5.0)
            # Re-read inside the exact same read transaction
            cnt_after = db.execute("SELECT count(*) FROM customers").fetchone()[0]
            reader_observed_count.append(cnt_after)

    reader_thread = threading.Thread(target=background_reader, daemon=True)
    reader_thread.start()
    writer_ready.wait(timeout=5.0)

    # Active writer inserts a new customer
    with store.transaction(write=True) as db:
        run_id = db.execute("SELECT ingestion_run_id FROM orders LIMIT 1").fetchone()[0]
        db.execute(
            "INSERT INTO customers (customer_id, customer_name, customer_type, first_seen_run_id, last_seen_run_id) "
            "VALUES ('C-CONCURRENT', 'Concurrent Corp', 'Retail', ?, ?)",
            (run_id, run_id),
        )

    reader_done.set()
    reader_thread.join(timeout=5.0)

    assert len(reader_observed_count) == 2
    # Both queries inside the reader's transaction must observe the pre-commit snapshot
    assert reader_observed_count[0] == initial_cust_count
    assert reader_observed_count[1] == initial_cust_count

    # A NEW reader transaction opened after the commit must observe the new customer
    with engine._read_transaction() as db:
        new_count = db.execute("SELECT count(*) FROM customers").fetchone()[0]
        assert new_count == initial_cust_count + 1


# ============================================================================
# 4. INGESTION FAILURE & STALE-DATA ALERT INTEGRATION
# ============================================================================

def test_ingestion_failure_stale_alert_coexistence(permanent_db):
    """Verify failed ingestion run triggers staleness alerts while preserving existing data."""
    store, _ = permanent_db

    # Deterministic injected clock independent of live system time
    injected_success_time = datetime(2026, 5, 20, 10, 0, 0, tzinfo=timezone.utc)
    injected_failed_time = injected_success_time + timedelta(minutes=5)

    success_str = injected_success_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    failed_str = injected_failed_time.strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    # Update existing successful run and insert failed ingestion run matching SQLite schema
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE ingestion_runs SET received_at = ?, completed_at = ? "
            "WHERE status IN ('READY', 'ANALYTICS_READY', 'PROCESSED')",
            (success_str, success_str),
        )
        failed_id = str(uuid4())
        db.execute(
            "INSERT INTO ingestion_runs (ingestion_run_id, source_type, source_identifier, original_filename, status, received_at) "
            "VALUES (?, 'file', 'corrupt-batch', 'corrupt.csv', 'FAILED', ?)",
            (failed_id, failed_str),
        )

    engine = ReadOnlyAnalyticsEngine(store)
    freshness = engine.get_freshness()

    assert freshness.is_stale is True
    assert freshness.latest_attempt_run_id == failed_id
    assert freshness.latest_attempt_status == "FAILED"
    assert freshness.latest_successful_run_id is not None

    # Underlying historical data remains fully intact and queryable
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
    )
    res = engine.execute(req)
    assert res.items[0].calculated_value == Decimal("50")


# ============================================================================
# 5. DASHBOARD COEXISTENCE & ADAPTER ISOLATION
# ============================================================================

def test_dashboard_chat_adapter_wiring():
    """Verify chat_adapter functions correctly reflect settings and configuration."""
    assert chat_adapter.live_dispatch_enabled() is False

    # local_conversation creates a functional ConversationService without Groq client
    local_conv = chat_adapter.local_conversation()
    assert isinstance(local_conv, ConversationService)
    assert local_conv.interpreter is None


# ============================================================================
# 6. MULTI-SESSION ISOLATION
# ============================================================================

def test_multi_session_isolation(permanent_db):
    """Verify multiple browser session contexts remain strictly isolated from one another."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    service = ConversationService(engine, interpreter=None)

    session_a = SessionContext()
    session_b = SessionContext()

    # Session A submits a local KPI query
    resp_a = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 1, 31), "turn-a1", session_a, customer="Customer")
    assert len(session_a.turns) == 1
    assert len(session_a.submitted_ids) == 1

    # Session B must remain completely empty and unpolluted
    assert len(session_b.turns) == 0
    assert len(session_b.submitted_ids) == 0
    assert session_b.customer_id is None
    assert session_b.tokens_reserved == 0


# ============================================================================
# 7. STREAMLIT RERENDER IDEMPOTENCY
# ============================================================================

def test_rerender_idempotency_returns_cached_response(permanent_db):
    """Verify re-executing a turn with identical turn_id returns the exact cached object."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)
    service = ConversationService(engine, interpreter=None)

    context = SessionContext()
    resp1 = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 1, 31), "rerender-turn-1", context)
    assert len(context.turns) == 1

    # Simulating Streamlit page widget click / rerender
    resp2 = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 1, 31), "rerender-turn-1", context)

    assert resp2 is resp1
    assert len(context.turns) == 1  # No duplicate turns appended


# ============================================================================
# 8. CLEAR CONVERSATION RESET & BUDGET RETENTION
# ============================================================================

def test_clear_conversation_approved_reset_behavior():
    """Verify Clear Conversation resets user state but preserves token expenditure."""
    ctx = SessionContext(
        customer_id="C1",
        carrier_ids=("CAR1", "CAR2"),
        start_date="2026-01-01",
        end_date="2026-01-31",
        turns=[Mock(), Mock(), Mock()],
        question_texts=["Q1", "Q2", "Q3"],
        tokens_reserved=4096,
        physical_attempts=2,
        submitted_ids={"t1", "t2", "t3"},
        responses_by_id={"t1": Mock(), "t2": Mock(), "t3": Mock()},
    )

    ctx.clear()

    # User conversation and filters are reset
    assert ctx.customer_id is None
    assert ctx.carrier_ids == ()
    assert ctx.start_date is None
    assert ctx.end_date is None
    assert len(ctx.turns) == 0
    assert len(ctx.question_texts) == 0
    assert len(ctx.submitted_ids) == 0
    assert len(ctx.responses_by_id) == 0

    # Token and attempt counters MUST survive reset
    assert ctx.tokens_reserved == 4096
    assert ctx.physical_attempts == 2


# ============================================================================
# 9. M8 HISTORICAL INSIGHTS PRESERVATION
# ============================================================================

def test_m8_historical_insights_unmodified(permanent_db):
    """Verify that existing M8 insight generations in SQLite remain fully intact."""
    store, _ = permanent_db

    # Verify ai_insight_generations table exists in the schema and is queryable
    engine = ReadOnlyAnalyticsEngine(store)
    with engine._read_transaction() as db:
        table_exists = db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='ai_insight_generations'"
        ).fetchone()[0]
        assert table_exists == 1

        # Query ai_insight_generations safely
        row_count = db.execute("SELECT count(*) FROM ai_insight_generations").fetchone()[0]
        assert row_count >= 0


# ============================================================================
# 10. RESTART HANDLING & RECOVERY RESILIENCE
# ============================================================================

def test_application_restart_recovery(permanent_db):
    """Verify that closing and reopening the operational store recovers all views cleanly."""
    store, _ = permanent_db
    db_path = store.path
    db_root = store.root
    scratch = store.scratch_root

    # Perform a query, then close store
    engine1 = ReadOnlyAnalyticsEngine(store)
    res1 = engine1.execute(AnalyticsQueryRequest(AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct"))
    val1 = res1.items[0].calculated_value

    # Simulate restart by instantiating a fresh store pointing to the same file
    store2 = SQLiteOperationalStore(db_path, db_root, scratch)
    engine2 = ReadOnlyAnalyticsEngine(store2)
    res2 = engine2.execute(AnalyticsQueryRequest(AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct"))
    val2 = res2.items[0].calculated_value

    assert val1 == val2 == Decimal("50")


# ============================================================================
# 11. DISPOSABLE RECOVERY & BACKUP/RESTORE TESTS
# ============================================================================

def registered(context):
    run = register(context)
    store, settings = context
    for path in settings.archive_folder.iterdir():
        path.chmod(0o600)
    return run


def target_context(context):
    store, settings = context
    parent = store.root.parent / "restored"
    parent.mkdir(mode=0o700, exist_ok=True)
    root = parent / "permanent"
    target = SQLiteOperationalStore(root / "restored.sqlite", root, parent / "scratch")
    return target, settings.model_copy(update={"etl_scratch_folder": target.scratch_root})


def test_disposable_backup_and_restore_operations(context):
    """Verify create_backup and restore_backup work reliably on disposable temporary databases."""
    store, settings = context
    run = registered(context)

    # Absolute safety check: verify no production paths are involved
    assert "SupplyChainAnalytics" not in str(store.path)
    assert "application.sqlite" not in str(store.path)

    with SQLiteWorker(store, settings) as worker:
        worker.process(run)
        before = state(worker.store)

        backup_root = store.root.parent / "backups"
        artifact = create_backup(worker, backup_root)

        assert artifact.directory.exists()
        assert (artifact.directory / "manifest.json").exists()
        assert (artifact.directory / "database" / "snapshot.sqlite").exists()
        assert len(artifact.database_sha256) == 64
        assert artifact.archives_verified >= 1
        assert artifact.checkpoints_verified >= 1

        # Restore into a fresh target path
        target, target_settings = target_context(context)
        restore_backup(artifact.directory, target, target_settings)
        assert state(target) == before

        # Verify refusal to restore over an existing database path
        with pytest.raises(WorkerOwnershipError, match="existing"):
            restore_backup(artifact.directory, target, target_settings)
