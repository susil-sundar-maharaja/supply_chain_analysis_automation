"""SQLite AI lifecycle persistence; no provider requests or KPI calculation."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from supply_chain_analytics.ai.repository import (
    LEASE_SECONDS, MAX_FILTERED_VARIANTS, _utc_now, _unfiltered_hash, _record,
)
from supply_chain_analytics.ai.models import (
    ClaimDisposition, ClaimResult, GenerationContractError, EvidenceSnapshot,
    GenerationRequestIdentity, PersistedGenerationRecord, TokenUsage,
    GenerationStatus, SafeErrorCode, ValidatedInsight, jsonb_text_bytes,
)
from supply_chain_analytics.database.sqlite_storage import encode_utc
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, insert, json_text


def record(row):
    if row is None:
        return None
    values = dict(row)
    for key in ('generation_id', 'ingestion_run_id'):
        values[key] = UUID(values[key])
    for key in ('created_at', 'started_at', 'lease_expires_at', 'finished_at'):
        if values[key] is not None:
            values[key] = datetime.fromisoformat(values[key].replace('Z', '+00:00'))
    for key in ('evidence_snapshot', 'validated_output'):
        if values[key] is not None:
            values[key] = json.loads(values[key])
    return _record(SimpleNamespace(**values))


class SQLiteAIInsightRepository:
    def __init__(self, store: SQLiteOperationalStore) -> None:
        self.store = store

    @staticmethod
    def _get(db, generation_id):
        return db.execute('SELECT * FROM ai_insight_generations WHERE generation_id=?', (str(generation_id),)).fetchone()

    def get(self, generation_id: UUID) -> PersistedGenerationRecord | None:
        with self.store.transaction() as db:
            return record(self._get(db, generation_id))

    def history(self, run_id: UUID) -> tuple[PersistedGenerationRecord, ...]:
        with self.store.transaction() as db:
            return tuple(record(row) for row in db.execute('SELECT * FROM ai_insight_generations WHERE ingestion_run_id=? ORDER BY created_at DESC,generation_id DESC', (str(run_id),)))

    @staticmethod
    def _automatic(db, run_id):
        return db.execute("SELECT * FROM ai_insight_generations WHERE ingestion_run_id=? AND filter_hash=? ORDER BY CASE status WHEN 'SUCCEEDED' THEN 0 WHEN 'PENDING' THEN 1 ELSE 2 END,created_at DESC LIMIT 1", (str(run_id), _unfiltered_hash())).fetchone()

    def automatic_attempt(self, run_id: UUID) -> PersistedGenerationRecord | None:
        with self.store.transaction() as db:
            return record(self._automatic(db, run_id))

    def claim(self, snapshot: EvidenceSnapshot, identity: GenerationRequestIdentity, *, now: datetime | None = None, automatic: bool = False) -> ClaimResult:
        current = _utc_now(now)
        if (snapshot.associated_run_id != identity.run_id or snapshot.filter_hash != identity.filter_hash or
                snapshot.evidence_hash != identity.evidence_hash):
            raise GenerationContractError('request identity does not match evidence')
        if len(snapshot.canonical_bytes) > 16384:
            raise GenerationContractError('evidence exceeds persistence limit')
        with self.store.transaction(write=True) as db:
            row = db.execute('SELECT status FROM ingestion_runs WHERE ingestion_run_id=?', (str(identity.run_id),)).fetchone()
            if row is None or row['status'] not in {'ANALYTICS_READY','AI_PENDING','COMPLETED'}:
                raise GenerationContractError('run is not analytics-ready')
            if automatic:
                prior = self._automatic(db, identity.run_id)
                if prior:
                    disposition = {'SUCCEEDED': ClaimDisposition.REUSED_SUCCESS,
                                   'PENDING': ClaimDisposition.REUSED_PENDING, 'FAILED': ClaimDisposition.REUSED_FAILURE}
                    return ClaimResult(disposition[prior['status']], record(prior))
            rows = db.execute('SELECT * FROM ai_insight_generations WHERE request_key=? ORDER BY generation_no DESC', (identity.request_key,)).fetchall()
            for row in rows:
                if row['status'] == 'SUCCEEDED':
                    return ClaimResult(ClaimDisposition.REUSED_SUCCESS, record(row))
            pending = next((row for row in rows if row['status'] == 'PENDING'), None)
            if pending:
                saved = record(pending)
                if saved.lease_expires_at > current:
                    return ClaimResult(ClaimDisposition.REUSED_PENDING, saved)
                db.execute("UPDATE ai_insight_generations SET status='FAILED',finished_at=?,safe_error_code='LEASE_EXPIRED' WHERE generation_id=? AND status='PENDING'", (encode_utc(max(current,saved.started_at)), pending['generation_id']))
            if identity.filter_hash != _unfiltered_hash():
                variants = {row[0] for row in db.execute('SELECT DISTINCT filter_hash FROM ai_insight_generations WHERE ingestion_run_id=? AND filter_hash<>?', (str(identity.run_id), _unfiltered_hash()))}
                if identity.filter_hash not in variants and len(variants) >= MAX_FILTERED_VARIANTS:
                    return ClaimResult(ClaimDisposition.FILTER_LIMIT_REACHED)
            generation_id = uuid4()
            number = max((row['generation_no'] for row in rows), default=0) + 1
            insert(db, 'ai_insight_generations', dict(generation_id=str(generation_id),
                ingestion_run_id=str(identity.run_id), request_key=identity.request_key,
                filter_hash=identity.filter_hash, evidence_hash=identity.evidence_hash,
                generation_no=number, status='PENDING', evidence_snapshot=json_text(snapshot.as_dict()),
                model_id=identity.model_id, prompt_version=identity.prompt_version, schema_version=identity.schema_version,
                created_at=encode_utc(current), started_at=encode_utc(current),
                lease_expires_at=encode_utc(current + timedelta(seconds=LEASE_SECONDS))))
            return ClaimResult(ClaimDisposition.CREATED, record(self._get(db, generation_id)))

    def mark_succeeded(self, generation_id: UUID, output: ValidatedInsight, usage: TokenUsage | None = None, *, now: datetime | None = None) -> PersistedGenerationRecord:
        current = _utc_now(now)
        if not isinstance(output, ValidatedInsight):
            raise GenerationContractError('successful output must be validated')
        with self.store.transaction(write=True) as db:
            row = record(self._get(db, generation_id))
            if row is None or row.status != GenerationStatus.PENDING or row.lease_expires_at <= current:
                raise GenerationContractError('generation is not active')
            output.validate_for(row.evidence_snapshot)
            serialized = output.as_dict()
            if jsonb_text_bytes(serialized) > 16384:
                raise GenerationContractError('validated output exceeds database limit')
            db.execute("UPDATE ai_insight_generations SET status='SUCCEEDED',validated_output=?,finished_at=?,prompt_tokens=?,completion_tokens=?,total_tokens=? WHERE generation_id=? AND status='PENDING'",
                (json_text(serialized), encode_utc(max(current,row.started_at)),
                 usage.prompt_tokens if usage else None, usage.completion_tokens if usage else None,
                 usage.total_tokens if usage else None, str(generation_id)))
            return record(self._get(db, generation_id))

    def mark_failed(self, generation_id: UUID, code: SafeErrorCode, *, now: datetime | None = None) -> PersistedGenerationRecord:
        current = _utc_now(now)
        if not isinstance(code, SafeErrorCode):
            raise GenerationContractError('failure code must be a safe classification')
        with self.store.transaction(write=True) as db:
            row = record(self._get(db, generation_id))
            if row is None or row.status != GenerationStatus.PENDING or row.lease_expires_at <= current:
                raise GenerationContractError('generation is not active')
            db.execute("UPDATE ai_insight_generations SET status='FAILED',safe_error_code=?,finished_at=? WHERE generation_id=? AND status='PENDING'", (code.value,encode_utc(max(current,row.started_at)),str(generation_id)))
            return record(self._get(db, generation_id))
