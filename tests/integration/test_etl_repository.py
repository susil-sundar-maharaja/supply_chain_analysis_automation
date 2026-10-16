from __future__ import annotations

from dataclasses import replace
import hashlib
from typing import Iterator
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy import Engine, delete, func, insert, select
from sqlalchemy.exc import IntegrityError

from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.etl.models import (
    Action,
    BatchStatus,
    DQEvent,
    ETLResult,
    ETLCheckpoint,
    ETLRecoveryError,
    QuarantineRecord,
    ReasonCode,
    Reconciliation,
    Severity,
)
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.etl.checkpoint import accepted_digest, expected_evidence_digest, settings_digest, transformation_version
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.config.settings import Settings
from tests.etl.conftest import make_raw_rows
from tests.integration._database import require_integration_database


ANALYTICS_TABLES = (
    tables.customers,
    tables.products,
    tables.suppliers,
    tables.plants,
    tables.warehouses,
    tables.carriers,
    tables.vehicles,
    tables.orders,
    tables.order_lines,
    tables.production_records,
    tables.inventory_fulfillment,
    tables.shipments,
)


@pytest.fixture(scope="module")
def etl_engine() -> Iterator[Engine]:
    engine = create_database_engine()
    require_integration_database(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def registered_run(etl_engine: Engine) -> Iterator[tuple[object, object]]:
    run_id, file_id = uuid4(), uuid4()
    checksum = hashlib.sha256(run_id.bytes).hexdigest()
    with etl_engine.begin() as connection:
        connection.execute(
            insert(tables.ingestion_files).values(
                file_id=file_id,
                checksum_sha256=checksum,
                original_filename="m4-test.csv",
                archived_path="archive/2026/10/m4-test.csv",
                file_size_bytes=1,
                source_type="folder",
            )
        )
        connection.execute(
            insert(tables.ingestion_runs).values(
                ingestion_run_id=run_id,
                file_id=file_id,
                source_type="folder",
                source_identifier=f"m4-test:{run_id}",
                original_filename="m4-test.csv",
                status="RECEIVED",
            )
        )
    yield run_id, file_id
    with etl_engine.begin() as connection:
        connection.execute(
            delete(tables.etl_checkpoints).where(
                tables.etl_checkpoints.c.ingestion_run_id == run_id
            )
        )
        connection.execute(
            delete(tables.data_quality_events).where(
                tables.data_quality_events.c.ingestion_run_id == run_id
            )
        )
        connection.execute(
            delete(tables.quarantined_records).where(
                tables.quarantined_records.c.ingestion_run_id == run_id
            )
        )
        connection.execute(
            delete(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            )
        )
        connection.execute(
            delete(tables.ingestion_files).where(
                tables.ingestion_files.c.file_id == file_id
            )
        )


def _rejected_result(run_id, *, invalid_event: bool = False) -> ETLResult:
    quarantine = QuarantineRecord(
        ingestion_run_id=run_id,
        source_row_number=2,
        record_type="order_line",
        business_key="ORD9000001-01",
        raw_record={"order_line_id": "ORD9000001-01"},
        reason_code=ReasonCode.MISSING_CRITICAL_FIELD,
        reason_message="Required value is missing",
    )
    event = DQEvent(
        ingestion_run_id=run_id,
        source_row_number=2,
        record_type="" if invalid_event else "order_line",
        business_key="ORD9000001-01",
        field_name="order_id",
        rule_code=ReasonCode.MISSING_CRITICAL_FIELD,
        issue_type="missing",
        severity=Severity.ERROR,
        action=Action.QUARANTINE,
        before_value=None,
        after_value=None,
        message="Required value is missing",
    )
    reconciliation = Reconciliation(
        source_rows=1,
        accepted_rows=0,
        quarantined_rows=1,
        removed_duplicate_rows=0,
        accepted_source_rows=frozenset(),
        quarantined_source_rows=frozenset({2}),
        removed_duplicate_source_rows=frozenset(),
        error_count=1,
    )
    result = ETLResult(
        ingestion_run_id=run_id,
        accepted_dataframe=pd.DataFrame(columns=CANONICAL_COLUMNS).rename_axis("source_row_number"),
        quarantined_records=(quarantine,),
        dq_events=(event,),
        reconciliation=reconciliation,
        stage_timings_seconds={"total": 0.01},
        batch_status=BatchStatus.REJECTED,
    )
    return replace(result, checkpoint=ETLCheckpoint(
        accepted_sha256=accepted_digest(result.accepted_dataframe),
        dq_sha256=expected_evidence_digest(result),
        transformation_version=transformation_version(),
        settings_sha256=settings_digest(0.10),
    ))


def test_repository_loads_handoff_and_persists_ops_only(
    etl_engine: Engine, registered_run
) -> None:
    run_id, _ = registered_run
    repository = ETLRepository(etl_engine)
    before_analytics = {}
    with etl_engine.connect() as connection:
        for table in ANALYTICS_TABLES:
            before_analytics[table.fullname] = connection.scalar(
                select(func.count()).select_from(table)
            )

    etl_input = repository.load_input(run_id)
    assert etl_input.status == "RECEIVED"
    assert etl_input.archived_path == "archive/2026/10/m4-test.csv"
    repository.persist_result(_rejected_result(run_id))

    with etl_engine.connect() as connection:
        run = connection.execute(
            select(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            )
        ).mappings().one()
        assert run.status == "REJECTED"
        assert run.quarantined_row_count == 1
        assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
            tables.etl_checkpoints.c.ingestion_run_id == run_id
        )) == 1
        assert connection.scalar(
            select(func.count()).select_from(tables.quarantined_records).where(
                tables.quarantined_records.c.ingestion_run_id == run_id
            )
        ) == 1
        assert connection.scalar(
            select(func.count()).select_from(tables.data_quality_events).where(
                tables.data_quality_events.c.ingestion_run_id == run_id
            )
        ) == 1
        for table in ANALYTICS_TABLES:
            assert connection.scalar(select(func.count()).select_from(table)) == before_analytics[table.fullname]


