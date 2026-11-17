"""S10: operator quote CLI: `run-once` (takes the worker lease) and read-only `status`."""

from __future__ import annotations

import hashlib
import os

import pytest

from supply_chain_analytics.quotes import cli
from supply_chain_analytics.quotes.intake import QuoteIntakeService
from supply_chain_analytics.quotes.repository import QuoteRepository
from supply_chain_analytics.sqlite_ops.reliability import WorkerLease, enable_wal
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

from tests.quotes.conftest import build_xlsx
from tests.quotes.quote_support import TODAY, load_shipments, make_quote_env

ROW = ["CAR901", None, "Pune", "Mumbai", 14, 0, None, "2026-09-05"]


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Configured WAL application storage (as the watcher leaves it) with shipment masters."""
    root, scratch = tmp_path / "permanent", tmp_path / "scratch"
    env = make_quote_env(tmp_path, sqlite_path=root / "business.sqlite", sqlite_root=root,
                         sqlite_scratch_root=scratch, sqlite_journal_mode="WAL")
    load_shipments(env)
    with WorkerLease(env.store) as lease:
        enable_wal(env.store, lease)
    wal = SQLiteOperationalStore(env.store.path, root, scratch, "WAL")
    monkeypatch.setattr(cli, "Settings", lambda: env.settings)
    monkeypatch.setattr(cli, "_today", lambda: TODAY)
    return env, wal


def drop(env, name, rows, mtime_ns):
    path = env.settings.quote_input_folder / name
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.write_bytes(build_xlsx(rows))
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def table(store, sql):
    with store.transaction() as db:
        return [tuple(r) for r in db.execute(sql)]


def test_run_once_applies_pending_then_inbox_in_mtime_then_name_order(app, capsys):
    env, wal = app
    # Same key and date, different rates: the first file applied stays current (DESIGN 4.4).
    drop(env, "a_later.xlsx", [[*ROW[:4], 15, 0, None, ROW[7]]], 2_000_000_000_000_000_000)
    drop(env, "z_earlier.xlsx", [ROW], 1_000_000_000_000_000_000)
    assert cli.main(["run-once"]) == 0
    out = capsys.readouterr().out
    assert "applied=2" in out and "z_earlier.xlsx: APPLIED" in out and "a_later.xlsx: APPLIED" in out
    assert table(wal, "SELECT original_filename FROM quote_intake_runs ORDER BY received_at, rowid") == [
        ("z_earlier.xlsx",), ("a_later.xlsx",)]
    assert table(wal, "SELECT rate_per_kg_inr FROM carrier_quotes") == [(140000,)]
    assert table(wal, "SELECT reason_code FROM quote_quarantine") == [("CONFLICTING_SAME_DATE",)]
    assert list(env.settings.quote_input_folder.iterdir()) == []


def test_run_once_first_applies_runs_left_received_by_an_earlier_crash(app, capsys):
    env, wal = app
    with WorkerLease(env.store) as lease:
        from supply_chain_analytics.sqlite_ops.reliability import LeasedStore
        leased = LeasedStore(wal.path, wal.root, wal.scratch_root, "WAL", 5000, lease)
        service = QuoteIntakeService(env.settings, QuoteRepository(leased), today=lambda: TODAY)
        service.ensure_directories()
        assert service.process(drop(env, "left.xlsx", [ROW], 10**18)).status == "RECEIVED"
    assert cli.main(["run-once"]) == 0
    assert "left.xlsx: APPLIED" in capsys.readouterr().out
    assert table(wal, "SELECT status FROM quote_intake_runs") == [("APPLIED",)]


def test_run_once_exits_1_when_a_run_is_left_for_retry(app, capsys):
    env, wal = app
    assert cli.main(["run-once"]) == 0  # creates the quote folders
    with WorkerLease(env.store) as lease:
        from supply_chain_analytics.sqlite_ops.reliability import LeasedStore
        leased = LeasedStore(wal.path, wal.root, wal.scratch_root, "WAL", 5000, lease)
        service = QuoteIntakeService(env.settings, QuoteRepository(leased), today=lambda: TODAY)
        service.process(drop(env, "x.xlsx", [ROW], 10**18))
    [archive] = [p for p in env.settings.quote_archive_folder.rglob("*.xlsx")]
    archive.write_bytes(build_xlsx([[*ROW[:4], 99, 0, None, ROW[7]]]))
    capsys.readouterr()
    assert cli.main(["run-once"]) == 1
    assert "x.xlsx: RECEIVED ARCHIVE_INTEGRITY_FAILURE" in capsys.readouterr().out
    assert table(wal, "SELECT count(*) FROM carrier_quotes") == [(0,)]


def test_run_once_refuses_while_another_worker_owns_the_database(app, capsys):
    env, _wal = app
    path = drop(env, "waiting.xlsx", [ROW], 10**18)
    with WorkerLease(env.store):
        assert cli.main(["run-once"]) == 2
    err = capsys.readouterr().err
    assert "Another worker" in err and "watcher" in err
    assert path.exists()


def test_run_once_refuses_unsafe_quote_folders_without_processing(app, capsys):
    env, wal = app
    path = drop(env, "waiting.xlsx", [ROW], 10**18)
    quotes = env.settings.quote_input_folder.parent
    quotes.chmod(0o775)
    try:
        assert cli.main(["run-once"]) == 2
    finally:
        quotes.chmod(0o700)
    assert "chmod 755" in capsys.readouterr().err
    assert path.exists() and table(wal, "SELECT count(*) FROM quote_intake_runs") == [(0,)]


def test_status_is_read_only_and_works_while_the_watcher_holds_the_lease(app, capsys):
    env, wal = app
    drop(env, "CAR901.xlsx", [ROW, ["CAR999", *ROW[1:]]], 10**18)
    assert cli.main(["run-once"]) == 0
    capsys.readouterr()
    before = hashlib.sha256(wal.path.read_bytes()).hexdigest()
    quote_rows = table(wal, "SELECT * FROM quote_intake_runs")
    with WorkerLease(env.store):
        assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "current quotes: 1" in out and "quarantined rows: 1" in out and "CAR901.xlsx" in out and "APPLIED" in out
    assert hashlib.sha256(wal.path.read_bytes()).hexdigest() == before
    assert table(wal, "SELECT * FROM quote_intake_runs") == quote_rows
