from __future__ import annotations

import hashlib
import os
from pathlib import Path
from time import perf_counter
from typing import Iterator
from uuid import uuid4

import pytest
import pandas as pd
from sqlalchemy import Engine, delete, func, insert, select, text

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.loading import DataLoader
from tests.integration._database import require_integration_database


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT_ROOT / "data/sample/manufacturing_supply_chain_100k.csv"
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


@pytest.mark.skipif(
    os.getenv("RUN_M5_100K") != "1",
    reason="explicit M4-to-M5 100k verification; set RUN_M5_100K=1",
)
def test_m4_to_m5_100k_load_idempotency_fk_and_cleanup() -> None:
    engine = create_database_engine()
    require_integration_database(engine)
    run_id, file_id = uuid4(), uuid4()
    try:
        with engine.connect() as connection:
            before = {
                table.fullname: int(
                    connection.scalar(select(func.count()).select_from(table)) or 0
                )
                for table in ANALYTICS_TABLES
            }
        if any(before.values()):
            pytest.skip("M5 100k safety gate requires empty analytics tables")

        with engine.begin() as connection:
            connection.execute(
                insert(tables.ingestion_files).values(
                    file_id=file_id,
                    checksum_sha256=hashlib.sha256(run_id.bytes).hexdigest(),
                    original_filename=SAMPLE.name,
                    archived_path=SAMPLE.name,
                    file_size_bytes=SAMPLE.stat().st_size,
                    source_type="test",
                )
            )
            connection.execute(
                insert(tables.ingestion_runs).values(
                    ingestion_run_id=run_id,
                    file_id=file_id,
                    source_type="test",
                    source_identifier=f"m5-100k:{run_id}",
                    original_filename=SAMPLE.name,
                    status="RECEIVED",
                )
            )

        settings = Settings(
            _env_file=None,
            archive_folder=SAMPLE.parent,
            etl_max_quarantine_ratio=0.10,
        )
        etl_result = ETLPipeline(settings, ETLRepository(engine)).run(run_id)
        expected = {
            "analytics.customers": etl_result.accepted_dataframe["customer_id"].nunique(),
            "analytics.products": etl_result.accepted_dataframe["product_id"].nunique(),
            "analytics.suppliers": etl_result.accepted_dataframe["supplier_id"].nunique(),
            "analytics.plants": etl_result.accepted_dataframe["plant_id"].nunique(),
            "analytics.warehouses": etl_result.accepted_dataframe["warehouse_id"].nunique(),
            "analytics.carriers": etl_result.accepted_dataframe["carrier_id"].nunique(),
            "analytics.vehicles": etl_result.accepted_dataframe["vehicle_id"].nunique(),
            "analytics.orders": etl_result.accepted_dataframe["order_id"].nunique(),
            "analytics.order_lines": etl_result.accepted_dataframe["order_line_id"].nunique(),
            "analytics.production_records": etl_result.accepted_dataframe["production_order_id"].nunique(),
            "analytics.inventory_fulfillment": etl_result.accepted_dataframe["order_line_id"].nunique(),
            "analytics.shipments": etl_result.accepted_dataframe["shipment_id"].nunique(),
        }

        started = perf_counter()
        loaded = DataLoader(engine).load(etl_result)
        wall_time = perf_counter() - started
        with engine.connect() as connection:
            after = {
                table.fullname: int(
                    connection.scalar(select(func.count()).select_from(table)) or 0
                )
                for table in ANALYTICS_TABLES
            }
            assert after == {name: int(count) for name, count in expected.items()}
            orphan_counts = _orphan_counts(connection)
            assert orphan_counts == {name: 0 for name in orphan_counts}
            assert connection.scalar(
                select(tables.ingestion_runs.c.status).where(
                    tables.ingestion_runs.c.ingestion_run_id == run_id
                )
            ) == "ANALYTICS_READY"

        second = DataLoader(engine).load(etl_result)
        with engine.connect() as connection:
            after_second = {
                table.fullname: int(
                    connection.scalar(select(func.count()).select_from(table)) or 0
                )
                for table in ANALYTICS_TABLES
            }
        assert second.already_loaded
        assert after_second == after
        assert loaded.reconciliation_passed
        assert all(item.conflicts == 0 for item in loaded.table_results)
        print(
            {
                "accepted_rows": etl_result.reconciliation.accepted_rows,
                "table_counts": after,
                "inserted_total": loaded.inserted_total,
                "updated_total": loaded.updated_total,
                "existing_total": loaded.existing_total,
                "conflicts": sum(item.conflicts for item in loaded.table_results),
                "timings": loaded.timings,
                "loader_elapsed_seconds": round(loaded.elapsed_seconds, 3),
                "wall_seconds": round(wall_time, 3),
                "accepted_rows_per_second": round(
                    etl_result.reconciliation.accepted_rows / wall_time, 1
                ),
                "idempotent_rerun": second.already_loaded,
            }
        )
    finally:
        _cleanup(engine, run_id, file_id)
        engine.dispose()


