"""Shared helpers for quote DB tests: private temporary SQLite and folders only."""

from __future__ import annotations

import datetime as _dt
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database.sqlite_storage import initialize_database
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

HEADER = [
    "carrier_id", "customer_id", "origin", "destination", "rate_per_kg_inr",
    "extra_charges_per_kg_inr", "extra_charges_note", "quote_date",
]
TODAY = _dt.date(2026, 11, 17)


@dataclass(frozen=True)
class QuoteEnv:
    store: SQLiteOperationalStore
    settings: Settings
    base: Path


def make_quote_env(base: Path, **overrides) -> QuoteEnv:
    """Fresh revision-2 database and private shipment/quote folders under ``base``."""
    base.chmod(0o700)
    root, scratch = base / "permanent", base / "scratch"
    store = SQLiteOperationalStore(root / "business.sqlite", root, scratch)
    initialize_database(store.path, root=root, scratch_root=scratch)
    archive = base / "archive"
    archive.mkdir(mode=0o700)
    quotes = base / "quotes"
    quotes.mkdir(mode=0o700)
    values = dict(
        _env_file=None, DATABASE_URL=None, archive_folder=archive,
        input_folder=base / "inbox", rejected_folder=base / "rejected",
        log_folder=base / "logs", etl_scratch_folder=scratch, etl_source_chunk_rows=5000,
        etl_max_quarantine_ratio=.1, automatic_ai_generation=False,
        quote_input_folder=quotes / "inbox", quote_archive_folder=quotes / "archive",
        quote_rejected_folder=quotes / "rejected",
        file_stability_interval_seconds=.001, file_stability_required_checks=2,
        file_stability_timeout_seconds=2,
    )
    values.update(overrides)
    return QuoteEnv(store, Settings(**values), base)


def load_shipments(env: QuoteEnv, rows=None) -> UUID:
    """Load shipment rows through the real M4/M5 processor (masters + shipments)."""
    from supply_chain_analytics.sqlite_ops.processing import SQLiteBatchProcessor
    from tests.sqlite_storage.test_processing import register
    run_id = register((env.store, env.settings), rows)
    SQLiteBatchProcessor(env.store, env.settings).process(run_id)
    return run_id




def received_run(repository, name: str = "CAR901_quotation.xlsx", *, seed: bytes | None = None) -> UUID:
    """A RECEIVED quote run with a registered canonical file (repository protocol only)."""
    payload = seed if seed is not None else uuid4().bytes
    checksum = hashlib.sha256(payload).hexdigest()
    run_id = uuid4()
    repository.create_run(run_id=run_id, source_identifier=f"folder:{name}:{checksum}",
                          original_filename=name)
    repository.attach_canonical_file(
        run_id=run_id, file_id=uuid4(), checksum_sha256=checksum, original_filename=name,
        archived_path=f"archive/2026/11/{checksum}__{name}", file_size_bytes=100)
    return run_id


def content(*rows, blank: int = 0):
    """WorkbookContent from rows given in HEADER order; Excel rows start at 2."""
    from supply_chain_analytics.quotes.workbook import RawRow, WorkbookContent
    return WorkbookContent(
        rows=tuple(RawRow(n, dict(zip(HEADER, row))) for n, row in enumerate(rows, start=2)),
        skipped_empty_row_count=blank)
