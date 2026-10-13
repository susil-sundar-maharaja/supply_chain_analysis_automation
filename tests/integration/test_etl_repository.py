from __future__ import annotations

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
    QuarantineRecord,
    ReasonCode,
    Reconciliation,
    Severity,
)
from supply_chain_analytics.etl.repository import ETLRepository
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
    return ETLResult(
        ingestion_run_id=run_id,
        accepted_dataframe=pd.DataFrame(),
        quarantined_records=(quarantine,),
        dq_events=(event,),
        reconciliation=reconciliation,
        stage_timings_seconds={"total": 0.01},
        batch_status=BatchStatus.REJECTED,
    )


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
