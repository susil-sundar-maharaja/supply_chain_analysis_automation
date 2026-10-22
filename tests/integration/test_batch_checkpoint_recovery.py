"""O3-A database tests require an explicitly isolated, migrated PostgreSQL DB."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from supply_chain_analytics.database import tables
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.models import ETLRecoveryError, ETLTechnicalError
from supply_chain_analytics.etl.repository import ETLRepository
from tests.integration._database import require_integration_database


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_real_acl_workspace_reopens_in_new_process_with_different_hash_seed() -> None:
    configured = os.environ.get("O3A_SECURE_SCRATCH_ROOT")
    if not configured:
        pytest.skip("Set O3A_SECURE_SCRATCH_ROOT to an approved secure user-profile folder")
    root = Path(configured)
    assert root.is_absolute() and root.is_relative_to(Path.home())
    run_id = uuid4()
    workspace = spool.ScratchWorkspace.create(
        root=root, run_id=run_id, archive_identity="o3a-acl-probe.csv",
        archive_sha256="a" * 64, archive_size_bytes=1,
    )
    path = workspace.path
    workspace.close()
    code = (
        "import os; from pathlib import Path; from uuid import UUID; "
        "from supply_chain_analytics.etl.spool import ScratchWorkspace; "
        "w=ScratchWorkspace.open_existing(Path(os.environ['O3A_WORKSPACE_PATH']), "
        "root=Path(os.environ['O3A_SECURE_SCRATCH_ROOT']), "
        "run_id=UUID(os.environ['O3A_RUN_ID']), "
        "archive_identity='o3a-acl-probe.csv', archive_sha256='a'*64, "
        "archive_size_bytes=1); assert w.state == 'INCOMPLETE'; w.close()"
    )
    try:
        for seed in ("1", "67"):
            result = subprocess.run(
                [sys.executable, "-c", code],
                env={**os.environ, "PYTHONHASHSEED": seed,
                     "O3A_SECURE_SCRATCH_ROOT": str(root),
                     "O3A_WORKSPACE_PATH": str(path), "O3A_RUN_ID": str(run_id)},
                capture_output=True, text=True, timeout=60, check=False,
            )
            assert result.returncode == 0, result.stderr
    finally:
        recovered = spool.ScratchWorkspace.open_existing(
            path, root=root, run_id=run_id, archive_identity="o3a-acl-probe.csv",
            archive_sha256="a" * 64, archive_size_bytes=1,
        )
        recovered.discard_owned(require_incomplete=True)


@pytest.fixture
def isolated_engine():
    url = os.environ.get("O3A_ISOLATED_DATABASE_URL")
    if not url:
        pytest.skip("Set O3A_ISOLATED_DATABASE_URL to a migrated disposable database")
    if os.environ.get("DATABASE_URL") != url:
        pytest.fail("DATABASE_URL and O3A_ISOLATED_DATABASE_URL must match", pytrace=False)
    try:
        database_name = make_url(url).database
    except Exception:
        pytest.fail("O3-A isolated database URL is invalid", pytrace=False)
    if not database_name or not database_name.startswith("o3a_test_"):
        pytest.fail("O3-A tests refuse a URL outside the o3a_test_ namespace", pytrace=False)
    engine = create_engine(url)
    require_integration_database(engine)
    with engine.connect() as connection:
        database_name = connection.scalar(text("SELECT current_database()"))
        if not database_name.startswith("o3a_test_"):
            engine.dispose()
            pytest.fail("O3-A tests refuse a database outside the o3a_test_ namespace", pytrace=False)
        column = connection.scalar(text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'ops' "
            "AND table_name = 'etl_checkpoints' AND column_name = 'invalid_mask_order'"
        ))
        if column != 1:
            engine.dispose()
            pytest.fail("O3-A migration must be applied to the isolated test database", pytrace=False)
    yield engine
    engine.dispose()


def test_oversized_source_never_persists_partial_evidence(
    batch_case, isolated_engine, raw_factory,
) -> None:
    pipeline, run_id = batch_case
    archive = pipeline.settings.archive_folder / "o3a.csv"
    raw = raw_factory(5)
    raw.at[6, "delay_reason"] = "x" * (64 * 1024)
    raw.to_csv(archive, index=False)
    data = archive.read_bytes()
    with isolated_engine.begin() as connection:
        file_id = connection.scalar(select(tables.ingestion_runs.c.file_id).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        ))
        connection.execute(update(tables.ingestion_files).where(
            tables.ingestion_files.c.file_id == file_id
        ).values(checksum_sha256=hashlib.sha256(data).hexdigest(), file_size_bytes=len(data)))
    with pytest.raises(ETLTechnicalError) as caught:
        pipeline.prepare(run_id)
    assert caught.value.code == "CSV_RECORD_TOO_LARGE"
    with isolated_engine.connect() as connection:
        assert connection.scalar(select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )) == "RECEIVED"
        for table in (tables.etl_checkpoints, tables.data_quality_events, tables.quarantined_records):
            assert connection.scalar(select(func.count()).select_from(table).where(
                table.c.ingestion_run_id == run_id
            )) == 0


@pytest.fixture
def batch_case(isolated_engine, tmp_path, monkeypatch, raw_factory, etl_settings):
    monkeypatch.setattr(spool, "_prepare_root", lambda root: (Path(root).mkdir(exist_ok=True), Path(root))[1])
    monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
    monkeypatch.setattr(spool, "_verify_ntfs", lambda path: None)
    etl_settings.archive_folder.mkdir(exist_ok=True)
    path = etl_settings.archive_folder / "o3a.csv"
    raw = raw_factory(10)
    raw.at[2, "ordered_quantity"] = "bad"
    raw.to_csv(path, index=False)
    data = path.read_bytes()
    run_id, file_id = uuid4(), uuid4()
    with isolated_engine.begin() as connection:
        connection.execute(insert(tables.ingestion_files).values(
            file_id=file_id, checksum_sha256=hashlib.sha256(data).hexdigest(),
            original_filename="o3a.csv", archived_path="archive/o3a.csv",
            file_size_bytes=len(data), source_type="folder",
        ))
        connection.execute(insert(tables.ingestion_runs).values(
            ingestion_run_id=run_id, file_id=file_id, source_type="folder",
            source_identifier=f"o3a-test:{run_id}", original_filename="o3a.csv",
            status="RECEIVED",
        ))
    settings = etl_settings.model_copy(update={"etl_scratch_folder": tmp_path / "scratch"})
    pipeline = BatchETLPipeline(settings, ETLRepository(isolated_engine))
    yield pipeline, run_id
    with isolated_engine.begin() as connection:
        connection.execute(delete(tables.data_quality_events).where(tables.data_quality_events.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.quarantined_records).where(tables.quarantined_records.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id == file_id))


def test_bounded_commit_replay_and_retry_are_idempotent(batch_case, isolated_engine) -> None:
    pipeline, run_id = batch_case
    prepared = pipeline.prepare(run_id)
    try:
        pipeline.repository.persist_batch_result(prepared)
        with isolated_engine.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
                tables.etl_checkpoints.c.ingestion_run_id == run_id
            )) == 1
            assert connection.scalar(select(func.count()).select_from(tables.data_quality_events).where(
                tables.data_quality_events.c.ingestion_run_id == run_id
            )) == prepared.checkpoint.dq_event_count
            persisted_order = connection.execute(select(tables.data_quality_events.c.rule_code).where(
                tables.data_quality_events.c.ingestion_run_id == run_id
            ).order_by(tables.data_quality_events.c.event_id)).scalars().all()
            assert persisted_order == [event.rule_code.value for event in prepared.iter_events()]
            indexes = {row[0] for row in connection.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'ops'"
            ))}
            assert {"ix_data_quality_events_run_event_id", "ix_quarantined_records_run_quarantine_id"} <= indexes
        replayed = pipeline.reconstruct(run_id)
        try:
            assert replayed.checkpoint == prepared.checkpoint
        finally:
            replayed.close()
    finally:
        prepared.close()


def test_tampered_persisted_event_fails_recovery(batch_case, isolated_engine) -> None:
    pipeline, run_id = batch_case
    prepared = pipeline.prepare(run_id)
    try:
        with isolated_engine.begin() as connection:
            first = connection.execute(select(tables.data_quality_events.c.event_id, tables.data_quality_events.c.message)
                                       .where(tables.data_quality_events.c.ingestion_run_id == run_id)
                                       .order_by(tables.data_quality_events.c.event_id).limit(1)).one()
            connection.execute(update(tables.data_quality_events).where(
                tables.data_quality_events.c.event_id == first.event_id
            ).values(message="tampered"))
        try:
            with pytest.raises(ETLRecoveryError) as caught:
                pipeline.reconstruct(run_id)
            assert caught.value.code == "DQ_EVIDENCE_MISMATCH"
        finally:
            with isolated_engine.begin() as connection:
                connection.execute(update(tables.data_quality_events).where(
                    tables.data_quality_events.c.event_id == first.event_id
                ).values(message=first.message))
    finally:
        prepared.close()


def test_interrupted_transaction_rolls_back_and_retry_rebuilds(batch_case, isolated_engine, monkeypatch) -> None:
    pipeline, run_id = batch_case
    original = pipeline.repository._insert_batch_events

    def interrupted(*args):
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(pipeline.repository, "_insert_batch_events", interrupted)
    with pytest.raises(ETLTechnicalError, match="outcome is uncertain"):
        pipeline.prepare(run_id)
    with isolated_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
            tables.etl_checkpoints.c.ingestion_run_id == run_id
        )) == 0
        assert connection.scalar(select(func.count()).select_from(tables.data_quality_events).where(
            tables.data_quality_events.c.ingestion_run_id == run_id
        )) == 0
    monkeypatch.setattr(pipeline.repository, "_insert_batch_events", original)
    retried = pipeline.prepare(run_id)
    try:
        assert retried.checkpoint.dq_event_count > 0
    finally:
        retried.close()


def test_lost_commit_acknowledgement_reads_back_exact_evidence(batch_case, isolated_engine) -> None:
    pipeline, run_id = batch_case
    source = pipeline.repository.load_input(run_id)
    assert pipeline.repository.begin_batch_validation(run_id) == "VALIDATING"
    handoff = pipeline._build(source, pipeline.settings.archive_folder / "o3a.csv",
                              process_mask_order())

    class LostAcknowledgement:
        def __init__(self, engine):
            self.engine = engine

        @contextmanager
        def begin(self):
            with self.engine.begin() as connection:
                yield connection
            raise RuntimeError("commit acknowledgement lost")

        def connect(self):
            return self.engine.connect()

    try:
        pipeline.repository.engine = LostAcknowledgement(isolated_engine)
        pipeline.repository.persist_batch_result(handoff)
        with isolated_engine.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
                tables.etl_checkpoints.c.ingestion_run_id == run_id
            )) == 1
        replay = pipeline.reconstruct(run_id)
        replay.close()
    finally:
        pipeline.repository.engine = isolated_engine
        handoff.close()


@pytest.mark.parametrize("order", [None, ["ordered_quantity"] * 43])
def test_database_refuses_incomplete_v2_mask_metadata(batch_case, isolated_engine, order) -> None:
    _, run_id = batch_case
    with pytest.raises(IntegrityError):
        with isolated_engine.begin() as connection:
            connection.execute(insert(tables.etl_checkpoints).values(
                ingestion_run_id=run_id,
                accepted_sha256="a" * 64, dq_sha256="b" * 64,
                transformation_version="m4-v2:" + "c" * 64 + ":" + "d" * 64,
                settings_sha256="e" * 64, invalid_mask_order=order,
                batch_status="READY_FOR_LOADING", source_row_count=0,
                accepted_row_count=0, quarantined_row_count=0,
                duplicate_row_count=0, dq_event_count=0,
            ))
