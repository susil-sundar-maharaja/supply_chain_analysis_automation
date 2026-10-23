"""S2-A schema tests; S2-B loader behavior belongs to a later stage."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import sqlite3
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.loading.mapper import FRAME_SPECS, NUMERIC_CONTRACTS
from supply_chain_analytics.loading.repository import DATABASE_SPECS, FK_REQUIREMENTS
from supply_chain_analytics.sqlite_poc_schema import (
    ANALYTICAL_VIEWS, BUSINESS_TABLES, configure_connection,
    connect_prototype, create_prototype_database, decode_bool, decode_date,
    decode_scaled_decimal, decode_timestamp, decode_uuid, encode_bool,
    encode_date, encode_id, encode_scaled_decimal, encode_timestamp, encode_uuid,
)


@pytest.fixture
def prototype(tmp_path):
    path = tmp_path / "business.sqlite"
    scratch = tmp_path / "dq-scratch.sqlite"
    connection = create_prototype_database(path, scratch_path=scratch)
    try:
        yield connection, path, scratch
    finally:
        connection.close()


def _insert_run(db: sqlite3.Connection, run_id: UUID) -> str:
    encoded = encode_uuid(run_id)
    db.execute(
        """INSERT INTO prototype_runs (
            ingestion_run_id, archive_identity, archive_size_bytes,
            archive_sha256, transformation_version, settings_sha256,
            accepted_sha256, dq_sha256, invalid_mask_order_json,
            source_row_count, accepted_row_count, quarantined_row_count,
            duplicate_row_count, dq_event_count
        ) VALUES (?, 'archive/fixture.csv', 42, ?, 'm4-v2:test', ?, ?, ?,
                  '[]', 1, 1, 0, 0, 0)""",
        (encoded, *("a" * 64 for _ in range(4))),
    )
    return encoded


def _insert_business_fixture(db: sqlite3.Connection) -> str:
    run = _insert_run(db, uuid4())
    for statement, values in (
        ("INSERT INTO customers VALUES (?, ?, ?, ?, ?)",
         ("C-1", "Customer", "OEM", run, run)),
        ("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)",
         ("P-1", "Product", "Category", 1_000, run, run)),
        ("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?, ?, ?)",
         ("S-1", "Supplier", "City", 3, 450, run, run)),
        ("INSERT INTO plants VALUES (?, ?, ?, ?)",
         ("PL-1", "City", run, run)),
        ("INSERT INTO warehouses VALUES (?, ?, ?, ?)",
         ("W-1", "City", run, run)),
        ("INSERT INTO carriers VALUES (?, ?, ?, ?)",
         ("CA-1", "Carrier", run, run)),
        ("INSERT INTO vehicles VALUES (?, ?, ?, ?, ?)",
         ("V-1", "Truck", 100_000, run, run)),
        ("INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
         ("O-1", "C-1", "2026-01-01", "OPEN", run)),
        ("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
         ("L-1", "O-1", "P-1", "S-1", 10, 1_250, 12_500,
          1_000, 10_000, run)),
        ("""INSERT INTO production_records VALUES
            (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         ("PR-1", "L-1", "PL-1", 10, 9, "2026-01-01",
          "2026-01-01", "2026-01-02", "2026-01-02", 1, 20, run)),
        ("""INSERT INTO inventory_fulfillment (
            order_line_id, warehouse_id, opening_stock, received_quantity,
            available_stock, dispatched_quantity, closing_stock,
            reorder_level, stockout_flag, ingestion_run_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         ("L-1", "W-1", 20, 5, 25, 10, 15, 20, 0, run)),
        ("""INSERT INTO shipments VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?, ?
        )""",
         ("SH-1", "L-1", "CA-1", "V-1", "City A", "City B", 1_200,
          "2026-01-08", "2026-01-10", "2026-01-09", 6, 6, 0,
          "DELIVERED", 10_000, 166_667,
          "2026-01-08T08:00:00.000000", "2026-01-09T08:00:00.000000",
          2_400, 2_400, 1, 1, 1, 6_000, 0, 0, None, run)),
    ):
        db.execute(statement, values)
    return run


def test_schema_matches_twelve_m5_tables_and_four_m6_views(prototype) -> None:
    db, _, _ = prototype
    objects = dict(db.execute(
        "SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ))
    assert {name for name, kind in objects.items() if kind == "table"} == {
        "prototype_runs", *BUSINESS_TABLES,
    }
    assert {name for name, kind in objects.items() if kind == "view"} == set(ANALYTICAL_VIEWS)
    assert tuple(spec.table_name for spec in FRAME_SPECS) == BUSINESS_TABLES
    assert tuple(spec.name for spec in DATABASE_SPECS) == BUSINESS_TABLES

    for spec in DATABASE_SPECS:
        columns = {row[1]: row for row in db.execute(f"PRAGMA table_info({spec.name})")}
        assert set(spec.columns) <= set(columns)
        assert columns[spec.key][5] == (0 if spec.name == "inventory_fulfillment" else 1)
        for lineage in (("first_seen_run_id", "last_seen_run_id")
                        if spec.master else ("ingestion_run_id",)):
            assert columns[lineage][3] == 1
        for table, column in NUMERIC_CONTRACTS:
            if table == spec.name:
                assert columns[column][2] == "INTEGER"
    inventory = {row[1]: row for row in db.execute(
        "PRAGMA table_info(inventory_fulfillment)"
    )}
    assert inventory["inventory_record_id"][5] == 1


def test_all_business_and_lineage_foreign_keys_exist_and_are_enforced(prototype) -> None:
    db, path, _ = prototype
    assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
    reopened = connect_prototype(path)
    try:
        assert reopened.execute("PRAGMA foreign_keys").fetchone() == (1,)
    finally:
        reopened.close()
    expected = {(child, column, parent, parent_column)
                for child, column, parent, parent_column in FK_REQUIREMENTS}
    actual = set()
    for table in BUSINESS_TABLES:
        for row in db.execute(f"PRAGMA foreign_key_list({table})"):
            actual.add((table, row[3], row[2], row[4]))
    assert len(expected) == 11
    assert expected <= actual
    assert len(actual) == 11 + 7 * 2 + 5
    run = _insert_business_fixture(db)
    for child, column, _, _ in FK_REQUIREMENTS:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"UPDATE {child} SET {column} = ?", ("missing-parent",))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE customers SET first_seen_run_id = ?", (encode_uuid(uuid4()),))
    assert db.execute("SELECT first_seen_run_id FROM customers").fetchone() == (run,)


def test_codecs_reject_rounding_overflow_and_noncanonical_values() -> None:
    run = uuid4()
    assert decode_uuid(encode_uuid(run)) == run
    assert encode_id("  Case-Sensitive  ") == "  Case-Sensitive  "
    assert decode_date(encode_date(date(2026, 2, 28))) == date(2026, 2, 28)
    stamp = datetime(2026, 1, 2, 3, 4, 5, 678901)
    assert decode_timestamp(encode_timestamp(stamp)) == stamp
    assert decode_bool(encode_bool(True)) is True
    assert encode_scaled_decimal("order_lines", "unit_price", Decimal("12.50")) == 1250
    assert decode_scaled_decimal("order_lines", "unit_price", 1250) == Decimal("12.50")
    assert encode_scaled_decimal(
        "order_lines", "unit_price", "9999999999999999.99"
    ) == 999999999999999999

    for value in ("", "   ", 12):
        with pytest.raises(ValueError):
            encode_id(value)
    for value in ("AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA",
                  str(run).replace("-", ""), "invalid"):
        with pytest.raises(ValueError):
            encode_uuid(value)
    for value in ("2026-02-30", "20260102", datetime(2026, 1, 2)):
        with pytest.raises(ValueError):
            encode_date(value)
    for value in ("2026-01-02 03:04:05", datetime(2026, 1, 2, tzinfo=timezone.utc)):
        with pytest.raises(ValueError):
            encode_timestamp(value)
    for value in (0, 1, "true"):
        with pytest.raises(ValueError):
            encode_bool(value)
    for value in ("1.234", "10000000000000000.00", "NaN", 1.25):
        with pytest.raises(ValueError):
            encode_scaled_decimal("order_lines", "unit_price", value)
    with pytest.raises(ValueError):
        decode_scaled_decimal("order_lines", "unit_price", 2**63)


def test_constraints_identity_and_round_trip(prototype) -> None:
    db, _, _ = prototype
    run = _insert_business_fixture(db)
    first_inventory_id = db.execute(
        "SELECT inventory_record_id FROM inventory_fulfillment"
    ).fetchone()[0]
    assert first_inventory_id > 0
    db.execute(
        """INSERT INTO order_lines
        SELECT 'L-2', order_id, product_id, supplier_id, ordered_quantity,
            unit_price, order_value, unit_weight_kg, total_weight_kg,
            ingestion_run_id FROM order_lines WHERE order_line_id = 'L-1'"""
    )
    db.execute(
        """INSERT INTO inventory_fulfillment (
            order_line_id, warehouse_id, opening_stock, received_quantity,
            available_stock, dispatched_quantity, closing_stock,
            reorder_level, stockout_flag, ingestion_run_id
        ) VALUES ('L-2', 'W-1', 20, 5, 25, 10, 15, 20, 0, ?)""",
        (run,),
    )
    assert db.execute(
        "SELECT inventory_record_id FROM inventory_fulfillment WHERE order_line_id = 'L-2'"
    ).fetchone()[0] > first_inventory_id
    assert decode_scaled_decimal(
        "order_lines", "unit_price",
        db.execute("SELECT unit_price FROM order_lines").fetchone()[0],
    ) == Decimal("12.50")
    assert decode_date(db.execute("SELECT order_date FROM orders").fetchone()[0]) == date(2026, 1, 1)
    assert decode_timestamp(db.execute(
        "SELECT pickup_timestamp FROM shipments"
    ).fetchone()[0]) == datetime(2026, 1, 8, 8)
    assert decode_bool(db.execute("SELECT otif_flag FROM shipments").fetchone()[0]) is True

    invalid_updates = (
        ("customers", "customer_id = '   '"),
        ("products", "default_unit_weight_kg = -1"),
        ("products", "default_unit_weight_kg = 100000000000000"),
        ("suppliers", "supplier_rating = 501"),
        ("vehicles", "vehicle_capacity_kg = 0"),
        ("orders", "order_date = NULL"),
        ("orders", "order_date = '2026-02-30'"),
        ("order_lines", "ordered_quantity = 0"),
        ("order_lines", "unit_price = 1.25"),
        ("production_records", "defective_quantity = 10"),
        ("inventory_fulfillment", "available_stock = 24"),
        ("inventory_fulfillment", "stockout_flag = 2"),
        ("shipments", "delivered_quantity = 7"),
        ("shipments", "pickup_timestamp = '2026-01-08T08:00:00+00:00'"),
        ("shipments", "otif_flag = 0"),
    )
    for table, change in invalid_updates:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"UPDATE {table} SET {change}")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO customers VALUES ('C-1', NULL, NULL, ?, ?)",
                   (db.execute("SELECT ingestion_run_id FROM prototype_runs").fetchone()[0],) * 2)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO inventory_fulfillment (
            order_line_id, warehouse_id, opening_stock, received_quantity,
            available_stock, dispatched_quantity, closing_stock,
            reorder_level, stockout_flag, ingestion_run_id
        ) SELECT order_line_id, warehouse_id, opening_stock, received_quantity,
                 available_stock, dispatched_quantity, closing_stock,
                 reorder_level, stockout_flag, ingestion_run_id
          FROM inventory_fulfillment WHERE order_line_id = 'L-1'""")


