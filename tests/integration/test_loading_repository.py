from __future__ import annotations

import hashlib
from typing import Iterator
from uuid import UUID, uuid4

import pandas as pd
import pytest
from sqlalchemy import Engine, delete, insert, select

from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.etl.models import BatchStatus, ETLResult
from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, normalize_and_coerce
from supply_chain_analytics.loading import DataLoader, LoadConflictError, LoadContractError
from supply_chain_analytics.loading.mapper import encode_database_value
from supply_chain_analytics.loading.repository import LoadingRepository
from tests.integration._database import require_integration_database


ANALYTICS_FACTS_REVERSE = (
    tables.shipments,
    tables.inventory_fulfillment,
    tables.production_records,
    tables.order_lines,
    tables.orders,
)
ANALYTICS_MASTERS = (
    tables.customers,
    tables.products,
    tables.suppliers,
    tables.plants,
    tables.warehouses,
    tables.carriers,
    tables.vehicles,
)


@pytest.fixture(scope="module")
def loading_engine() -> Iterator[Engine]:
    engine = create_database_engine()
    require_integration_database(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def registered_batches(loading_engine: Engine):
    run_ids: list[UUID] = []
    file_ids: list[UUID] = []

    def register(result: ETLResult) -> None:
        run_id = result.ingestion_run_id
        file_id = uuid4()
        metrics = result.reconciliation
        with loading_engine.begin() as connection:
            connection.execute(
                insert(tables.ingestion_files).values(
                    file_id=file_id,
                    checksum_sha256=hashlib.sha256(run_id.bytes).hexdigest(),
                    original_filename=f"m5-{run_id}.csv",
                    archived_path=f"archive/m5-{run_id}.csv",
                    file_size_bytes=1,
                    source_type="test",
                )
            )
            connection.execute(
                insert(tables.ingestion_runs).values(
                    ingestion_run_id=run_id,
                    file_id=file_id,
                    source_type="test",
                    source_identifier=f"m5-test:{run_id}",
                    original_filename=f"m5-{run_id}.csv",
                    status="TRANSFORMING",
                    source_row_count=metrics.source_rows,
                    accepted_row_count=metrics.accepted_rows,
                    quarantined_row_count=metrics.quarantined_rows,
                    duplicate_row_count=metrics.removed_duplicate_rows,
                    warning_count=metrics.warning_count,
                    error_count=metrics.error_count,
                )
            )
        run_ids.append(run_id)
        file_ids.append(file_id)

    yield register

    if not run_ids:
        return
    with loading_engine.begin() as connection:
        for table in ANALYTICS_FACTS_REVERSE:
            connection.execute(
                delete(table).where(table.c.ingestion_run_id.in_(run_ids))
            )
        for table in ANALYTICS_MASTERS:
            connection.execute(
                delete(table).where(table.c.first_seen_run_id.in_(run_ids))
            )
        connection.execute(
            delete(tables.data_quality_events).where(
                tables.data_quality_events.c.ingestion_run_id.in_(run_ids)
            )
        )
        connection.execute(
            delete(tables.quarantined_records).where(
                tables.quarantined_records.c.ingestion_run_id.in_(run_ids)
            )
        )
        connection.execute(
            delete(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id.in_(run_ids)
            )
        )
        connection.execute(
            delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id.in_(file_ids))
        )


