"""Opt-in SQLite M8 integration with short transactions around provider calls."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
from uuid import UUID

from supply_chain_analytics.ai.evidence_core import assemble_evidence
from supply_chain_analytics.ai.models import EvidenceContractError, EvidenceSnapshot
from supply_chain_analytics.ai.generation_core import AIInsightServiceCore, InsightProvider
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

READY = ('ANALYTICS_READY', 'AI_PENDING', 'COMPLETED')


@dataclass(frozen=True)
class _EvidenceStore(SQLiteOperationalStore):
    connection: sqlite3.Connection | None = None

    @contextmanager
    def transaction(self, *, write: bool = False):
        if write or self.connection is None or not self.connection.in_transaction:
            raise RuntimeError('Evidence snapshot is read-only or closed')
        yield self.connection


def build_sqlite_evidence(
    store: SQLiteOperationalStore, run_id: UUID, filters: AnalyticsFilters,
) -> EvidenceSnapshot:
    """Collect eligibility, all M6 aggregates and bounded DQ in one read snapshot."""
    with store.transaction() as db:
        status = db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?',
                            (str(run_id),)).fetchone()
        if status is None or status['status'] not in READY:
            raise EvidenceContractError('run is not analytics-ready')
        latest = db.execute('SELECT ingestion_run_id FROM ingestion_runs '
            'WHERE status IN (?,?,?) ORDER BY received_at DESC,ingestion_run_id DESC LIMIT 1',
            READY).fetchone()
        if latest['ingestion_run_id'] != str(run_id):
            raise EvidenceContractError('M6 cumulative snapshot belongs to the latest analytics-ready run')
        dq = db.execute('SELECT rule_code,severity,count(*) AS event_count FROM data_quality_events '
            'WHERE ingestion_run_id=? GROUP BY rule_code,severity '
            'ORDER BY event_count DESC,rule_code,severity LIMIT 8', (str(run_id),)).fetchall()
        borrowed = _EvidenceStore(store.path, store.root, store.scratch_root,
                                  store.journal_mode, store.busy_timeout_ms, db)
        return assemble_evidence(run_id, filters, SQLiteKPIService(borrowed),
                                 tuple(tuple(row) for row in dq))


class SQLiteAIInsightService(AIInsightServiceCore):
    """Reuse M8 provider, validation, identity and safe outcome handling unchanged.

    The evidence reader closes before the transactional claim; claim commits
    before inference. Failed/expired attempts retain audit history; successful
    request identities are reused by the existing SQLite repository.
    """

    def __init__(
        self, store: SQLiteOperationalStore, *, settings: Settings | None = None,
        provider: InsightProvider | None = None,
        repository: SQLiteAIInsightRepository | None = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._provider = provider
        self._repository = repository or SQLiteAIInsightRepository(store)

    def _run_status(self, run_id: UUID) -> str | None:
        with self._store.transaction() as db:
            row = db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?',
                             (str(run_id),)).fetchone()
            return row['status'] if row else None

    def _build_evidence(self, run_id: UUID, filters: AnalyticsFilters) -> EvidenceSnapshot:
        return build_sqlite_evidence(self._store, run_id, filters)