def test_views_preserve_split_shipment_grains_and_null_eligibility(prototype) -> None:
    db, _, _ = prototype
    run = _insert_business_fixture(db)
    db.execute(
        """INSERT INTO shipments
        SELECT 'SH-2', order_line_id, carrier_id, vehicle_id, origin, destination,
            distance_km, pickup_date, promised_delivery_date, '2026-01-10',
            4, 4, 0, shipment_status, freight_cost, freight_cost_per_kg,
            '2026-01-09T08:00:00.000000', '2026-01-10T08:00:00.000000',
            transit_time_hours, turnaround_time_hours, on_time_flag,
            in_full_flag, otif_flag, vehicle_utilization_pct,
            delivery_delay_days, damage_pct, delay_reason, ingestion_run_id
        FROM shipments WHERE shipment_id = 'SH-1'"""
    )
    assert db.execute("SELECT COUNT(*) FROM vw_production_performance").fetchone() == (1,)
    assert db.execute("SELECT COUNT(*) FROM vw_inventory_health").fetchone() == (1,)
    assert db.execute("SELECT COUNT(*) FROM vw_freight_cost_analysis").fetchone() == (2,)
    assert db.execute("""SELECT shipment_count, delivered_quantity_total,
        promised_delivery_date, final_actual_delivery_date, line_in_full,
        line_on_time, line_otif, ingestion_run_id
        FROM vw_delivery_performance""").fetchone() == (
            2, 10, "2026-01-10", "2026-01-10", 1, 1, 1, run,
        )
    db.execute("UPDATE shipments SET promised_delivery_date = NULL WHERE shipment_id = 'SH-2'")
    assert db.execute("""SELECT shipment_count, promised_delivery_date,
        line_in_full, line_on_time, line_otif FROM vw_delivery_performance""").fetchone() == (
            2, None, 1, None, None,
        )


def test_database_is_new_and_distinct_from_scratch(prototype) -> None:
    db, path, scratch = prototype
    with pytest.raises(ValueError, match="differ"):
        create_prototype_database(scratch, scratch_path=scratch)
    with pytest.raises(FileExistsError):
        create_prototype_database(path, scratch_path=scratch)
    db.execute("BEGIN")
    with pytest.raises(ValueError, match="before starting"):
        configure_connection(db)
    db.execute("ROLLBACK")