def _orphan_counts(connection) -> dict[str, int]:
    checks = {
        "orders_customers": "SELECT count(*) FROM analytics.orders c LEFT JOIN analytics.customers p ON p.customer_id=c.customer_id WHERE p.customer_id IS NULL",
        "lines_orders": "SELECT count(*) FROM analytics.order_lines c LEFT JOIN analytics.orders p ON p.order_id=c.order_id WHERE p.order_id IS NULL",
        "lines_products": "SELECT count(*) FROM analytics.order_lines c LEFT JOIN analytics.products p ON p.product_id=c.product_id WHERE p.product_id IS NULL",
        "lines_suppliers": "SELECT count(*) FROM analytics.order_lines c LEFT JOIN analytics.suppliers p ON p.supplier_id=c.supplier_id WHERE p.supplier_id IS NULL",
        "production_lines": "SELECT count(*) FROM analytics.production_records c LEFT JOIN analytics.order_lines p ON p.order_line_id=c.order_line_id WHERE p.order_line_id IS NULL",
        "production_plants": "SELECT count(*) FROM analytics.production_records c LEFT JOIN analytics.plants p ON p.plant_id=c.plant_id WHERE p.plant_id IS NULL",
        "inventory_lines": "SELECT count(*) FROM analytics.inventory_fulfillment c LEFT JOIN analytics.order_lines p ON p.order_line_id=c.order_line_id WHERE p.order_line_id IS NULL",
        "inventory_warehouses": "SELECT count(*) FROM analytics.inventory_fulfillment c LEFT JOIN analytics.warehouses p ON p.warehouse_id=c.warehouse_id WHERE p.warehouse_id IS NULL",
        "shipments_lines": "SELECT count(*) FROM analytics.shipments c LEFT JOIN analytics.order_lines p ON p.order_line_id=c.order_line_id WHERE p.order_line_id IS NULL",
        "shipments_carriers": "SELECT count(*) FROM analytics.shipments c LEFT JOIN analytics.carriers p ON p.carrier_id=c.carrier_id WHERE p.carrier_id IS NULL",
        "shipments_vehicles": "SELECT count(*) FROM analytics.shipments c LEFT JOIN analytics.vehicles p ON p.vehicle_id=c.vehicle_id WHERE p.vehicle_id IS NULL",
    }
    return {name: int(connection.scalar(text(statement)) or 0) for name, statement in checks.items()}


def _cleanup(engine: Engine, run_id, file_id) -> None:
    with engine.begin() as connection:
        run = connection.execute(select(
            tables.ingestion_runs.c.file_id,
            tables.ingestion_runs.c.source_type,
            tables.ingestion_runs.c.source_identifier,
        ).where(tables.ingestion_runs.c.ingestion_run_id == run_id)).mappings().one_or_none()
        file = connection.execute(select(
            tables.ingestion_files.c.source_type,
            tables.ingestion_files.c.original_filename,
            tables.ingestion_files.c.checksum_sha256,
        ).where(tables.ingestion_files.c.file_id == file_id)).mappings().one_or_none()
        if run is None and file is None:
            return
        if (run is None or file is None or run["file_id"] != file_id
                or run["source_type"] != "test"
                or run["source_identifier"] != f"m5-100k:{run_id}"
                or file["source_type"] != "test"
                or file["original_filename"] != SAMPLE.name
                or file["checksum_sha256"] != hashlib.sha256(run_id.bytes).hexdigest()
                or connection.scalar(select(func.count()).select_from(tables.ingestion_runs)
                                     .where(tables.ingestion_runs.c.file_id == file_id)) != 1):
            raise AssertionError("M5 cleanup ownership is uncertain")
        for table in (
            tables.shipments,
            tables.inventory_fulfillment,
            tables.production_records,
            tables.order_lines,
            tables.orders,
        ):
            connection.execute(delete(table).where(table.c.ingestion_run_id == run_id))
        for table in (
            tables.customers,
            tables.products,
            tables.suppliers,
            tables.plants,
            tables.warehouses,
            tables.carriers,
            tables.vehicles,
        ):
            connection.execute(delete(table).where(table.c.first_seen_run_id == run_id))
        connection.execute(delete(tables.data_quality_events).where(tables.data_quality_events.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.quarantined_records).where(tables.quarantined_records.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id == file_id))