def make_result(token: str, *, run_id: UUID | None = None) -> ETLResult:
    run_id = run_id or uuid4()
    raw = pd.read_csv(
        "data/sample/manufacturing_supply_chain_100k.csv",
        nrows=2,
        dtype="string",
        keep_default_na=False,
        na_filter=False,
    ).loc[:, CANONICAL_COLUMNS]
    raw.index = pd.Index([2, 3], name="source_row_number")
    common = {
        "customer_id": f"CUS-{token}",
        "product_id": f"PRD-{token}",
        "supplier_id": f"SUP-{token}",
        "plant_id": f"PLT-{token}",
        "warehouse_id": f"WH-{token}",
        "carrier_id": f"CAR-{token}",
        "vehicle_id": f"VEH-{token}",
    }
    for column, value in common.items():
        raw[column] = value
    for column in (
        "customer_name",
        "customer_type",
        "product_name",
        "product_category",
        "unit_weight_kg",
        "supplier_name",
        "supplier_city",
        "supplier_lead_time_days",
        "supplier_rating",
        "plant_city",
        "warehouse_city",
        "carrier_name",
        "vehicle_type",
        "vehicle_capacity_kg",
    ):
        raw[column] = raw.loc[raw.index[0], column]
    for offset, row in enumerate(raw.index, start=1):
        order_id = f"ORD-{token}-{offset}"
        raw.loc[row, "order_id"] = order_id
        raw.loc[row, "order_line_id"] = f"{order_id}-01"
        raw.loc[row, "production_order_id"] = f"PROD-{token}-{offset}"
        raw.loc[row, "shipment_id"] = f"SHP-{token}-{offset}"
    coerced = normalize_and_coerce(raw)
    outcome = evaluate_quality(run_id, raw, coerced.dataframe, coerced.invalid_type_masks)
    assert outcome.reconciliation.is_balanced
    assert not outcome.quarantined_records
    return ETLResult(
        run_id,
        outcome.accepted_dataframe,
        outcome.quarantined_records,
        outcome.dq_events,
        outcome.reconciliation,
        outcome.stage_timings_seconds,
        BatchStatus.READY_FOR_LOADING,
    )


def clone_for_run(result: ETLResult, run_id: UUID) -> ETLResult:
    return ETLResult(
        run_id,
        result.accepted_dataframe.copy(deep=True),
        (),
        (),
        result.reconciliation,
        {},
        BatchStatus.READY_FOR_LOADING,
    )


def test_new_batch_loads_all_tables_and_same_run_is_idempotent(
    loading_engine: Engine, registered_batches
) -> None:
    result = make_result(uuid4().hex[:10])
    registered_batches(result)
    loaded = DataLoader(loading_engine).load(result)
    assert loaded.status == "ANALYTICS_READY"
    assert loaded.reconciliation_passed
    assert len(loaded.table_results) == 12
    assert all(item.conflicts == 0 and item.is_reconciled for item in loaded.table_results)

    second = DataLoader(loading_engine).load(result)
    assert second.already_loaded
    assert second.inserted_total == 0
    with loading_engine.connect() as connection:
        run = connection.execute(
            select(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id
            )
        ).mappings().one()
        assert run.status == "ANALYTICS_READY"
        assert run.completed_at is None
        inventory_id = connection.scalar(
            select(tables.inventory_fulfillment.c.inventory_record_id).where(
                tables.inventory_fulfillment.c.ingestion_run_id
                == result.ingestion_run_id
            )
        )
        assert inventory_id > 0


