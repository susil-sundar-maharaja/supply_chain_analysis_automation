from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
from importlib import import_module
from typing import Any, Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.exc import DBAPIError, IntegrityError

from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.database import tables
from tests.integration._database import require_integration_database


EXPECTED_TABLES = {
    "ops": {
        "ingestion_files",
        "ingestion_runs",
        "etl_checkpoints",
        "quarantined_records",
        "data_quality_events",
        "ai_insight_generations",
    },
    "analytics": {
        "customers",
        "products",
        "suppliers",
        "plants",
        "warehouses",
        "carriers",
        "vehicles",
        "orders",
        "order_lines",
        "production_records",
        "inventory_fulfillment",
        "shipments",
    },
}

EXPECTED_M6_VIEWS = {
    "vw_production_performance",
    "vw_inventory_health",
    "vw_delivery_performance",
    "vw_freight_cost_analysis",
}


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    engine = create_database_engine()
    require_integration_database(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_connection(db_engine: Engine) -> Iterator[Any]:
    with db_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            if transaction.is_active:
                transaction.rollback()


@contextmanager
def expect_integrity_error(connection: Any) -> Iterator[None]:
    savepoint = connection.begin_nested()
    with pytest.raises(IntegrityError):
        yield
    if savepoint.is_active:
        savepoint.rollback()


def _token() -> str:
    return uuid4().hex[:12]


def _insert_order_line(
    connection: Any,
    *,
    token: str,
    run_id: UUID,
    order_id: str,
    product_id: str,
    supplier_id: str,
) -> str:
    order_line_id = f"LINE-{token}"
    connection.execute(
        tables.order_lines.insert().values(
            order_line_id=order_line_id,
            order_id=order_id,
            product_id=product_id,
            supplier_id=supplier_id,
            ordered_quantity=10,
            unit_price=100,
            order_value=1000,
            unit_weight_kg=2,
            total_weight_kg=20,
            ingestion_run_id=run_id,
        )
    )
    return order_line_id


def _insert_valid_graph(connection: Any, token: str | None = None) -> dict[str, Any]:
    token = token or _token()
    file_id = uuid4()
    run_id = uuid4()
    checksum = hashlib.sha256(token.encode("utf-8")).hexdigest()
    ids = {
        "token": token,
        "file_id": file_id,
        "run_id": run_id,
        "checksum": checksum,
        "customer_id": f"CUS-{token}",
        "product_id": f"PRD-{token}",
        "supplier_id": f"SUP-{token}",
        "plant_id": f"PLT-{token}",
        "warehouse_id": f"WH-{token}",
        "carrier_id": f"CAR-{token}",
        "vehicle_id": f"VEH-{token}",
        "order_id": f"ORD-{token}",
        "order_line_id": f"LINE-{token}",
        "production_order_id": f"PROD-{token}",
        "shipment_id": f"SHP-{token}",
    }

    connection.execute(
        tables.ingestion_files.insert().values(
            file_id=file_id,
            checksum_sha256=checksum,
            original_filename=f"{token}.csv",
            archived_path=f"archive/{token}.csv",
            file_size_bytes=100,
            source_type="test",
        )
    )
    connection.execute(
        tables.ingestion_runs.insert().values(
            ingestion_run_id=run_id,
            file_id=file_id,
            source_type="test",
            source_identifier=f"test:{token}",
            original_filename=f"{token}.csv",
            status="TESTING",
            source_row_count=1,
            accepted_row_count=1,
            quarantined_row_count=0,
            duplicate_row_count=0,
            warning_count=0,
            error_count=0,
        )
    )

    for table, values in (
        (
            tables.customers,
            {"customer_id": ids["customer_id"], "customer_name": "Test Customer"},
        ),
        (
            tables.products,
            {
                "product_id": ids["product_id"],
                "product_name": "Test Product",
                "default_unit_weight_kg": 2,
            },
        ),
        (
            tables.suppliers,
            {
                "supplier_id": ids["supplier_id"],
                "supplier_name": "Test Supplier",
                "supplier_rating": 4.5,
            },
        ),
        (tables.plants, {"plant_id": ids["plant_id"], "plant_city": "Pune"}),
        (
            tables.warehouses,
            {"warehouse_id": ids["warehouse_id"], "warehouse_city": "Pune"},
        ),
        (
            tables.carriers,
            {"carrier_id": ids["carrier_id"], "carrier_name": "Test Carrier"},
        ),
        (
            tables.vehicles,
            {
                "vehicle_id": ids["vehicle_id"],
                "vehicle_type": "Truck",
                "vehicle_capacity_kg": 1000,
            },
        ),
    ):
        connection.execute(
            table.insert().values(
                **values,
                first_seen_run_id=run_id,
                last_seen_run_id=run_id,
            )
        )

    connection.execute(
        tables.orders.insert().values(
            order_id=ids["order_id"],
            customer_id=ids["customer_id"],
            order_date=date(2026, 1, 1),
            order_status="Completed",
            ingestion_run_id=run_id,
        )
    )
    _insert_order_line(
        connection,
        token=token,
        run_id=run_id,
        order_id=ids["order_id"],
        product_id=ids["product_id"],
        supplier_id=ids["supplier_id"],
    )
    connection.execute(
        tables.production_records.insert().values(
            production_order_id=ids["production_order_id"],
            order_line_id=ids["order_line_id"],
            plant_id=ids["plant_id"],
            planned_production_qty=12,
            actual_production_qty=11,
            actual_start_date=date(2026, 1, 2),
            actual_completion_date=date(2026, 1, 3),
            defective_quantity=1,
            downtime_minutes=0,
            ingestion_run_id=run_id,
        )
    )
    connection.execute(
        tables.inventory_fulfillment.insert().values(
            order_line_id=ids["order_line_id"],
            warehouse_id=ids["warehouse_id"],
            opening_stock=10,
            received_quantity=5,
            available_stock=15,
            dispatched_quantity=10,
            closing_stock=5,
            reorder_level=4,
            stockout_flag=False,
            ingestion_run_id=run_id,
        )
    )
    pickup = datetime(2026, 1, 4)
    connection.execute(
        tables.shipments.insert().values(
            shipment_id=ids["shipment_id"],
            order_line_id=ids["order_line_id"],
            carrier_id=ids["carrier_id"],
            vehicle_id=ids["vehicle_id"],
            origin="Pune",
            destination="Mumbai",
            distance_km=150,
            promised_delivery_date=date(2026, 1, 6),
            actual_delivery_date=date(2026, 1, 5),
            shipped_quantity=10,
            delivered_quantity=10,
            damaged_quantity=0,
            freight_cost=1000,
            pickup_timestamp=pickup,
            delivered_timestamp=pickup + timedelta(hours=20),
            on_time_flag=True,
            in_full_flag=True,
            otif_flag=True,
            vehicle_utilization_pct=2,
            ingestion_run_id=run_id,
        )
    )
    return ids


def _shipment_values(ids: dict[str, Any], token: str) -> dict[str, Any]:
    pickup = datetime(2026, 1, 4)
    return {
        "shipment_id": f"SHP-X-{token}",
        "order_line_id": ids["order_line_id"],
        "carrier_id": ids["carrier_id"],
        "vehicle_id": ids["vehicle_id"],
        "origin": "Pune",
        "destination": "Mumbai",
        "distance_km": 150,
        "shipped_quantity": 10,
        "delivered_quantity": 10,
        "damaged_quantity": 0,
        "pickup_timestamp": pickup,
        "delivered_timestamp": pickup + timedelta(hours=20),
        "on_time_flag": True,
        "in_full_flag": True,
        "otif_flag": True,
        "ingestion_run_id": ids["run_id"],
    }


def test_migration_created_expected_schemas_and_tables(db_engine: Engine) -> None:
    inspector = inspect(db_engine)
    assert {"ops", "analytics"} <= set(inspector.get_schema_names())
    for schema, expected in EXPECTED_TABLES.items():
        assert set(inspector.get_table_names(schema=schema)) == expected


def test_m6_migration_created_exact_analytical_views(db_engine: Engine) -> None:
    inspector = inspect(db_engine)
    assert set(inspector.get_view_names(schema="analytics")) == EXPECTED_M6_VIEWS


def test_database_constraints_and_indexes_exist(db_engine: Engine) -> None:
    inspector = inspect(db_engine)
    assert inspector.get_pk_constraint("order_lines", schema="analytics")[
        "constrained_columns"
    ] == ["order_line_id"]
    assert {item["name"] for item in inspector.get_unique_constraints(
        "ingestion_files", schema="ops"
    )} >= {"uq_ingestion_files_checksum_sha256"}
    assert {item["name"] for item in inspector.get_check_constraints(
        "shipments", schema="analytics"
    )} >= {
        "ck_shipments_delivery_after_pickup",
        "ck_shipments_otif_consistency",
    }
    assert {item["name"] for item in inspector.get_indexes(
        "shipments", schema="analytics"
    )} >= {
        "ix_shipments_carrier_actual_delivery",
        "ix_shipments_otif_failure",
    }
    assert {fk["referred_schema"] for fk in inspector.get_foreign_keys(
        "shipments", schema="analytics"
    )} == {"analytics", "ops"}


def test_shipment_timestamps_preserve_naive_wall_clock_schema(db_engine: Engine) -> None:
    columns = {
        column["name"]: column
        for column in inspect(db_engine).get_columns("shipments", schema="analytics")
    }
    assert columns["pickup_timestamp"]["type"].timezone is False
    assert columns["delivered_timestamp"]["type"].timezone is False


def test_timestamp_migration_guard_rejects_nonempty_shipments(db_connection: Any) -> None:
    _insert_valid_graph(db_connection)
    migration = import_module(
        "migrations.versions.c8f2a1d4e6b7_make_shipment_timestamps_timezone_naive"
    )
    savepoint = db_connection.begin_nested()
    with pytest.raises(DBAPIError, match="requires an empty analytics.shipments table"):
        db_connection.execute(migration._EMPTY_SHIPMENTS_GUARD)
    if savepoint.is_active:
        savepoint.rollback()


def test_valid_fixture_inserts_successfully(db_connection: Any) -> None:
    ids = _insert_valid_graph(db_connection)
    assert db_connection.scalar(
        select(func.count()).select_from(tables.shipments).where(
            tables.shipments.c.shipment_id == ids["shipment_id"]
        )
    ) == 1


def test_duplicate_checksum_is_rejected(db_connection: Any) -> None:
    ids = _insert_valid_graph(db_connection)
    with expect_integrity_error(db_connection):
        db_connection.execute(
            tables.ingestion_files.insert().values(
                file_id=uuid4(),
                checksum_sha256=ids["checksum"],
                original_filename="duplicate.csv",
                archived_path="archive/duplicate.csv",
                file_size_bytes=100,
                source_type="test",
            )
        )


@pytest.mark.parametrize(
    ("table", "key_name"),
    [
        (tables.order_lines, "order_line_id"),
        (tables.production_records, "production_order_id"),
        (tables.shipments, "shipment_id"),
    ],
)
def test_duplicate_transaction_keys_are_rejected(
    db_connection: Any, table: Any, key_name: str
) -> None:
    ids = _insert_valid_graph(db_connection)
    row = db_connection.execute(
        select(table).where(table.c[key_name] == ids[key_name])
    ).mappings().one()
    with expect_integrity_error(db_connection):
        db_connection.execute(table.insert().values(**row))


@pytest.mark.parametrize(
    "changes",
    [
        {"defective_quantity": 6},
        {"actual_completion_date": date(2026, 1, 4)},
    ],
)
def test_invalid_production_relationships_are_rejected(
    db_connection: Any, changes: dict[str, Any]
) -> None:
    ids = _insert_valid_graph(db_connection)
    values = {
        "production_order_id": f"PROD-BAD-{_token()}",
        "order_line_id": ids["order_line_id"],
        "plant_id": ids["plant_id"],
        "planned_production_qty": 10,
        "actual_production_qty": 5,
        "actual_start_date": date(2026, 1, 5),
        "actual_completion_date": date(2026, 1, 6),
        "defective_quantity": 1,
        "downtime_minutes": 0,
        "ingestion_run_id": ids["run_id"],
    }
    values.update(changes)
    with expect_integrity_error(db_connection):
        db_connection.execute(tables.production_records.insert().values(**values))


@pytest.mark.parametrize(
    "changes",
    [
        {"delivered_quantity": 11},
        {"damaged_quantity": 11},
        {
            "delivered_timestamp": datetime(2026, 1, 3),
        },
        {"on_time_flag": True, "in_full_flag": False, "otif_flag": True},
    ],
)
def test_invalid_shipment_relationships_are_rejected(
    db_connection: Any, changes: dict[str, Any]
) -> None:
    ids = _insert_valid_graph(db_connection)
    values = _shipment_values(ids, _token())
    values.update(changes)
    with expect_integrity_error(db_connection):
        db_connection.execute(tables.shipments.insert().values(**values))


@pytest.mark.parametrize(
    "changes",
    [
        {"available_stock": 14, "closing_stock": 4},
        {"available_stock": 15, "closing_stock": 4},
    ],
)
def test_inventory_equations_are_enforced(
    db_connection: Any, changes: dict[str, Any]
) -> None:
    ids = _insert_valid_graph(db_connection)
    token = _token()
    order_line_id = _insert_order_line(
        db_connection,
        token=token,
        run_id=ids["run_id"],
        order_id=ids["order_id"],
        product_id=ids["product_id"],
        supplier_id=ids["supplier_id"],
    )
    values = {
        "order_line_id": order_line_id,
        "warehouse_id": ids["warehouse_id"],
        "opening_stock": 10,
        "received_quantity": 5,
        "available_stock": 15,
        "dispatched_quantity": 10,
        "closing_stock": 5,
        "reorder_level": 4,
        "stockout_flag": False,
        "ingestion_run_id": ids["run_id"],
    }
    values.update(changes)
    with expect_integrity_error(db_connection):
        db_connection.execute(tables.inventory_fulfillment.insert().values(**values))


def test_negative_ingestion_run_count_is_rejected(db_connection: Any) -> None:
    ids = _insert_valid_graph(db_connection)
    with expect_integrity_error(db_connection):
        db_connection.execute(
            tables.ingestion_runs.update()
            .where(tables.ingestion_runs.c.ingestion_run_id == ids["run_id"])
            .values(error_count=-1)
        )


def test_transaction_rollback_leaves_no_partial_record(db_engine: Engine) -> None:
    marker = _token()
    file_id = uuid4()
    checksum = hashlib.sha256(marker.encode("utf-8")).hexdigest()
    with db_engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            tables.ingestion_files.insert().values(
                file_id=file_id,
                checksum_sha256=checksum,
                original_filename=f"{marker}.csv",
                archived_path=f"archive/{marker}.csv",
                file_size_bytes=1,
                source_type="test",
            )
        )
        transaction.rollback()

    with db_engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(tables.ingestion_files).where(
                tables.ingestion_files.c.file_id == file_id
            )
        ) == 0
