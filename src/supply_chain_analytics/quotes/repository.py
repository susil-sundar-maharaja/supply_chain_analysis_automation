"""Quote tables repository and the one-transaction apply (PRD 10.5; DESIGN 4.3-4.6).

Implements the M3 ``Repository`` protocol of ``ingestion.service`` over
``quote_files`` / ``quote_intake_runs`` so the shipment file-safety code is reused
unchanged, plus ``apply``: validate rows against shipment data, run the pure update
rule and write current, history and quarantine rows in ONE ``BEGIN IMMEDIATE``
transaction. Every connection opened here carries an SQLite authorizer: quote code
can write only the quote tables, history/quarantine/file rows are append-only and
no DDL, ATTACH or PRAGMA assignment is possible. Shipment records are never written.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
from uuid import UUID

from supply_chain_analytics.database.sqlite_schema import QUOTE_TABLES
from supply_chain_analytics.ingestion.contracts import FileRecord, RunRecord
from supply_chain_analytics.sqlite_ops.store import OperationalConflict, SQLiteOperationalStore, now

from .update_rule import CurrentQuote, Decision, decide
from .validation import ALL_CUSTOMERS_KEY, QuoteKey, ValidRow, validate_rows
from .workbook import EXPECTED_COLUMNS, TOO_MANY_ROWS, WORKBOOK_TOO_LARGE, WorkbookContent

POLICY_LIMIT_CODES = (WORKBOOK_TOO_LARGE, TOO_MANY_ROWS)

SCALE = 10_000  # rates are stored as fixed scale-4 integers (like freight_cost_per_kg)
_SCALE_DECIMAL = Decimal("0.0001")
_MAX_SCALED = 100_000_000_000_000  # exclusive DDL bound of the rate columns
_MAX_RAW_TEXT = 900
_MAX_RAW_RECORD = 8192
_UPDATABLE = frozenset({"carrier_quotes", "quote_intake_runs"})
_DDL_ACTIONS = frozenset(
    getattr(sqlite3, name) for name in (
        "SQLITE_CREATE_INDEX", "SQLITE_CREATE_TABLE", "SQLITE_CREATE_TEMP_INDEX",
        "SQLITE_CREATE_TEMP_TABLE", "SQLITE_CREATE_TEMP_TRIGGER", "SQLITE_CREATE_TEMP_VIEW",
        "SQLITE_CREATE_TRIGGER", "SQLITE_CREATE_VIEW", "SQLITE_DROP_INDEX", "SQLITE_DROP_TABLE",
        "SQLITE_DROP_TEMP_INDEX", "SQLITE_DROP_TEMP_TABLE", "SQLITE_DROP_TEMP_TRIGGER",
        "SQLITE_DROP_TEMP_VIEW", "SQLITE_DROP_TRIGGER", "SQLITE_DROP_VIEW", "SQLITE_ALTER_TABLE",
        "SQLITE_REINDEX", "SQLITE_CREATE_VTABLE", "SQLITE_DROP_VTABLE", "SQLITE_ATTACH",
        "SQLITE_DETACH",
    ) if hasattr(sqlite3, name)
)
_QUOTE_COLUMNS = (
    "carrier_id", "customer_id", "customer_key", "origin", "destination", "rate_per_kg_inr",
    "extra_charges_per_kg_inr", "extra_charges_note", "quote_date", "intake_run_id",
    "source_file_sha256", "source_row_number", "accepted_at",
)
_COUNT_COLUMNS = (
    "source_row_count", "blank_row_count", "duplicate_row_count", "quarantined_row_count",
    "current_row_count", "file_history_row_count", "replaced_row_count", "noop_row_count",
)


def quote_write_authorizer(action: int, arg1: str | None, arg2: str | None,
                           _database: str | None, _source: str | None) -> int:
    """Allow reads everywhere; writes only to quote tables (append-only where required)."""
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if arg1 == "sqlite_sequence":  # AUTOINCREMENT bookkeeping of the quote tables
            return sqlite3.SQLITE_OK
        if arg1 not in QUOTE_TABLES:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_INSERT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_UPDATE and arg1 in _UPDATABLE:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action in _DDL_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and arg2 is not None:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


@dataclass(frozen=True)
class ApplyOutcome:
    run_id: UUID
    status: str  # run status after the call
    applied: bool = False  # True only when this call committed the apply
    counts: dict[str, int] | None = None
    failure_code: str | None = None


@dataclass(frozen=True)
class _QuarantineEntry:
    source_row_number: int
    business_key: str | None
    raw_values: dict[str, Any]
    reason_code: str
    reason_message: str


def _file_record(row) -> FileRecord | None:
    if row is None:
        return None
    return FileRecord(UUID(row["file_id"]), row["checksum_sha256"], row["original_filename"],
                      row["archived_path"], row["file_size_bytes"])


def _run_record(row) -> RunRecord | None:
    if row is None:
        return None
    return RunRecord(UUID(row["intake_run_id"]), UUID(row["file_id"]) if row["file_id"] else None,
                     row["source_identifier"], row["original_filename"], row["status"])


def _scaled(value: Decimal) -> int:
    return int(value.quantize(_SCALE_DECIMAL).scaleb(4))


def _unscaled(value: int) -> Decimal:
    return (Decimal(value) / SCALE).quantize(_SCALE_DECIMAL)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= _MAX_RAW_TEXT else text[:_MAX_RAW_TEXT] + "...[truncated]"


def _raw_record(values: dict[str, Any]) -> str:
    record = {name: _json_value(values.get(name)) for name in EXPECTED_COLUMNS}
    text = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    if len(text) > _MAX_RAW_RECORD:  # pathological escaping: keep a short, valid record
        record = {k: (v[:100] + "...[truncated]" if isinstance(v, str) else v) for k, v in record.items()}
        text = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return text


def _raw_business_key(values: dict[str, Any]) -> str | None:
    parts = []
    for name in ("carrier_id", "customer_id", "origin", "destination"):
        value = values.get(name)
        if name == "customer_id" and (value is None or (isinstance(value, str) and not value.strip())):
            parts.append(ALL_CUSTOMERS_KEY)
            continue
        if not isinstance(value, str) or not value.strip():
            return None
        parts.append(value.strip())
    key = "|".join(parts)
    return key if len(key) <= 1000 else None


def _known_entities(db) -> dict[str, frozenset[str]]:
    """Known carriers/customers (masters) and column-specific shipment locations (F4)."""
    def column(sql: str) -> frozenset[str]:
        return frozenset(row[0] for row in db.execute(sql))
    return dict(
        known_carriers=column("SELECT carrier_id FROM carriers"),
        known_customers=column("SELECT customer_id FROM customers"),
        known_origins=column("SELECT DISTINCT origin FROM shipments"),
        known_destinations=column("SELECT DISTINCT destination FROM shipments"),
    )


def _current_quotes(db, carriers: set[str]) -> dict[QuoteKey, CurrentQuote]:
    current: dict[QuoteKey, CurrentQuote] = {}
    for carrier in sorted(carriers):
        for row in db.execute(
            "SELECT carrier_id, customer_key, origin, destination, quote_date, rate_per_kg_inr, "
            "extra_charges_per_kg_inr, extra_charges_note FROM carrier_quotes WHERE carrier_id=?",
            (carrier,),
        ):
            current[(row[0], row[1], row[2], row[3])] = CurrentQuote(
                quote_date=dt.date.fromisoformat(row[4]), rate_per_kg_inr=_unscaled(row[5]),
                extra_charges_per_kg_inr=_unscaled(row[6]), extra_charges_note=row[7])
    return current


def _split_storable(rows: tuple[ValidRow, ...]) -> tuple[list[ValidRow], list[tuple[ValidRow, str, str]]]:
    storable, unstorable = [], []
    for row in rows:
        if _scaled(row.rate_per_kg_inr) >= _MAX_SCALED:
            unstorable.append((row, "INVALID_RATE", "INVALID_RATE: rate_per_kg_inr exceeds the storable maximum"))
        elif _scaled(row.extra_charges_per_kg_inr) >= _MAX_SCALED:
            unstorable.append((row, "INVALID_EXTRA_CHARGE",
                               "INVALID_EXTRA_CHARGE: extra_charges_per_kg_inr exceeds the storable maximum"))
        else:
            storable.append(row)
    return storable, unstorable


def _quote_values(row: ValidRow, run_id: UUID, checksum: str, accepted_at: str) -> tuple:
    return (row.carrier_id, row.customer_id, row.customer_key, row.origin, row.destination,
            _scaled(row.rate_per_kg_inr), _scaled(row.extra_charges_per_kg_inr), row.extra_charges_note,
            row.quote_date.isoformat(), str(run_id), checksum, row.source_row_number, accepted_at)


def _archive_replaced(db, run_id: UUID, replaced) -> None:
    columns = ", ".join(_QUOTE_COLUMNS)
    for key, _current in replaced:
        cursor = db.execute(
            f"INSERT INTO carrier_quote_history ({columns}, history_reason, archived_by_run_id) "
            f"SELECT {columns}, 'REPLACED', ? FROM carrier_quotes "
            "WHERE carrier_id=? AND customer_key=? AND origin=? AND destination=?",
            (str(run_id), *key))
        if cursor.rowcount != 1:
            raise OperationalConflict("Replaced current quote is missing")


def _upsert_current(db, run_id: UUID, checksum: str, rows, accepted_at: str) -> None:
    columns = ", ".join(_QUOTE_COLUMNS)
    updates = ", ".join(f"{name}=excluded.{name}" for name in _QUOTE_COLUMNS
                        if name not in ("carrier_id", "customer_key", "origin", "destination"))
    db.executemany(
        f"INSERT INTO carrier_quotes ({columns}) VALUES ({', '.join('?' for _ in _QUOTE_COLUMNS)}) "
        f"ON CONFLICT (carrier_id, customer_key, origin, destination) DO UPDATE SET {updates}",
        [_quote_values(row, run_id, checksum, accepted_at) for row in rows])


def _insert_history_in_file(db, run_id: UUID, checksum: str, rows, accepted_at: str) -> None:
    columns = ", ".join(_QUOTE_COLUMNS)
    db.executemany(
        f"INSERT INTO carrier_quote_history ({columns}, history_reason, archived_by_run_id) "
        f"VALUES ({', '.join('?' for _ in _QUOTE_COLUMNS)}, 'OLDER_IN_FILE', ?)",
        [(*_quote_values(row, run_id, checksum, accepted_at), str(run_id)) for row in rows])


def _insert_quarantine(db, run_id: UUID, entries: list[_QuarantineEntry]) -> None:
    db.executemany(
        "INSERT INTO quote_quarantine (intake_run_id, source_row_number, business_key, raw_record, "
        "reason_code, reason_message) VALUES (?, ?, ?, ?, ?, ?)",
        [(str(run_id), e.source_row_number, e.business_key, _raw_record(e.raw_values),
          e.reason_code, e.reason_message) for e in entries])


def _counts(content: WorkbookContent, decision: Decision, quarantined: int) -> dict[str, int]:
    return dict(
        source_row_count=len(content.rows) + content.skipped_empty_row_count,
        blank_row_count=content.skipped_empty_row_count,
        duplicate_row_count=decision.duplicate_row_count,
        quarantined_row_count=quarantined,
        current_row_count=decision.current_row_count,
        file_history_row_count=decision.file_history_row_count,
        replaced_row_count=decision.replaced_row_count,
        noop_row_count=decision.noop_row_count,
    )


class QuoteRepository:
    """Quote intake persistence. Works with a plain or a leased (watcher) store."""

    def __init__(self, store: SQLiteOperationalStore) -> None:
        self.store = store

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """A store transaction whose connection may write quote tables only."""
        with self.store.transaction(write=write) as db:
            db.set_authorizer(quote_write_authorizer)
            try:
                yield db
            finally:
                db.set_authorizer(None)

    @staticmethod
    def _run(db, run_id: UUID):
        return db.execute("SELECT * FROM quote_intake_runs WHERE intake_run_id=?", (str(run_id),)).fetchone()

    @staticmethod
    def _checksum_of(db, file_id: UUID) -> str:
        row = db.execute("SELECT checksum_sha256 FROM quote_files WHERE file_id=?", (str(file_id),)).fetchone()
        if row is None:
            raise OperationalConflict("Quote file does not exist")
        return row[0]

    # --- M3 Repository protocol (ingestion/service.py) -------------------------

    def find_file_by_checksum(self, checksum_sha256: str) -> FileRecord | None:
        with self.transaction() as db:
            return _file_record(db.execute("SELECT * FROM quote_files WHERE checksum_sha256=?",
                                           (checksum_sha256,)).fetchone())

    def find_run_by_source_identifier(self, source_identifier: str) -> RunRecord | None:
        with self.transaction() as db:
            return _run_record(db.execute(
                "SELECT * FROM quote_intake_runs WHERE source_identifier=? "
                "ORDER BY received_at DESC, intake_run_id DESC LIMIT 1", (source_identifier,)).fetchone())

    def create_run(self, *, run_id: UUID, source_identifier: str, original_filename: str,
                   file_id: UUID | None = None, status: str = "RECEIVED") -> RunRecord:
        with self.transaction(write=True) as db:
            row = self._run(db, run_id)
            if row is not None:
                if row["source_identifier"] != source_identifier or row["original_filename"] != original_filename:
                    raise OperationalConflict("Run identity differs")
                if file_id is not None and row["file_id"] != str(file_id):
                    raise OperationalConflict("Run file identity differs")
                return _run_record(row)
            prior = db.execute("SELECT * FROM quote_intake_runs WHERE source_identifier=? "
                               "ORDER BY received_at DESC LIMIT 1", (source_identifier,)).fetchone()
            if prior is not None:
                if prior["original_filename"] != original_filename:
                    raise OperationalConflict("Source identity differs")
                return _run_record(prior)
            checksum = self._checksum_of(db, file_id) if file_id is not None else None
            db.execute(
                "INSERT INTO quote_intake_runs (intake_run_id, file_id, checksum_sha256, source_identifier, "
                "original_filename, status) VALUES (?, ?, ?, ?, ?, ?)",
                (str(run_id), str(file_id) if file_id else None, checksum, source_identifier,
                 original_filename, status))
            return _run_record(self._run(db, run_id))

    def attach_canonical_file(self, *, run_id: UUID, file_id: UUID, checksum_sha256: str,
                              original_filename: str, archived_path: str,
                              file_size_bytes: int) -> tuple[FileRecord, bool]:
        archive = PurePosixPath(archived_path)
        if (archive.is_absolute() or PureWindowsPath(archived_path).drive or ".." in archive.parts
                or "\\" in archived_path or not archived_path.strip()):
            raise OperationalConflict("Archive identity must be a safe relative path")
        with self.transaction(write=True) as db:
            run = self._run(db, run_id)
            if run is None:
                raise OperationalConflict("Run does not exist")
            row = db.execute("SELECT * FROM quote_files WHERE checksum_sha256=?", (checksum_sha256,)).fetchone()
            created = row is None
            if row is None:
                db.execute(
                    "INSERT INTO quote_files (file_id, checksum_sha256, original_filename, archived_path, "
                    "file_size_bytes) VALUES (?, ?, ?, ?, ?)",
                    (str(file_id), checksum_sha256, original_filename, archived_path, file_size_bytes))
                row = db.execute("SELECT * FROM quote_files WHERE file_id=?", (str(file_id),)).fetchone()
            elif row["file_size_bytes"] != file_size_bytes:
                raise OperationalConflict("Checksum metadata size differs")
            if run["file_id"] is not None:
                if run["file_id"] != row["file_id"]:
                    raise OperationalConflict("Run already references different content")
                return _file_record(row), run["status"] != "DUPLICATE"
            if run["status"] != "RECEIVED":
                raise OperationalConflict("Run cannot attach content in this state")
            db.execute(
                "UPDATE quote_intake_runs SET file_id=?, checksum_sha256=?, status=?, completed_at=?, "
                "failure_code=NULL, failure_message=NULL WHERE intake_run_id=?",
                (row["file_id"], row["checksum_sha256"], "RECEIVED" if created else "DUPLICATE",
                 None if created else now(), str(run_id)))
            return _file_record(row), created

    def update_run(self, run_id: UUID, *, status: str, file_id: UUID | None = None,
                   failure_code: str | None = None, failure_message: str | None = None,
                   terminal: bool = False) -> None:
        values: dict[str, Any] = dict(
            status=status, failure_code=str(failure_code) if failure_code is not None else None,
            failure_message=failure_message, completed_at=now() if terminal else None)
        with self.transaction(write=True) as db:
            if file_id is not None:
                values["file_id"] = str(file_id)
                values["checksum_sha256"] = self._checksum_of(db, file_id)
            cursor = db.execute(
                "UPDATE quote_intake_runs SET " + ", ".join(f"{k}=?" for k in values) + " WHERE intake_run_id=?",
                (*values.values(), str(run_id)))
            if cursor.rowcount != 1:
                raise OperationalConflict("Run does not exist")

    def list_unresolved_folder_runs(self) -> list[RunRecord]:
        with self.transaction() as db:
            return [_run_record(row) for row in db.execute(
                "SELECT * FROM quote_intake_runs WHERE completed_at IS NULL ORDER BY received_at, intake_run_id")]

    # --- Apply stage ------------------------------------------------------------

    def pending_runs(self, *, limit: int = 1000) -> list[UUID]:
        """Received runs whose archived workbook still needs to be applied (oldest first)."""
        with self.transaction() as db:
            return [UUID(row[0]) for row in db.execute(
                "SELECT intake_run_id FROM quote_intake_runs WHERE status='RECEIVED' AND file_id IS NOT NULL "
                "AND completed_at IS NULL ORDER BY received_at, intake_run_id LIMIT ?", (limit,))]

    def archived_file(self, run_id: UUID) -> tuple[str | None, FileRecord | None]:
        """(run status, canonical file) for a run; (None, None) when the run is unknown."""
        with self.transaction() as db:
            run = self._run(db, run_id)
            if run is None:
                return None, None
            file_row = None
            if run["file_id"] is not None:
                file_row = db.execute("SELECT * FROM quote_files WHERE file_id=?", (run["file_id"],)).fetchone()
            return run["status"], _file_record(file_row)

    def apply(self, run_id: UUID, content: WorkbookContent, *, today: dt.date) -> ApplyOutcome:
        """Validate, decide and write one received workbook atomically; re-apply is a no-op."""
        if not isinstance(today, dt.date) or isinstance(today, dt.datetime):
            raise TypeError("today must be a date")
        with self.transaction(write=True) as db:
            run = self._run(db, run_id)
            if run is None:
                raise OperationalConflict("Quote run does not exist")
            if run["status"] != "RECEIVED" or run["file_id"] is None:
                return ApplyOutcome(run_id, run["status"], failure_code=run["failure_code"])
            checksum = run["checksum_sha256"]
            if db.execute("SELECT 1 FROM quote_intake_runs WHERE checksum_sha256=? AND status='APPLIED'",
                          (checksum,)).fetchone():
                db.execute("UPDATE quote_intake_runs SET status='DUPLICATE', completed_at=? WHERE intake_run_id=?",
                           (now(), str(run_id)))
                return ApplyOutcome(run_id, "DUPLICATE")

            validation = validate_rows(content.rows, today=today, **_known_entities(db))
            storable, unstorable = _split_storable(validation.valid)
            decision = decide(storable, _current_quotes(db, {row.carrier_id for row in storable}))
            raw_by_row = {row.source_row_number: row.values for row in content.rows}
            entries = [
                _QuarantineEntry(q.source_row_number, _raw_business_key(q.raw_values), q.raw_values,
                                 q.reason_code, q.reason_message) for q in validation.quarantined
            ] + [
                _QuarantineEntry(row.source_row_number, "|".join(row.key), raw_by_row[row.source_row_number],
                                 code, message) for row, code, message in unstorable
            ] + [
                _QuarantineEntry(q.row.source_row_number, "|".join(q.row.key), raw_by_row[q.row.source_row_number],
                                 q.reason_code, q.reason_message) for q in decision.quarantined
            ]
            entries.sort(key=lambda e: e.source_row_number)
            accepted_at = now()
            _archive_replaced(db, run_id, decision.replaced)  # before the upsert overwrites them
            _upsert_current(db, run_id, checksum, decision.new_current, accepted_at)
            _insert_history_in_file(db, run_id, checksum, decision.history_in_file, accepted_at)
            _insert_quarantine(db, run_id, entries)
            counts = _counts(content, decision, len(entries))
            db.execute(
                "UPDATE quote_intake_runs SET status='APPLIED', completed_at=?, failure_code=NULL, "
                "failure_message=NULL, " + ", ".join(f"{k}=?" for k in _COUNT_COLUMNS) + " WHERE intake_run_id=?",
                (now(), *(counts[k] for k in _COUNT_COLUMNS), str(run_id)))
            return ApplyOutcome(run_id, "APPLIED", applied=True, counts=counts)

    def reject(self, run_id: UUID, code: str, message: str) -> ApplyOutcome:
        """Whole-file reject of a received run (no rows load); other states are left as they are."""
        with self.transaction(write=True) as db:
            run = self._run(db, run_id)
            if run is None:
                raise OperationalConflict("Quote run does not exist")
            if run["status"] != "RECEIVED":
                return ApplyOutcome(run_id, run["status"], failure_code=run["failure_code"])
            db.execute(
                "UPDATE quote_intake_runs SET status='REJECTED', failure_code=?, failure_message=?, "
                "completed_at=? WHERE intake_run_id=?", (code, message, now(), str(run_id)))
            return ApplyOutcome(run_id, "REJECTED", failure_code=code)

    def record_failure(self, run_id: UUID, code: str, message: str) -> None:
        """Note a retryable apply failure; the run stays RECEIVED so a later sweep retries it."""
        with self.transaction(write=True) as db:
            db.execute("UPDATE quote_intake_runs SET failure_code=?, failure_message=? "
                       "WHERE intake_run_id=? AND status='RECEIVED' AND completed_at IS NULL",
                       (code, message, str(run_id)))

    def mark_failed(self, run_id: UUID, code: str, message: str) -> None:
        """Terminal deterministic apply failure; the run is never re-picked by the sweep."""
        with self.transaction(write=True) as db:
            db.execute("UPDATE quote_intake_runs SET status='FAILED', failure_code=?, failure_message=?, "
                       "completed_at=? WHERE intake_run_id=? AND status='RECEIVED'",
                       (code, message, now(), str(run_id)))

    def reopen_duplicate_if_retryable(self, run_id: UUID) -> bool:
        """Turn a just-created DUPLICATE run back into RECEIVED when no earlier run for the same bytes
        was APPLIED and each ended FAILED or REJECTED by a policy limit (raising the limit may now work)."""
        with self.transaction(write=True) as db:
            run = self._run(db, run_id)
            if run is None or run["status"] != "DUPLICATE" or run["checksum_sha256"] is None:
                return False
            earlier = db.execute(
                "SELECT status, failure_code FROM quote_intake_runs WHERE checksum_sha256=? "
                "AND intake_run_id<>? AND status<>'DUPLICATE'", (run["checksum_sha256"], str(run_id))).fetchall()
            if not earlier or any(
                    r["status"] != "FAILED" and not (r["status"] == "REJECTED" and r["failure_code"] in POLICY_LIMIT_CODES)
                    for r in earlier):
                return False
            db.execute("UPDATE quote_intake_runs SET status='RECEIVED', completed_at=NULL WHERE intake_run_id=?",
                       (str(run_id),))
            return True

    def status_report(self, *, limit: int = 20) -> dict[str, Any]:
        """Read-only totals and the most recent runs (for the operator `status` command)."""
        with self.transaction() as db:
            totals = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("carrier_quotes", "carrier_quote_history", "quote_quarantine")}
            totals["runs_by_status"] = dict(db.execute(
                "SELECT status, count(*) FROM quote_intake_runs GROUP BY status ORDER BY status").fetchall())
            recent = [dict(row) for row in db.execute(
                "SELECT intake_run_id, original_filename, status, received_at, completed_at, "
                + ", ".join(_COUNT_COLUMNS) + ", failure_code, failure_message FROM quote_intake_runs "
                "ORDER BY received_at DESC, intake_run_id DESC LIMIT ?", (limit,))]
            return dict(totals=totals, recent_runs=recent)
