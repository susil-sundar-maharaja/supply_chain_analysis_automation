"""SQLite M8 service, real evidence and mocked Groq SDK; no external connections."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from streamlit.testing.v1 import AppTest

from supply_chain_analytics.ai.models import (
    ClaimDisposition, EvidenceContractError, GenerationContractError,
    GenerationRequestIdentity, GenerationStatus, SafeErrorCode,
)
from supply_chain_analytics.ai.prompts import PROMPT_VERSION, OUTPUT_SCHEMA_VERSION
from supply_chain_analytics.ai.provider import MODEL_ID
from supply_chain_analytics.ai.generation_core import GenerationOutcome
from supply_chain_analytics.dashboard import ai_adapter
from supply_chain_analytics.dashboard.app import PAGES_DIR
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.sqlite_ops import ai as repository_module
from supply_chain_analytics.sqlite_ops import ai_service as module
from supply_chain_analytics.sqlite_ops.ai import SQLiteAIInsightRepository
from supply_chain_analytics.sqlite_ops.ai_service import SQLiteAIInsightService, build_sqlite_evidence
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from tests.sqlite_storage.test_kpi import tmp_path, context, permanent, kpi_database, offline
from tests.sqlite_storage.test_dashboard import select_store
from tests.sqlite_fixture_rows import fake_provider, response, status_error


@pytest.fixture
def ready(permanent):
    store, settings, _ = permanent
    with store.transaction(write=True) as db:
        run = UUID(db.execute('SELECT ingestion_run_id FROM orders LIMIT 1').fetchone()[0])
        db.execute("UPDATE ingestion_runs SET status='ANALYTICS_READY' WHERE ingestion_run_id=?", (str(run),))
        db.execute("INSERT INTO data_quality_events(ingestion_run_id,record_type,rule_code,issue_type,severity,action) VALUES (?,'row','OUTLIER_FLAG','invalid','WARNING','FLAG')",(str(run),))
    return store, settings, run


def identity(snapshot):
    return GenerationRequestIdentity.for_snapshot(snapshot,model_id=MODEL_ID,
        prompt_version=PROMPT_VERSION,schema_version=OUTPUT_SCHEMA_VERSION)


def test_generation_retrieval_dedup_restart_and_no_write_lock(ready):
    store, settings, run = ready
    provider, sdk = fake_provider(response())
    original = sdk.create
    def create(**kwargs):
        # A second writer succeeds while Groq is waiting, even in DELETE mode.
        with store.transaction(write=True) as db:
            db.execute("UPDATE ingestion_runs SET warning_count=coalesce(warning_count,0)+1 WHERE ingestion_run_id=?",(str(run),))
        return original(**kwargs)
    sdk.create = create
    service = SQLiteAIInsightService(store,provider=provider)
    result = service.generate(run)
    assert result.outcome == GenerationOutcome.SUCCEEDED
    assert result.record.validated_output
    assert len(sdk.calls) == 1
    reopened = replace(store)
    fresh = SQLiteAIInsightRepository(reopened)
    assert fresh.get(result.record.generation_id) == result.record
    assert fresh.history(run) == (result.record,)
    assert SQLiteAIInsightService(reopened,provider=provider).generate(run).record == result.record
    assert service.generate(run,automatic=True).record == result.record
    assert len(sdk.calls) == 1


@pytest.mark.parametrize('reply,code', [(status_error(401),SafeErrorCode.AUTHENTICATION),
    (status_error(429),SafeErrorCode.RATE_LIMIT),
    (response({'invalid':'payload'}),SafeErrorCode.INVALID_OUTPUT),
    (RuntimeError('private provider payload'),SafeErrorCode.PROVIDER_ERROR)])
def test_provider_failure_and_manual_retry(ready,reply,code):
    store, _, run = ready
    # Rate limits are bounded to two attempts by the existing adapter.
    provider, sdk = fake_provider(reply,reply)
    service = SQLiteAIInsightService(store,provider=provider)
    result = service.generate(run)
    assert result.outcome == GenerationOutcome.FAILED
    assert result.safe_error_code == code
    assert result.record.safe_error_code == code
    assert 'private provider payload' not in str(result.record)
    count = len(sdk.calls)
    assert service.generate(run,automatic=True).record == result.record
    assert len(sdk.calls) == count
    good, sdk2 = fake_provider(response())
    retried = SQLiteAIInsightService(store,provider=good).generate(run)
    assert retried.outcome == GenerationOutcome.SUCCEEDED
    assert retried.record.generation_no == 2
    assert len(SQLiteAIInsightRepository(store).history(run)) == 2


def test_missing_key_empty_filters_and_wrong_run(ready):
    store, settings, run = ready
    assert SQLiteAIInsightService(store,settings=settings.model_copy(update={'groq_api_key':None})).generate(run).outcome == GenerationOutcome.MISSING_KEY
    provider, sdk = fake_provider()
    service = SQLiteAIInsightService(store,provider=provider)
    assert service.generate(uuid4()).outcome == GenerationOutcome.NO_EVIDENCE
    assert service.generate(run,AnalyticsFilters(customer_ids=('absent',))).outcome == GenerationOutcome.NO_EVIDENCE
    assert not sdk.calls
    assert not SQLiteAIInsightRepository(store).history(run)
    other = uuid4()
    repo = SQLiteIngestionRepository(store)
    repo.create_run(run_id=other,source_identifier=str(other),original_filename='unit.csv')
    repo.update_run(other,status='ANALYTICS_READY')
    with pytest.raises(EvidenceContractError,match='latest'):
        build_sqlite_evidence(store,run,AnalyticsFilters())


def test_consistent_kpi_and_dq_evidence_under_wal_writer(ready,monkeypatch):
    store, settings, run = ready
    with SQLiteWorker(store,settings) as worker:
        store = worker.store
        before = build_sqlite_evidence(store,run,AnalyticsFilters())
        original = module.assemble_evidence
        def interleave(run_id,filters,service,dq):
            with store.transaction(write=True) as db:
                db.execute('UPDATE shipments SET freight_cost=freight_cost+10000')
                db.execute("UPDATE data_quality_events SET severity='ERROR'")
            return original(run_id,filters,service,dq)
        monkeypatch.setattr(module,'assemble_evidence',interleave)
        during = build_sqlite_evidence(store,run,AnalyticsFilters())
        assert during.evidence_hash == before.evidence_hash
        assert len([i for i in during.items if i.kind == 'kpi']) == 20
        monkeypatch.setattr(module,'assemble_evidence',original)
        after = build_sqlite_evidence(store,run,AnalyticsFilters())
        assert after.evidence_hash != before.evidence_hash


def test_concurrent_duplicate_claims_and_lease_restart_recovery(ready):
    store, _, run = ready
    snapshot = build_sqlite_evidence(store,run,AnalyticsFilters())
    request = identity(snapshot)
    instant = datetime.now(timezone.utc)
    def claim(_):
        return SQLiteAIInsightRepository(replace(store)).claim(snapshot,request,now=instant)
    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(executor.map(claim,range(2)))
    assert {c.disposition for c in claims} == {ClaimDisposition.CREATED,ClaimDisposition.REUSED_PENDING}
    assert len({c.record.generation_id for c in claims}) == 1
    repo = SQLiteAIInsightRepository(replace(store))
    second = repo.claim(snapshot,request,now=instant+timedelta(seconds=121))
    assert second.record.generation_no == 2
    old = repo.get(claims[0].record.generation_id)
    assert old.safe_error_code == SafeErrorCode.LEASE_EXPIRED
    with pytest.raises(GenerationContractError):
        repo.mark_failed(old.generation_id,SafeErrorCode.TIMEOUT,now=instant+timedelta(seconds=122))
    assert len(repo.history(run)) == 2


def test_service_late_response_cannot_overwrite_recovery(ready,monkeypatch):
    store, _, run = ready
    provider, sdk = fake_provider(response())
    original = sdk.create
    def expire(**kwargs):
        repo = SQLiteAIInsightRepository(store)
        pending = repo.history(run)[0]
        future = pending.lease_expires_at+timedelta(seconds=1)
        repo.claim(pending.evidence_snapshot,pending.identity,now=future)
        return original(**kwargs)
    sdk.create = expire
    assert SQLiteAIInsightService(store,provider=provider).generate(run).outcome == GenerationOutcome.STALE
    assert [r.status for r in SQLiteAIInsightRepository(store).history(run)] == [GenerationStatus.PENDING,GenerationStatus.FAILED]


def test_expiry_and_claim_insert_roll_back_together(ready,monkeypatch):
    store, _, run = ready
    snapshot = build_sqlite_evidence(store,run,AnalyticsFilters())
    repo = SQLiteAIInsightRepository(store)
    instant = datetime.now(timezone.utc)
    first = repo.claim(snapshot,identity(snapshot),now=instant).record
    insert = repository_module.insert
    def fail(*args,**kwargs):
        insert(*args,**kwargs)
        raise RuntimeError('injected after insert')
    monkeypatch.setattr(repository_module,'insert',fail)
    with pytest.raises(RuntimeError):
        repo.claim(snapshot,identity(snapshot),now=instant+timedelta(seconds=121))
    assert repo.history(run) == (first,)


def test_success_update_rollback(ready,monkeypatch):
    store, _, run = ready
    provider, sdk = fake_provider(response())
    from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
    original = SQLiteOperationalStore.transaction
    @contextmanager
    def fail_after_update(self, *, write=False):
        with original(self,write=write) as db:
            yield db
            if write and db.execute("SELECT 1 FROM ai_insight_generations WHERE status='SUCCEEDED'").fetchone():
                raise RuntimeError('injected before outcome commit')
    monkeypatch.setattr(SQLiteOperationalStore,'transaction',fail_after_update)
    with pytest.raises(Exception,match='injected'):
        SQLiteAIInsightService(store,provider=provider).generate(run)
    history = SQLiteAIInsightRepository(store).history(run)
    assert len(history) == 1 and history[0].status == GenerationStatus.PENDING
    assert history[0].validated_output is None


def test_dashboard_generation_and_persistent_history(ready,monkeypatch):
    store, settings, run = ready
    select_store(monkeypatch,store)
    provider, sdk = fake_provider(response())
    monkeypatch.setattr('supply_chain_analytics.ai.generation_core.GroqProvider',lambda key:provider)
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    app.switch_page('pages/ai_insights.py').run()
    assert not app.exception and not app.error
    app.button(key='ai_generate').click().run()
    assert not app.exception and not app.error
    assert app.success
    assert len(sdk.calls) == 1
    history = ai_adapter.read_history(run)
    assert len(history) == 1 and history[0].status == GenerationStatus.SUCCEEDED
    assert ai_adapter.read_generation(history[0].generation_id) == history[0]
    app.button(key='ai_generate').click().run()
    assert not app.exception and len(sdk.calls) == 1
    fresh = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    fresh.switch_page('pages/ai_insights.py').run()
    assert not fresh.exception and not fresh.error
    assert any('Successful' in item.value and 'attempt 1' in item.value for item in fresh.text)


def test_evidence_passes_existing_provider_allowlist(ready):
    from supply_chain_analytics.ai.prompts import validate_evidence
    store, _, run = ready
    snapshot = build_sqlite_evidence(store,run,AnalyticsFilters())
    validate_evidence(snapshot,run)


def test_pending_claim_skips_provider_after_service_restart(ready):
    store, _, run = ready
    snapshot = build_sqlite_evidence(store,run,AnalyticsFilters())
    repo = SQLiteAIInsightRepository(store)
    first = repo.claim(snapshot,identity(snapshot)).record
    provider, sdk = fake_provider()
    result = SQLiteAIInsightService(replace(store),provider=provider).generate(run)
    assert result.outcome == GenerationOutcome.PENDING and result.record == first
    assert not sdk.calls and repo.history(run) == (first,)


def test_filter_variant_limit_preserves_history(ready):
    store, _, run = ready
    repo = SQLiteAIInsightRepository(store)
    for n in range(5):
        filters = AnalyticsFilters(customer_ids=('C1',f'absent-{n}'))
        snapshot = build_sqlite_evidence(store,run,filters)
        repo.claim(snapshot,identity(snapshot))
    provider, sdk = fake_provider()
    result = SQLiteAIInsightService(store,provider=provider).generate(
        run,AnalyticsFilters(customer_ids=('C1','absent-6')))
    assert result.outcome == GenerationOutcome.FILTER_LIMIT_REACHED
    assert len(repo.history(run)) == 5 and not sdk.calls


def test_failed_dashboard_history_without_key(ready,monkeypatch):
    store, _, run = ready
    provider, sdk = fake_provider(status_error(401))
    result = SQLiteAIInsightService(store,provider=provider).generate(run)
    select_store(monkeypatch,store)
    app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'),default_timeout=30).run()
    app.switch_page('pages/ai_insights.py').run()
    assert not app.exception and not app.error
    assert result.record in ai_adapter.read_history(run)
    assert any('failed' in item.value.lower() for item in app.info)
    assert any('attempt 1' in item.value for item in app.text)