def test_conservative_master_enrichment_and_conflict(
    loading_engine: Engine, registered_batches
) -> None:
    token = uuid4().hex[:10]
    first = make_result(token)
    first.accepted_dataframe.loc[:, "customer_name"] = pd.NA
    registered_batches(first)
    DataLoader(loading_engine).load(first)

    second = clone_for_run(first, uuid4())
    second.accepted_dataframe.loc[:, "customer_name"] = "Approved Enrichment"
    registered_batches(second)
    enriched = DataLoader(loading_engine).load(second)
    customer_result = next(
        item for item in enriched.table_results if item.table_name == "analytics.customers"
    )
    assert customer_result.updated == 1

    customer_id = second.accepted_dataframe.iloc[0]["customer_id"]
    with loading_engine.connect() as connection:
        customer = connection.execute(
            select(tables.customers).where(tables.customers.c.customer_id == customer_id)
        ).mappings().one()
        assert customer.customer_name == "Approved Enrichment"
        assert customer.first_seen_run_id == first.ingestion_run_id
        assert customer.last_seen_run_id == second.ingestion_run_id

    third = clone_for_run(second, uuid4())
    third.accepted_dataframe.loc[:, "customer_name"] = pd.NA
    registered_batches(third)
    unchanged = DataLoader(loading_engine).load(third)
    customer_result = next(
        item for item in unchanged.table_results if item.table_name == "analytics.customers"
    )
    assert customer_result.existing == 1
    for table_name in (
        "analytics.orders",
        "analytics.order_lines",
        "analytics.production_records",
        "analytics.inventory_fulfillment",
        "analytics.shipments",
    ):
        assert next(
            item for item in unchanged.table_results if item.table_name == table_name
        ).existing == 2
    with loading_engine.connect() as connection:
        customer = connection.execute(
            select(tables.customers).where(tables.customers.c.customer_id == customer_id)
        ).mappings().one()
        assert customer.customer_name == "Approved Enrichment"
        assert customer.first_seen_run_id == first.ingestion_run_id
        assert customer.last_seen_run_id == third.ingestion_run_id

    fourth = clone_for_run(second, uuid4())
    fourth.accepted_dataframe.loc[:, "customer_name"] = "Conflicting Name"
    registered_batches(fourth)
    with pytest.raises(LoadConflictError):
        DataLoader(loading_engine).load(fourth)
    with loading_engine.connect() as connection:
        assert connection.scalar(
            select(tables.ingestion_runs.c.status).where(
                tables.ingestion_runs.c.ingestion_run_id == fourth.ingestion_run_id
            )
        ) == "FAILED"
        customer = connection.execute(
            select(tables.customers).where(tables.customers.c.customer_id == customer_id)
        ).mappings().one()
        assert customer.customer_name == "Approved Enrichment"
        assert customer.last_seen_run_id == third.ingestion_run_id


@pytest.mark.parametrize(
    ("table", "source_key", "source_column"),
    [
        (tables.orders, "order_id", "order_status"),
        (tables.order_lines, "order_line_id", "ordered_quantity"),
        (tables.production_records, "production_order_id", "actual_production_qty"),
        (tables.inventory_fulfillment, "order_line_id", "opening_stock"),
        (tables.shipments, "shipment_id", "freight_cost"),
    ],
)
def test_changed_existing_fact_fails_without_overwrite(
    loading_engine: Engine, registered_batches, table, source_key: str, source_column: str
) -> None:
    first = make_result(uuid4().hex[:10])
    registered_batches(first)
    DataLoader(loading_engine).load(first)
    second = clone_for_run(first, uuid4())
    row_index = second.accepted_dataframe.index[0]
    original_value = first.accepted_dataframe.loc[row_index, source_column]
    replacement = "M5-CONFLICT" if source_column == "order_status" else original_value + 1
    second.accepted_dataframe.loc[row_index, source_column] = replacement
    registered_batches(second)
    with pytest.raises(LoadConflictError):
        DataLoader(loading_engine).load(second)

    business_key = first.accepted_dataframe.iloc[0][source_key]
    with loading_engine.connect() as connection:
        row = connection.execute(
            select(table).where(table.c[source_key] == business_key)
        ).mappings().one()
        assert row[source_column] == encode_database_value(
            table.name, source_column, original_value
        )
        assert row.ingestion_run_id == first.ingestion_run_id


class FailAfterFirstMergeRepository(LoadingRepository):
    def _merge(self, connection, spec) -> None:
        super()._merge(connection, spec)
        if spec.name == "customers":
            raise LoadContractError("FORCED_TEST_FAILURE", "Forced failure after first merge")


def test_failure_rolls_back_partial_merge_and_loading_state(
    loading_engine: Engine, registered_batches
) -> None:
    result = make_result(uuid4().hex[:10])
    registered_batches(result)
    customer_id = result.accepted_dataframe.iloc[0]["customer_id"]
    with pytest.raises(LoadContractError):
        DataLoader(loading_engine, FailAfterFirstMergeRepository()).load(result)
    with loading_engine.connect() as connection:
        assert connection.scalar(
            select(tables.customers.c.customer_id).where(
                tables.customers.c.customer_id == customer_id
            )
        ) is None
        run = connection.execute(
            select(tables.ingestion_runs).where(
                tables.ingestion_runs.c.ingestion_run_id == result.ingestion_run_id
            )
        ).mappings().one()
        assert run.status == "FAILED"
        assert run.failure_code == "FORCED_TEST_FAILURE"