def test_repository_transaction_rolls_back_all_writes(
    etl_engine: Engine, registered_run
) -> None:
    run_id, _ = registered_run
    with pytest.raises(IntegrityError):
        ETLRepository(etl_engine).persist_result(
            _rejected_result(run_id, invalid_event=True)
        )
    with etl_engine.connect() as connection:
        assert connection.scalar(
            select(tables.ingestion_runs.c.status).where(
                tables.ingestion_runs.c.ingestion_run_id == run_id
            )
        ) == "RECEIVED"
        assert connection.scalar(
            select(func.count()).select_from(tables.quarantined_records).where(
                tables.quarantined_records.c.ingestion_run_id == run_id
            )
        ) == 0
        assert connection.scalar(
            select(func.count()).select_from(tables.data_quality_events).where(
                tables.data_quality_events.c.ingestion_run_id == run_id
            )
        ) == 0
        assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
            tables.etl_checkpoints.c.ingestion_run_id == run_id
        )) == 0


def test_completed_m4_reconstructs_without_duplicate_evidence(etl_engine: Engine, registered_run, tmp_path) -> None:
    run_id, file_id = registered_run
    settings = Settings(_env_file=None, input_folder=tmp_path / "inbox", archive_folder=tmp_path / "archive",
                        rejected_folder=tmp_path / "rejected", log_folder=tmp_path / "logs")
    archive = settings.archive_folder / "2026" / "10" / "synthetic.csv"
    archive.parent.mkdir(parents=True)
    raw = make_raw_rows(10)
    raw.loc[2, "order_id"] = " "
    raw.to_csv(archive, index=False)
    with etl_engine.begin() as connection:
        connection.execute(tables.ingestion_files.update().where(tables.ingestion_files.c.file_id == file_id).values(
            archived_path="archive/2026/10/synthetic.csv",
            checksum_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
            file_size_bytes=archive.stat().st_size,
        ))
    repository = ETLRepository(etl_engine)
    pipeline = ETLPipeline(settings, repository)
    original = pipeline.run(run_id)
    assert original.batch_status == BatchStatus.READY_FOR_LOADING
    restored = pipeline.reconstruct(run_id)
    pd.testing.assert_frame_equal(restored.accepted_dataframe, original.accepted_dataframe)
    repository.persist_result(original)
    with etl_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints).where(
            tables.etl_checkpoints.c.ingestion_run_id == run_id
        )) == 1
        assert connection.scalar(select(func.count()).select_from(tables.data_quality_events).where(
            tables.data_quality_events.c.ingestion_run_id == run_id
        )) == len(original.dq_events)
        assert connection.scalar(select(func.count()).select_from(tables.quarantined_records).where(
            tables.quarantined_records.c.ingestion_run_id == run_id
        )) == len(original.quarantined_records)
    with etl_engine.begin() as connection:
        connection.execute(tables.data_quality_events.update().where(
            tables.data_quality_events.c.ingestion_run_id == run_id
        ).values(message="altered DQ evidence"))
    with pytest.raises(ETLRecoveryError) as caught:
        pipeline.reconstruct(run_id)
    assert caught.value.code == "DQ_EVIDENCE_MISMATCH"