@pytest.mark.skipif(
    os.getenv("RUN_M10_A1_CLEANUP") != "1",
    reason="explicit small-fixture cleanup verification in m10_a1_isolated",
)
@pytest.mark.parametrize("stage", ("m5", "m6", "m7"))
def test_small_fixture_cleanup_preserves_unrelated_rows(stage: str, tmp_path: Path) -> None:
    """Exercise all three performance-test cleanup paths on the M9 schema."""
    from tests.etl.conftest import make_raw_rows
    from tests.integration import test_m6_sample_kpis, test_m7_100k

    cleanups = {
        "m5": _cleanup,
        "m6": test_m6_sample_kpis._cleanup,
        "m7": test_m7_100k._cleanup,
    }
    engine = create_database_engine()
    require_integration_database(engine)
    run_id, file_id = uuid4(), uuid4()
    control_run_id, control_file_id = uuid4(), uuid4()
    try:
        with engine.connect() as connection:
            if connection.scalar(text("SELECT current_database()")) != "m10_a1_isolated":
                pytest.fail("M10-A1 cleanup test requires m10_a1_isolated", pytrace=False)

        raw = make_raw_rows(1)
        duplicated = pd.concat((raw, raw), ignore_index=True)
        archive = tmp_path / SAMPLE.name
        duplicated.to_csv(archive, index=False)

        with engine.begin() as connection:
            connection.execute(insert(tables.ingestion_files).values(
                file_id=control_file_id,
                checksum_sha256=hashlib.sha256(control_run_id.bytes).hexdigest(),
                original_filename="unrelated.csv", archived_path="unrelated.csv",
                file_size_bytes=1, source_type="m10-control",
            ))
            connection.execute(insert(tables.ingestion_runs).values(
                ingestion_run_id=control_run_id, file_id=control_file_id,
                source_type="m10-control", source_identifier=f"control:{control_run_id}",
                original_filename="unrelated.csv", status="RECEIVED",
            ))

        def counts(connection) -> dict[str, int]:
            return {
                table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                for table in tables.metadata.tables.values()
            }

        with engine.connect() as connection:
            baseline = counts(connection)
        with engine.begin() as connection:
            connection.execute(insert(tables.ingestion_files).values(
                file_id=file_id,
                checksum_sha256=hashlib.sha256(run_id.bytes).hexdigest(),
                original_filename=SAMPLE.name, archived_path=SAMPLE.name,
                file_size_bytes=archive.stat().st_size, source_type="test",
            ))
            connection.execute(insert(tables.ingestion_runs).values(
                ingestion_run_id=run_id, file_id=file_id, source_type="test",
                source_identifier=f"{stage}-100k:{run_id}",
                original_filename=SAMPLE.name, status="RECEIVED",
            ))

        settings = Settings(_env_file=None, archive_folder=tmp_path)
        result = ETLPipeline(settings, ETLRepository(engine)).run(run_id)
        assert result.reconciliation.accepted_rows == 1
        assert result.reconciliation.removed_duplicate_rows == 1
        assert DataLoader(engine).load(result).reconciliation_passed
        with engine.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(tables.etl_checkpoints)
                                     .where(tables.etl_checkpoints.c.ingestion_run_id == run_id)) == 1
            assert connection.scalar(select(func.count()).select_from(tables.data_quality_events)
                                     .where(tables.data_quality_events.c.ingestion_run_id == run_id)) > 0
            assert connection.scalar(select(func.count()).select_from(tables.order_lines)
                                     .where(tables.order_lines.c.ingestion_run_id == run_id)) == 1

        with pytest.raises(AssertionError, match="ownership is uncertain"):
            cleanups[stage](engine, control_run_id, control_file_id)
        cleanups[stage](engine, run_id, file_id)
        cleanups[stage](engine, run_id, file_id)
        with engine.connect() as connection:
            assert counts(connection) == baseline
            assert connection.scalar(select(tables.ingestion_runs.c.ingestion_run_id)
                                     .where(tables.ingestion_runs.c.ingestion_run_id == control_run_id)) == control_run_id
        with engine.begin() as connection:
            connection.execute(delete(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == control_run_id))
            connection.execute(delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id == control_file_id))
        with engine.connect() as connection:
            assert all(value == 0 for value in counts(connection).values())
    finally:
        engine.dispose()
