"""S8: quote intake end-to-end over private temp folders (PRD 10.5; DESIGN 4.1-4.5).

Receipt reuses the shipment file-safety lifecycle (stable file, size limit, SHA-256,
no traversal or links, content-addressed archive without overwrite); apply reads the
archived bytes. Never touches data/quotes.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3

import pytest

from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.quotes import repository as repository_module
from supply_chain_analytics.quotes.intake import QuoteIntakeService
from supply_chain_analytics.quotes.repository import QuoteRepository
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

from tests.quotes.conftest import build_xlsx
from tests.quotes.quote_support import TODAY

GOOD = [
    ["CAR901", "CUS9001", "Pune", "Mumbai", 13.5, 0.75, "fuel surcharge", "2026-09-05"],
    ["CAR901", None, "Pune", "Mumbai", 14, None, None, "2026-09-05"],
]


class Crash(BaseException):
    """Simulated process death: not an Exception, so no handler records a failure."""


def make_service(env, store=None):
    service = QuoteIntakeService(env.settings, QuoteRepository(store or env.store), today=lambda: TODAY)
    service.ensure_directories()
    return service


@pytest.fixture
def service(quote_env):
    return make_service(quote_env)


def drop(env, name, data):
    path = env.settings.quote_input_folder / name
    path.write_bytes(data)
    return path


def table(env, sql, params=()):
    with env.store.transaction() as db:
        return [tuple(r) for r in db.execute(sql, params)]


def runs(env):
    return table(env, "SELECT original_filename, status, failure_code FROM quote_intake_runs ORDER BY received_at, rowid")


def archived(env):
    return sorted(p for p in env.settings.quote_archive_folder.rglob("*") if p.is_file())


def rejected_files(env):
    return sorted(p.name for p in env.settings.quote_rejected_folder.iterdir())


def test_accepted_workbook_is_archived_by_checksum_and_applied(quote_env, service):
    data = build_xlsx(GOOD)
    path = drop(quote_env, "CAR901_quotation_2026-09.xlsx", data)
    result = service.process_and_apply(path)
    assert result.status == "APPLIED" and result.outcome.applied
    assert not path.exists()
    [archive] = archived(quote_env)
    checksum = hashlib.sha256(data).hexdigest()
    assert archive.name == f"{checksum}__CAR901_quotation_2026-09.xlsx" and archive.read_bytes() == data
    assert table(quote_env, "SELECT checksum_sha256, file_size_bytes FROM quote_files") == [(checksum, len(data))]
    assert runs(quote_env) == [("CAR901_quotation_2026-09.xlsx", "APPLIED", None)]
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(2,)]


def test_same_bytes_dropped_again_are_a_duplicate_and_never_reapplied(quote_env, service):
    data = build_xlsx(GOOD)
    service.process_and_apply(drop(quote_env, "first.xlsx", data))
    before = table(quote_env, "SELECT * FROM carrier_quotes ORDER BY 1, 2")
    again = drop(quote_env, "renamed copy.xlsx", data)
    result = service.process_and_apply(again)
    assert result.status == "DUPLICATE" and result.outcome is None and not again.exists()
    assert [r[1] for r in runs(quote_env)] == ["APPLIED", "DUPLICATE"]
    assert len(archived(quote_env)) == 1
    assert table(quote_env, "SELECT * FROM carrier_quotes ORDER BY 1, 2") == before


def test_whole_file_reject_keeps_archive_and_writes_rejected_copy_with_reason(quote_env, service):
    data = build_xlsx(GOOD, extra_sheets=("Notes",))
    result = service.process_and_apply(drop(quote_env, "two sheets.xlsx", data))
    assert result.status == "REJECTED"
    assert runs(quote_env) == [("two sheets.xlsx", "REJECTED", "MULTIPLE_SHEETS")]
    assert [p.read_bytes() for p in archived(quote_env)] == [data]
    names = rejected_files(quote_env)
    [copy] = [n for n in names if not n.endswith(".reason.json")]
    assert copy.endswith("__two sheets.xlsx") and names == [copy, copy + ".reason.json"]
    assert (quote_env.settings.quote_rejected_folder / copy).read_bytes() == data
    reason = json.loads((quote_env.settings.quote_rejected_folder / (copy + ".reason.json")).read_text())
    assert reason["reason_code"] == "MULTIPLE_SHEETS" and reason["checksum_sha256"] == hashlib.sha256(data).hexdigest()
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(0,)]
    assert table(quote_env, "SELECT count(*) FROM quote_quarantine") == [(0,)]


@pytest.mark.parametrize("name, data, code", [
    ("quotes.csv", b"carrier_id\nCAR901\n", "UNSUPPORTED_FILE_TYPE"),
    ("quotes.xlsm", b"PK\x03\x04 macro", "UNSUPPORTED_FILE_TYPE"),
    ("empty.xlsx", b"", "EMPTY_FILE"),
])
def test_receipt_rejects_non_xlsx_and_empty_files_into_rejected_folder(quote_env, service, name, data, code):
    path = drop(quote_env, name, data)
    result = service.process_and_apply(path)
    assert result.status == "REJECTED" and not path.exists()
    assert runs(quote_env) == [(name, "REJECTED", code)]
    names = rejected_files(quote_env)
    assert len(names) == 2 and any(n.endswith(name) for n in names) and any(n.endswith(".reason.json") for n in names)
    assert archived(quote_env) == []


def test_receipt_rejects_files_over_quote_size_limit(tmp_path):
    from tests.quotes.quote_support import load_shipments, make_quote_env
    env = make_quote_env(tmp_path, quote_max_file_size_bytes=1000)
    load_shipments(env)
    service = make_service(env)
    result = service.process_and_apply(drop(env, "big.xlsx", build_xlsx(GOOD)))
    assert result.status == "REJECTED" and runs(env) == [("big.xlsx", "REJECTED", "FILE_TOO_LARGE")]


def test_symlink_outside_inbox_and_office_owner_files_are_never_ingested(quote_env, service):
    outside = quote_env.base / "outside.xlsx"
    outside.write_bytes(build_xlsx(GOOD))
    link = quote_env.settings.quote_input_folder / "link.xlsx"
    link.symlink_to(outside)
    assert service.process_and_apply(link).status == "REJECTED"
    assert link.is_symlink() and outside.exists()
    assert service.process_and_apply(outside).status == "REJECTED" and outside.exists()
    owner = drop(quote_env, "~$CAR901.xlsx", b"lock")
    assert service.process_and_apply(owner).status == "IGNORED" and owner.exists()
    assert [(r[1], r[2]) for r in runs(quote_env)] == [("REJECTED", "UNSAFE_PATH")] * 2
    assert archived(quote_env) == [] and table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(0,)]


def test_hidden_file_in_quote_inbox_is_ignored_and_left_in_place(quote_env, service):
    hidden = drop(quote_env, ".gitkeep", b"")
    assert service.process_and_apply(hidden).status == "IGNORED"
    assert hidden.exists() and runs(quote_env) == []
    assert rejected_files(quote_env) == [] and archived(quote_env) == []


def test_crash_after_receipt_before_apply_converges_on_pending_sweep(quote_env, service):
    receipt = service.process(drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD)))
    assert receipt.status == "RECEIVED"
    assert runs(quote_env) == [("CAR901.xlsx", "RECEIVED", None)]
    restarted = make_service(quote_env)
    [outcome] = restarted.apply_pending()
    assert outcome.status == "APPLIED" and restarted.apply_pending() == []
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(2,)]


def test_crash_after_archive_before_inbox_removal_converges_without_second_archive(quote_env, service, monkeypatch):
    path = drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD))

    def crash(*args, **kwargs):
        raise Crash()
    monkeypatch.setattr(QuoteIntakeService, "_remove_inbox_copy", staticmethod(crash))
    with pytest.raises(Crash):
        service.process_and_apply(path)
    monkeypatch.undo()
    assert path.exists() and runs(quote_env) == [("CAR901.xlsx", "RECEIVED", None)]
    result = make_service(quote_env).process_and_apply(path)
    assert result.status == "APPLIED" and not path.exists()
    assert len(archived(quote_env)) == 1 and len(runs(quote_env)) == 1


def test_crash_inside_apply_transaction_leaves_no_rows_and_converges(quote_env, service, monkeypatch):
    def crash(*args, **kwargs):
        raise Crash()
    monkeypatch.setattr(repository_module, "_insert_quarantine", crash)
    with pytest.raises(Crash):
        service.process_and_apply(drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD)))
    monkeypatch.undo()
    assert runs(quote_env) == [("CAR901.xlsx", "RECEIVED", None)]
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(0,)]
    [outcome] = make_service(quote_env).apply_pending()
    assert outcome.status == "APPLIED"
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(2,)]


def test_crash_between_rejected_copy_and_reject_commit_converges_to_one_copy(quote_env, service, monkeypatch):
    def crash(*args, **kwargs):
        raise Crash()
    monkeypatch.setattr(QuoteRepository, "reject", crash)
    with pytest.raises(Crash):
        service.process_and_apply(drop(quote_env, "bad.xlsx", build_xlsx(GOOD, header=["wrong"])))
    monkeypatch.undo()
    assert runs(quote_env) == [("bad.xlsx", "RECEIVED", None)] and len(rejected_files(quote_env)) == 2
    [outcome] = make_service(quote_env).apply_pending()
    assert outcome.status == "REJECTED"
    assert runs(quote_env) == [("bad.xlsx", "REJECTED", "HEADER_MISMATCH")] and len(rejected_files(quote_env)) == 2


def test_busy_database_during_apply_keeps_run_received_for_the_next_sweep(quote_env, service):
    receipt = service.process(drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD)))
    store = quote_env.store
    busy = make_service(quote_env, SQLiteOperationalStore(store.path, store.root, store.scratch_root,
                                                          store.journal_mode, 0))
    blocker = storage.open_database(store.path, root=store.root, scratch_root=store.scratch_root)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        outcome = busy.apply(receipt.run_id)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert (outcome.status, outcome.failure_code, outcome.applied) == ("RECEIVED", "DATABASE_BUSY", False)
    # The failure note is best effort: it cannot be written while the writer lock is still held.
    assert runs(quote_env) == [("CAR901.xlsx", "RECEIVED", None)]
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(0,)]
    [retried] = service.apply_pending()
    assert retried.status == "APPLIED" and runs(quote_env) == [("CAR901.xlsx", "APPLIED", None)]


def test_unexpected_apply_error_is_recorded_and_retried_not_raised(quote_env, service, monkeypatch):
    receipt = service.process(drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD)))

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic defect")
    monkeypatch.setattr(QuoteRepository, "apply", broken)
    outcome = service.apply(receipt.run_id)
    assert (outcome.status, outcome.failure_code) == ("FAILED", "APPLY_FAILED")
    monkeypatch.undo()
    assert runs(quote_env) == [("CAR901.xlsx", "FAILED", "APPLY_FAILED")]
    assert service.apply_pending() == []  # a deterministic failure is terminal, never re-picked


def test_altered_archive_is_never_applied(quote_env, service):
    receipt = service.process(drop(quote_env, "CAR901.xlsx", build_xlsx(GOOD)))
    [archive] = archived(quote_env)
    archive.write_bytes(build_xlsx([GOOD[0]]))
    outcome = service.apply(receipt.run_id)
    assert (outcome.status, outcome.failure_code) == ("FAILED", "ARCHIVE_INTEGRITY_FAILURE")
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes") == [(0,)]
    assert runs(quote_env) == [("CAR901.xlsx", "FAILED", "ARCHIVE_INTEGRITY_FAILURE")]
    assert table(quote_env, "SELECT completed_at IS NOT NULL FROM quote_intake_runs") == [(1,)]
    assert service.apply_pending() == []


def limit_service(env, rows):
    capped = QuoteIntakeService(env.settings.model_copy(update=dict(quote_max_data_rows=rows)),
                                QuoteRepository(env.store), today=lambda: TODAY)
    capped.ensure_directories()
    return capped


def test_policy_limit_reject_can_be_redropped_after_the_cap_is_raised(quote_env, service):
    data = build_xlsx(GOOD)
    first = limit_service(quote_env, 1).process_and_apply(drop(quote_env, "big.xlsx", data))
    assert first.status == "REJECTED" and runs(quote_env) == [("big.xlsx", "REJECTED", "TOO_MANY_ROWS")]
    again = service.process_and_apply(drop(quote_env, "big again.xlsx", data))
    assert again.status == "APPLIED"
    assert [r[1] for r in runs(quote_env)] == ["REJECTED", "APPLIED"]
    assert len(archived(quote_env)) == 1 and table(quote_env, "SELECT count(*) FROM quote_files") == [(1,)]
    assert table(quote_env, "SELECT count(*) FROM carrier_quotes")[0][0] > 0
    third = service.process_and_apply(drop(quote_env, "third.xlsx", data))
    assert third.status == "DUPLICATE"


def test_failed_run_bytes_can_be_redropped_and_applied(quote_env, service, monkeypatch):
    data = build_xlsx(GOOD)

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic defect")
    monkeypatch.setattr(QuoteRepository, "apply", broken)
    assert service.process_and_apply(drop(quote_env, "a.xlsx", data)).status == "FAILED"
    monkeypatch.undo()
    assert service.process_and_apply(drop(quote_env, "b.xlsx", data)).status == "APPLIED"
    assert [r[1] for r in runs(quote_env)] == ["FAILED", "APPLIED"]


def test_content_rejected_bytes_redropped_stay_a_duplicate(quote_env, service):
    data = build_xlsx(GOOD, extra_sheets=("Notes",))
    assert service.process_and_apply(drop(quote_env, "two.xlsx", data)).status == "REJECTED"
    again = service.process_and_apply(drop(quote_env, "two again.xlsx", data))
    assert again.status == "DUPLICATE"
    assert [r[1] for r in runs(quote_env)] == ["REJECTED", "DUPLICATE"]


def test_quote_folders_are_private_and_shipment_folders_untouched(quote_env, service):
    for folder in (quote_env.settings.quote_input_folder, quote_env.settings.quote_archive_folder,
                   quote_env.settings.quote_rejected_folder):
        assert folder.is_dir() and os.stat(folder).st_mode & 0o777 == 0o700
    assert not quote_env.settings.input_folder.exists() and not quote_env.settings.rejected_folder.exists()
