"""Short, secure transactions on the already initialized S5-A database."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

from supply_chain_analytics.database.sqlite_storage import open_database, encode_utc
from supply_chain_analytics.database.sqlite_schema import OPERATIONAL_TABLES
from supply_chain_analytics.ai.models import canonical_json


class OperationalConflict(ValueError):
    """A retry conflicts with previously committed authoritative metadata."""


def now() -> str:
    return encode_utc(datetime.now(timezone.utc))


def json_text(value: Any) -> str:
    return canonical_json(value)


def insert(db, table, values):
    if table not in OPERATIONAL_TABLES or any(not re.fullmatch(r'[a-z_][a-z_0-9]*', key) for key in values):
        raise ValueError('Invalid operational insert identifiers')
    names = ','.join(values)
    return db.execute(f'INSERT INTO {table} ({names}) VALUES ({",".join("?" for _ in values)})', tuple(values.values()))


def update_run(db, run_id, values):
    allowed = {'status','file_id','started_at','completed_at','source_row_count','accepted_row_count',
               'quarantined_row_count','duplicate_row_count','warning_count','error_count',
               'failure_code','failure_message'}
    if not values or not set(values) <= allowed:
        raise ValueError('Invalid run update')
    cursor = db.execute('UPDATE ingestion_runs SET ' + ','.join(f'{key}=?' for key in values) +
                        ' WHERE ingestion_run_id=?', (*values.values(), str(run_id)))
    if cursor.rowcount != 1:
        raise OperationalConflict('Run does not exist')


@dataclass(frozen=True)
class SQLiteOperationalStore:
    path: Path
    root: Path
    scratch_root: Path
    journal_mode: str = "DELETE"
    busy_timeout_ms: int = 5000

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = open_database(self.path, root=self.root, scratch_root=self.scratch_root, read_only=not write,
                           journal_mode=self.journal_mode, busy_timeout_ms=self.busy_timeout_ms)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        finally:
            db.close()
