from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, delete, func, inspect, select

from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ingestion.repository import IngestionRepository
from supply_chain_analytics.ingestion.service import IngestionService
from tests.integration._database import require_integration_database


@pytest.fixture(scope="module")
def ingestion_engine() -> Iterator[Engine]:
    engine = create_database_engine()
    require_integration_database(engine)
    yield engine
    with engine.begin() as connection:
        connection.execute(
            delete(tables.ingestion_runs).where(
                tables.ingestion_runs.c.source_type == "folder"
            )
        )
        connection.execute(
            delete(tables.ingestion_files).where(
                tables.ingestion_files.c.source_type == "folder"
            )
        )
    engine.dispose()


def test_m3_migration_makes_file_id_nullable(ingestion_engine: Engine) -> None:
    columns = {
        column["name"]: column
        for column in inspect(ingestion_engine).get_columns(
            "ingestion_runs", schema="ops"
        )
    }
    assert columns["file_id"]["nullable"] is True


def test_repository_registers_new_and_duplicate_receipts(
    ingestion_engine: Engine,
) -> None:
    repository = IngestionRepository(ingestion_engine)
    checksum = hashlib.sha256(uuid4().bytes).hexdigest()
    first_run_id = uuid4()
    first = repository.create_run(
        run_id=first_run_id,
        source_identifier=f"folder:first:{checksum}",
        original_filename="first.csv",
    )
    assert first.file_id is None

    file_record, created = repository.attach_canonical_file(
        run_id=first_run_id,
        file_id=uuid4(),
        checksum_sha256=checksum,
        original_filename="first.csv",
        archived_path=f"archive/2026/10/{checksum}__first.csv",
        file_size_bytes=10,
    )
    assert created
    retried_record, retried_created = repository.attach_canonical_file(
        run_id=first_run_id,
        file_id=uuid4(),
        checksum_sha256=checksum,
        original_filename="first.csv",
        archived_path=f"archive/2026/10/{checksum}__first.csv",
        file_size_bytes=10,
    )
    assert retried_created
    assert retried_record.file_id == file_record.file_id

    duplicate_run_id = uuid4()
    repository.create_run(
        run_id=duplicate_run_id,
        source_identifier=f"folder:second:{checksum}",
        original_filename="second.csv",
        file_id=file_record.file_id,
    )
    repository.update_run(
        duplicate_run_id,
        status="DUPLICATE",
        file_id=file_record.file_id,
        terminal=True,
    )

    with ingestion_engine.connect() as connection:
        duplicate = connection.execute(
            select(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == duplicate_run_id
            )
        ).mappings().one()
        assert duplicate.status == "DUPLICATE"
        assert duplicate.original_filename == "second.csv"
        assert duplicate.duplicate_row_count is None


def test_real_service_registers_one_received_and_later_duplicate(
    ingestion_engine: Engine, tmp_path: Path
) -> None:
    settings = Settings(
        _env_file=None,
        input_folder=tmp_path / "inbox",
        archive_folder=tmp_path / "archive",
        rejected_folder=tmp_path / "rejected",
        log_folder=tmp_path / "logs",
        file_stability_interval_seconds=0.01,
        file_stability_required_checks=2,
        file_stability_timeout_seconds=1,
    )
    elapsed = 0.0

    def clock() -> float:
        return elapsed

    def sleeper(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    service = IngestionService(
        settings,
        IngestionRepository(ingestion_engine),
        clock=clock,
        sleeper=sleeper,
    )
    service.ensure_directories()
    first_path = settings.input_folder / "first.csv"
    first_path.write_bytes(b"a,b\n1,2\n")
    first = service.process(first_path)
    second_path = settings.input_folder / "second.csv"
    second_path.write_bytes(b"a,b\n1,2\n")
    second = service.process(second_path)

    assert first.status == "RECEIVED"
    assert first.ready_for_future_etl
    assert second.status == "DUPLICATE"
    assert not second.ready_for_future_etl
    assert first.file_id == second.file_id
    with ingestion_engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id.in_(
                    [first.run_id, second.run_id]
                )
            )
        ) == 2


def test_repository_does_not_write_analytics_tables(ingestion_engine: Engine) -> None:
    with ingestion_engine.connect() as connection:
        for table in (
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
        ):
            assert connection.scalar(select(func.count()).select_from(table)) == 0
