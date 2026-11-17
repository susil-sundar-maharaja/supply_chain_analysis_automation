"""Operator commands for transporter quotation intake (PRD 10.5; DESIGN 5, option C3).

    python -m supply_chain_analytics.quotes.cli run-once
    python -m supply_chain_analytics.quotes.cli status [--limit N]

``run-once`` takes the SQLite worker lease (refused while the folder watcher runs),
first re-applies runs left ``RECEIVED`` by a crash or a busy database, then processes
the quote inbox in (modification time, name) order. Exit codes: 0 every file reached a
final state (applied, duplicate, rejected, ignored); 1 something is left for a later
retry; 2 startup refused (another worker, storage, schema or unsafe folders).

``status`` is read-only, takes no lease and may run while the watcher runs.
Neither command ever creates or upgrades the database.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.ingestion.errors import IngestionError
from supply_chain_analytics.sqlite_ops.configuration import configured_store, startup_error_message
from supply_chain_analytics.sqlite_ops.reliability import LeasedStore, WorkerLease, WorkerOwnershipError

from .intake import QuoteIntakeService
from .repository import QuoteRepository

FINAL_STATUSES = frozenset({"APPLIED", "DUPLICATE", "REJECTED", "IGNORED"})
QUOTE_BUSY_TIMEOUT_MS = 5000


def _today() -> dt.date:
    return dt.date.today()


@dataclass
class RunOnceSummary:
    lines: list[tuple[str, str, str | None]] = field(default_factory=list)

    def add(self, name: str, status: str, code: str | None = None) -> None:
        self.lines.append((name, status, code))

    @property
    def needs_retry(self) -> bool:
        return any(status not in FINAL_STATUSES for _name, status, _code in self.lines)

    def counts(self) -> dict[str, int]:
        keys = {"APPLIED": "applied", "DUPLICATE": "duplicate", "REJECTED": "rejected", "IGNORED": "ignored"}
        result = dict.fromkeys(("applied", "duplicate", "rejected", "ignored", "retry"), 0)
        for _name, status, _code in self.lines:
            result[keys.get(status, "retry")] += 1
        return result


def _require_separate_archive(settings: Settings, store) -> None:
    archive = settings.quote_archive_folder.resolve()
    for boundary in (store.root.resolve(), store.scratch_root.resolve()):
        if archive.is_relative_to(boundary) or boundary.is_relative_to(archive):
            raise ValueError("Quote archive storage must be separate from database and scratch")


def _inbox_candidates(inbox: Path) -> list[Path]:
    found = [p for p in inbox.iterdir() if p.is_file() or p.is_symlink()]
    return sorted(found, key=lambda p: (p.lstat().st_mtime_ns, p.name))


def run_once(settings: Settings, *, today=None) -> RunOnceSummary:
    store = configured_store(settings)
    _require_separate_archive(settings, store)
    summary = RunOnceSummary()
    with WorkerLease(store) as lease:
        leased = LeasedStore(store.path, store.root, store.scratch_root, store.journal_mode,
                             QUOTE_BUSY_TIMEOUT_MS, lease)
        repository = QuoteRepository(leased)
        service = QuoteIntakeService(settings, repository, today=today or _today)
        service.ensure_directories()
        for outcome in service.apply_pending():
            summary.add(_run_name(repository, outcome.run_id), outcome.status, outcome.failure_code)
        for path in _inbox_candidates(settings.quote_input_folder):
            try:
                result = service.process_and_apply(path)
            except IngestionError as error:
                summary.add(path.name, "FAILED", str(error.code))
                continue
            code = result.outcome.failure_code if result.outcome is not None else None
            summary.add(path.name, result.status, code)
    return summary


def _run_name(repository: QuoteRepository, run_id: UUID) -> str:
    _status, record = repository.archived_file(run_id)
    return record.original_filename if record is not None else str(run_id)


def status_report(settings: Settings, *, limit: int = 20) -> dict:
    return QuoteRepository(configured_store(settings)).status_report(limit=limit)


def _print_status(report: dict) -> None:
    totals = report["totals"]
    print(f"current quotes: {totals['carrier_quotes']}")
    print(f"history rows: {totals['carrier_quote_history']}")
    print(f"quarantined rows: {totals['quote_quarantine']}")
    runs = ", ".join(f"{k}={v}" for k, v in totals["runs_by_status"].items()) or "none"
    print(f"runs by status: {runs}")
    for run in report["recent_runs"]:
        counts = (f"rows={run['source_row_count']} current={run['current_row_count']} "
                  f"history={run['file_history_row_count']} replaced={run['replaced_row_count']} "
                  f"quarantined={run['quarantined_row_count']} duplicate={run['duplicate_row_count']} "
                  f"noop={run['noop_row_count']} blank={run['blank_row_count']}"
                  if run["status"] == "APPLIED" else "")
        print(f"{run['received_at']} {run['original_filename']}: {run['status']} "
              f"{run['failure_code'] or ''} {counts}".rstrip())


def _startup_message(error: Exception) -> str:
    if isinstance(error, WorkerOwnershipError) and "Another" in str(error):
        return ("Another worker owns this database (normally the folder watcher, which already "
                "processes the quote inbox). Stop it before running run-once, or leave the files to the watcher.")
    if isinstance(error, ETLTechnicalError):
        return ("Quote folders are missing or not private. Their parent folder must exist and must not be "
                "group or world writable (for example: chmod 755 data/quotes). Nothing was processed.")
    return startup_error_message(error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transporter quotation intake (run-once) and read-only status")
    parser.add_argument("action", choices=("run-once", "status"))
    parser.add_argument("--limit", type=int, default=20, help="recent runs shown by status (1-500)")
    args = parser.parse_args(argv)
    try:
        settings = Settings()
        if args.action == "status":
            _print_status(status_report(settings, limit=max(1, min(args.limit, 500))))
            return 0
        summary = run_once(settings)
    except Exception as error:  # startup refusal: safe message, no paths or SQL
        print(_startup_message(error), file=sys.stderr)
        return 2
    for name, status, code in summary.lines:
        print(f"{name}: {status}{' ' + code if code else ''}")
    print("Quote run-once: " + " ".join(f"{k}={v}" for k, v in summary.counts().items()))
    return 1 if summary.needs_retry else 0


if __name__ == "__main__":
    raise SystemExit(main())
