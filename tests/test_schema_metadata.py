from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from supply_chain_analytics.database.metadata import NAMING_CONVENTION, metadata
from supply_chain_analytics.database import tables


EXPECTED_TABLES = {
    "ops.ingestion_files",
    "ops.ingestion_runs",
    "ops.etl_checkpoints",
    "ops.quarantined_records",
    "ops.data_quality_events",
    "ops.ai_insight_generations",
    "analytics.customers",
    "analytics.products",
    "analytics.suppliers",
    "analytics.plants",
    "analytics.warehouses",
    "analytics.carriers",
    "analytics.vehicles",
    "analytics.orders",
    "analytics.order_lines",
    "analytics.production_records",
    "analytics.inventory_fulfillment",
    "analytics.shipments",
}


def test_metadata_contains_approved_tables() -> None:
    assert set(metadata.tables) == EXPECTED_TABLES
    assert {table.schema for table in metadata.tables.values()} == {"ops", "analytics"}


def test_metadata_has_stable_naming_convention() -> None:
    assert metadata.naming_convention == NAMING_CONVENTION
    assert set(NAMING_CONVENTION) == {"pk", "fk", "uq", "ck", "ix"}


def test_business_and_internal_primary_keys() -> None:
    expected = {
        tables.ingestion_files: ["file_id"],
        tables.ingestion_runs: ["ingestion_run_id"],
        tables.etl_checkpoints: ["ingestion_run_id"],
        tables.quarantined_records: ["quarantine_id"],
        tables.data_quality_events: ["event_id"],
        tables.ai_insight_generations: ["generation_id"],
        tables.customers: ["customer_id"],
        tables.products: ["product_id"],
        tables.suppliers: ["supplier_id"],
        tables.plants: ["plant_id"],
        tables.warehouses: ["warehouse_id"],
        tables.carriers: ["carrier_id"],
        tables.vehicles: ["vehicle_id"],
        tables.orders: ["order_id"],
        tables.order_lines: ["order_line_id"],
        tables.production_records: ["production_order_id"],
        tables.inventory_fulfillment: ["inventory_record_id"],
        tables.shipments: ["shipment_id"],
    }

    for table, columns in expected.items():
        assert [column.name for column in table.primary_key.columns] == columns


def test_foreign_keys_are_fully_schema_qualified() -> None:
    for table in metadata.tables.values():
        for constraint in table.constraints:
            if isinstance(constraint, ForeignKeyConstraint):
                for element in constraint.elements:
                    assert element.target_fullname.count(".") == 2


def test_required_unique_and_check_constraints_are_present() -> None:
    file_uniques = {
        tuple(column.name for column in constraint.columns)
        for constraint in tables.ingestion_files.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    inventory_uniques = {
        tuple(column.name for column in constraint.columns)
        for constraint in tables.inventory_fulfillment.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    check_names = {
        constraint.name
        for table in metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }

    assert ("checksum_sha256",) in file_uniques
    assert ("order_line_id",) in inventory_uniques
    assert "ck_inventory_fulfillment_available_stock_equation" in check_names
    assert "ck_inventory_fulfillment_closing_stock_equation" in check_names
    assert "ck_shipments_otif_consistency" in check_names
    assert "ck_shipments_delivery_after_pickup" in check_names
    assert "ck_production_records_defective_not_above_actual" in check_names


def test_ingestion_run_file_id_is_nullable_for_prearchive_failures() -> None:
    assert tables.ingestion_runs.c.file_id.nullable


def test_required_indexes_and_no_excluded_fields() -> None:
    index_names = {
        index.name for table in metadata.tables.values() for index in table.indexes
    }
    assert {
        "ix_ingestion_runs_status_received_at",
        "ix_data_quality_events_run_severity",
        "ix_orders_customer_order_date",
        "ix_production_records_plant_completion",
        "ix_inventory_fulfillment_warehouse_stockout",
        "ix_shipments_carrier_actual_delivery",
        "ix_shipments_otif_failure",
    } <= index_names

    all_columns = {
        column.name for table in metadata.tables.values() for column in table.columns
    }
    assert {
        "machine_id",
        "shift",
        "production_cost",
        "driver_id",
        "fuel_cost",
        "toll_cost",
        "return_id",
    }.isdisjoint(all_columns)
