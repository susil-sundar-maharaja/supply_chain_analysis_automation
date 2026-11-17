"""S7: quote repository + one-transaction apply (PRD 10.5; DESIGN 4.3, 4.5, 4.6).

Private temporary SQLite only. Shipment masters come from the real M4/M5 processor
on the tiny handcrafted fixture (CAR901; CUS9001/CUS9002; origin Pune; destination Mumbai).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from uuid import uuid4

import pytest

from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.database.sqlite_schema import QUOTE_TABLES
from supply_chain_analytics.quotes import repository as repository_module
from supply_chain_analytics.quotes.repository import QuoteRepository
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

from tests.quotes.quote_support import TODAY, content, received_run

GOOD = ["CAR901", "CUS9001", "Pune", "Mumbai", 13.5, 0.75, "fuel surcharge", "2026-09-05"]
ALL = ["CAR901", None, "Pune", "Mumbai", 14, None, None, "2026-09-05"]


def rows(store, sql, params=()):
    with store.transaction() as db:
        return [tuple(r) for r in db.execute(sql, params)]


def run_row(store, run_id):
    with store.transaction() as db:
        return dict(db.execute("SELECT * FROM quote_intake_runs WHERE intake_run_id=?",
                               (str(run_id),)).fetchone())


def non_quote_digest(store):
    """Digest of every revision-1 table (all business, master and operational rows)."""
    with store.transaction() as db:
        names = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        digest = hashlib.sha256()
        for name in names:
            if name in QUOTE_TABLES:
                continue
            digest.update(name.encode())
            for row in db.execute(f"SELECT * FROM {name} ORDER BY 1"):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest()


def test_apply_loads_current_quotes_with_scale4_rates_and_provenance(quote_env):
    repo = QuoteRepository(quote_env.store)
    run_id = received_run(repo)
    outcome = repo.apply(run_id, content(GOOD, ALL, blank=1), today=TODAY)
    assert outcome.applied and outcome.status == "APPLIED"
    checksum = run_row(quote_env.store, run_id)["checksum_sha256"]
    assert rows(quote_env.store, """SELECT carrier_id, customer_id, customer_key, origin, destination,
        rate_per_kg_inr, extra_charges_per_kg_inr, extra_charges_note, quote_date,
        intake_run_id, source_file_sha256, source_row_number FROM carrier_quotes ORDER BY customer_key""") == [
        ("CAR901", None, "*", "Pune", "Mumbai", 140000, 0, None, "2026-09-05", str(run_id), checksum, 3),
        ("CAR901", "CUS9001", "CUS9001", "Pune", "Mumbai", 135000, 7500, "fuel surcharge", "2026-09-05",
         str(run_id), checksum, 2),
    ]
    run = run_row(quote_env.store, run_id)
    assert run["status"] == "APPLIED" and run["completed_at"] is not None
    assert (run["source_row_count"], run["blank_row_count"], run["current_row_count"],
            run["quarantined_row_count"], run["duplicate_row_count"], run["noop_row_count"],
            run["file_history_row_count"], run["replaced_row_count"]) == (3, 1, 2, 0, 0, 0, 0, 0)


def test_known_locations_are_column_specific_and_bad_rows_quarantined_with_raw_record(quote_env):
    repo = QuoteRepository(quote_env.store)
    run_id = received_run(repo)
    outcome = repo.apply(run_id, content(
        GOOD,
        ["CAR901", None, "Mumbai", "Mumbai", 10, 0, None, "2026-09-05"],   # Mumbai is only a destination
        ["CAR901", None, "Pune", "Pune", 10, 0, None, "2026-09-05"],       # Pune is only an origin
        ["CAR999", None, "Pune", "Mumbai", 10, 0, None, "2026-09-05"],
        ["CAR901", "CUS0000", "Pune", "Mumbai", 10, 0, None, "2026-09-05"],
    ), today=TODAY)
    assert outcome.applied
    quarantined = rows(quote_env.store, """SELECT source_row_number, reason_code, business_key
        FROM quote_quarantine WHERE intake_run_id=? ORDER BY source_row_number""", (str(run_id),))
    assert quarantined == [
        (3, "UNKNOWN_ORIGIN", "CAR901|*|Mumbai|Mumbai"),
        (4, "UNKNOWN_DESTINATION", "CAR901|*|Pune|Pune"),
        (5, "UNKNOWN_CARRIER", "CAR999|*|Pune|Mumbai"),
        (6, "UNKNOWN_CUSTOMER", "CAR901|CUS0000|Pune|Mumbai"),
    ]
    raw = json.loads(rows(quote_env.store, "SELECT raw_record FROM quote_quarantine WHERE source_row_number=5")[0][0])
    assert raw["carrier_id"] == "CAR999" and raw["rate_per_kg_inr"] == 10
    assert rows(quote_env.store, "SELECT count(*) FROM carrier_quotes") == [(1,)]
    run = run_row(quote_env.store, run_id)
    assert (run["source_row_count"], run["current_row_count"], run["quarantined_row_count"]) == (5, 1, 4)


def test_later_quote_replaces_current_and_old_current_keeps_its_provenance_in_history(quote_env):
    repo = QuoteRepository(quote_env.store)
    first = received_run(repo)
    repo.apply(first, content(["CAR901", "CUS9001", "Pune", "Mumbai", 13, 0, None, "2026-09-05"]), today=TODAY)
    first_checksum = run_row(quote_env.store, first)["checksum_sha256"]
    second = received_run(repo, "CAR901_update.xlsx")
    outcome = repo.apply(second, content(
        ["CAR901", "CUS9001", "Pune", "Mumbai", 14, 0, None, "2026-09-10"],
        ["CAR901", "CUS9001", "Pune", "Mumbai", 13.5, 0, None, "2026-09-07"],
    ), today=TODAY)
    assert outcome.applied
    assert rows(quote_env.store, "SELECT rate_per_kg_inr, quote_date, intake_run_id FROM carrier_quotes") == [
        (140000, "2026-09-10", str(second))]
    assert rows(quote_env.store, """SELECT rate_per_kg_inr, quote_date, intake_run_id, source_file_sha256,
        source_row_number, history_reason, archived_by_run_id FROM carrier_quote_history ORDER BY history_id""") == [
        (130000, "2026-09-05", str(first), first_checksum, 2, "REPLACED", str(second)),
        (135000, "2026-09-07", str(second), run_row(quote_env.store, second)["checksum_sha256"], 3,
         "OLDER_IN_FILE", str(second)),
    ]
    run = run_row(quote_env.store, second)
    assert (run["current_row_count"], run["file_history_row_count"], run["replaced_row_count"]) == (1, 1, 1)


def test_older_and_conflicting_rows_are_quarantined_with_update_rule_reasons(quote_env):
    repo = QuoteRepository(quote_env.store)
    repo.apply(received_run(repo), content(GOOD), today=TODAY)
    run_id = received_run(repo, "CAR901_late.xlsx")
    repo.apply(run_id, content(
        ["CAR901", "CUS9001", "Pune", "Mumbai", 12, 0, None, "2026-09-01"],
        ["CAR901", None, "Pune", "Mumbai", 9, 0, None, "2026-09-08"],
        ["CAR901", None, "Pune", "Mumbai", 9.5, 0, None, "2026-09-08"],
    ), today=TODAY)
    assert rows(quote_env.store, """SELECT source_row_number, reason_code, reason_message FROM quote_quarantine
        WHERE intake_run_id=? ORDER BY source_row_number""", (str(run_id),)) == [
        (2, "OLDER_THAN_CURRENT", "older than current quote"),
        (3, "CONFLICTING_SAME_DATE", "conflicting same-date quote"),
        (4, "CONFLICTING_SAME_DATE", "conflicting same-date quote"),
    ]


def test_rate_beyond_storable_bound_is_quarantined_not_a_failed_apply(quote_env):
    repo = QuoteRepository(quote_env.store)
    run_id = received_run(repo)
    outcome = repo.apply(run_id, content(
        GOOD, ["CAR901", None, "Pune", "Mumbai", 10_000_000_000, 0, None, "2026-09-05"]), today=TODAY)
    assert outcome.applied
    assert rows(quote_env.store, "SELECT source_row_number, reason_code FROM quote_quarantine") == [(3, "INVALID_RATE")]


def test_reapply_of_an_applied_run_is_a_no_op(quote_env):
    repo = QuoteRepository(quote_env.store)
    run_id = received_run(repo)
    repo.apply(run_id, content(GOOD), today=TODAY)
    before = {t: rows(quote_env.store, f"SELECT * FROM {t} ORDER BY 1") for t in QUOTE_TABLES}
    again = repo.apply(run_id, content(GOOD, ALL), today=TODAY)
    assert not again.applied and again.status == "APPLIED"
    assert {t: rows(quote_env.store, f"SELECT * FROM {t} ORDER BY 1") for t in QUOTE_TABLES} == before


def test_failure_mid_apply_rolls_back_every_quote_row(quote_env, monkeypatch):
    repo = QuoteRepository(quote_env.store)
    first = received_run(repo)
    repo.apply(first, content(["CAR901", "CUS9001", "Pune", "Mumbai", 13, 0, None, "2026-09-01"]), today=TODAY)
    run_id = received_run(repo, "CAR901_second.xlsx")
    before = {t: rows(quote_env.store, f"SELECT * FROM {t} ORDER BY 1") for t in QUOTE_TABLES}

    def explode(*args, **kwargs):
        raise RuntimeError("injected failure after current/history writes")
    monkeypatch.setattr(repository_module, "_insert_quarantine", explode)
    with pytest.raises(RuntimeError, match="injected"):
        repo.apply(run_id, content(GOOD, ["CAR999", None, "Pune", "Mumbai", 1, 0, None, "2026-09-05"]),
                   today=TODAY)
    assert {t: rows(quote_env.store, f"SELECT * FROM {t} ORDER BY 1") for t in QUOTE_TABLES} == before
    assert run_row(quote_env.store, run_id)["status"] == "RECEIVED"


def test_busy_database_rolls_back_and_leaves_run_received(quote_env):
    store = quote_env.store
    busy_store = SQLiteOperationalStore(store.path, store.root, store.scratch_root, store.journal_mode, 0)
    repo = QuoteRepository(busy_store)
    run_id = received_run(QuoteRepository(store))
    blocker = storage.open_database(store.path, root=store.root, scratch_root=store.scratch_root)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            repo.apply(run_id, content(GOOD), today=TODAY)
        assert caught.value.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert run_row(store, run_id)["status"] == "RECEIVED"
    assert rows(store, "SELECT count(*) FROM carrier_quotes") == [(0,)]
    assert repo.apply(run_id, content(GOOD), today=TODAY).applied


@pytest.mark.parametrize("statement", [
    "INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) "
    "VALUES ('00000000-0000-4000-8000-000000000001','folder','x.csv','RECEIVED')",
    "UPDATE shipments SET freight_cost = 1",
    "DELETE FROM customers",
    "UPDATE carrier_quote_history SET extra_charges_note = 'x'",
    "DELETE FROM quote_quarantine",
    "DELETE FROM carrier_quotes",
    "UPDATE quote_files SET original_filename = 'x'",
    "DROP TABLE carrier_quotes",
    "CREATE TABLE extra_table (x INTEGER)",
    "PRAGMA foreign_keys = OFF",
])
def test_quote_connection_authorizer_denies_everything_but_quote_table_writes(quote_env, statement):
    repo = QuoteRepository(quote_env.store)
    before = non_quote_digest(quote_env.store)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        with repo.transaction(write=True) as db:
            db.execute(statement)
    assert non_quote_digest(quote_env.store) == before


def test_quote_intake_never_changes_shipment_records_or_kpi_output(quote_env):
    repo = QuoteRepository(quote_env.store)
    kpis = SQLiteKPIService(quote_env.store)
    shipments_before, kpis_before = non_quote_digest(quote_env.store), kpis.get_executive_kpis()
    first = received_run(repo)
    repo.apply(first, content(GOOD, ALL, ["CAR999", None, "Pune", "Mumbai", 1, 0, None, "2026-09-05"]),
               today=TODAY)
    second = received_run(repo, "CAR901_update.xlsx")
    repo.apply(second, content(["CAR901", None, "Pune", "Mumbai", 15, 0, None, "2026-09-20"]), today=TODAY)
    repo.reject(received_run(repo, "bad.xlsx"), "HEADER_MISMATCH", "header differs")
    assert rows(quote_env.store, "SELECT count(*) FROM carrier_quote_history") == [(1,)]
    assert non_quote_digest(quote_env.store) == shipments_before
    assert kpis.get_executive_kpis() == kpis_before


def test_repository_protocol_receipt_duplicate_reject_and_failure_bookkeeping(quote_env):
    repo = QuoteRepository(quote_env.store)
    checksum = hashlib.sha256(b"same bytes").hexdigest()
    first, second = uuid4(), uuid4()
    run = repo.create_run(run_id=first, source_identifier="folder:a.xlsx:1", original_filename="a.xlsx")
    assert run.status == "RECEIVED" and repo.find_run_by_source_identifier("folder:a.xlsx:1") == run
    record, created = repo.attach_canonical_file(
        run_id=first, file_id=uuid4(), checksum_sha256=checksum, original_filename="a.xlsx",
        archived_path=f"archive/2026/11/{checksum}__a.xlsx", file_size_bytes=10)
    assert created and repo.find_file_by_checksum(checksum) == record
    repo.create_run(run_id=second, source_identifier="folder:b.xlsx:1", original_filename="b.xlsx")
    again, created_again = repo.attach_canonical_file(
        run_id=second, file_id=uuid4(), checksum_sha256=checksum, original_filename="b.xlsx",
        archived_path=f"archive/2026/11/{checksum}__b.xlsx", file_size_bytes=10)
    assert not created_again and again == record
    assert run_row(quote_env.store, second)["status"] == "DUPLICATE"
    assert [r.ingestion_run_id for r in repo.list_unresolved_folder_runs()] == [first]
    assert repo.pending_runs() == [first]

    repo.record_failure(first, "DATABASE_BUSY", "database was busy; will retry")
    failed = run_row(quote_env.store, first)
    assert (failed["status"], failed["failure_code"], failed["completed_at"]) == ("RECEIVED", "DATABASE_BUSY", None)
    outcome = repo.reject(first, "HEADER_MISMATCH", "header differs")
    assert outcome.status == "REJECTED" and not outcome.applied
    rejected = run_row(quote_env.store, first)
    assert (rejected["status"], rejected["failure_code"]) == ("REJECTED", "HEADER_MISMATCH")
    assert rejected["completed_at"] is not None and repo.pending_runs() == []
    assert repo.reject(first, "HEADER_MISMATCH", "again").status == "REJECTED"


@pytest.mark.parametrize("huge", [1e30, "1" + "0" * 40, 1e300])
def test_absurdly_large_rate_or_extra_charge_is_quarantined_not_an_endless_retry(quote_env, huge):
    repo = QuoteRepository(quote_env.store)
    run_id = received_run(repo)
    outcome = repo.apply(run_id, content(
        GOOD,
        ["CAR901", None, "Pune", "Mumbai", huge, 0, None, "2026-09-05"],
        ["CAR901", "CUS9002", "Pune", "Mumbai", 10, huge, None, "2026-09-05"],
    ), today=TODAY)
    assert outcome.applied
    assert rows(quote_env.store, "SELECT source_row_number, reason_code FROM quote_quarantine ORDER BY 1") == [
        (3, "INVALID_RATE"), (4, "INVALID_EXTRA_CHARGE")]
