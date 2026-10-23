"""Isolated S2 SQLite schema and lossless scalar codecs.

The prototype database is distinct from the disposable M4 DQ scratch file.
No production repository, worker, or PostgreSQL connection uses this module.
S2-B must encode values before binding them and use ``connect_prototype`` for
every connection; S2-C must decode scaled integers before arithmetic.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3
from uuid import UUID

from supply_chain_analytics.loading.mapper import NUMERIC_CONTRACTS


MAX_I64 = 2**63 - 1
MIN_I64 = -(2**63)
MIN_I32 = -(2**31)
MAX_I32 = 2**31 - 1

BUSINESS_TABLES = (
    "customers", "products", "suppliers", "plants", "warehouses", "carriers",
    "vehicles", "orders", "order_lines", "production_records",
    "inventory_fulfillment", "shipments",
)
ANALYTICAL_VIEWS = (
    "vw_production_performance", "vw_inventory_health",
    "vw_delivery_performance", "vw_freight_cost_analysis",
)


def encode_id(value: str) -> str:
    """Preserve an M5 business identifier without case or whitespace rewriting."""
    if not isinstance(value, str) or not value.strip(" "):
        raise ValueError("business ID must be nonblank TEXT")
    return value


def encode_uuid(value: UUID | str) -> str:
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str):
        raise ValueError("run ID must be a canonical UUID")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise ValueError("run ID must be a canonical UUID") from exc
    if value != str(parsed):
        raise ValueError("run ID must be a lowercase canonical UUID")
    return value


def decode_uuid(value: str) -> UUID:
    return UUID(encode_uuid(value))


def encode_date(value: date | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        raise ValueError("date must not contain a time")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("date must be canonical ISO YYYY-MM-DD") from exc
        if value == parsed.isoformat():
            return value
    raise ValueError("date must be canonical ISO YYYY-MM-DD")


def decode_date(value: str | None) -> date | None:
    encoded = encode_date(value)
    return date.fromisoformat(encoded) if encoded is not None else None


def encode_timestamp(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("timestamp must be canonical ISO text") from exc
        if value != parsed.isoformat(timespec="microseconds"):
            raise ValueError("timestamp must use canonical microsecond ISO text")
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise ValueError("timestamp must be a datetime or canonical ISO text")
    if parsed.tzinfo is not None or getattr(parsed, "nanosecond", 0):
        raise ValueError("timestamp must be timezone-naive with microsecond precision")
    return parsed.isoformat(timespec="microseconds")


def decode_timestamp(value: str | None) -> datetime | None:
    encoded = encode_timestamp(value)
    return datetime.fromisoformat(encoded) if encoded is not None else None


def encode_bool(value: bool | None) -> int | None:
    if value is None:
        return None
    if type(value) is not bool:
        raise ValueError("boolean must be a Python bool")
    return int(value)


def decode_bool(value: int | None) -> bool | None:
    if value is None:
        return None
    if type(value) is not int or value not in (0, 1):
        raise ValueError("stored boolean must be INTEGER 0 or 1")
    return bool(value)


def _numeric_contract(table: str, column: str) -> tuple[int, int]:
    try:
        return NUMERIC_CONTRACTS[(table, column)]
    except KeyError as exc:
        raise ValueError(f"{table}.{column} has no fixed-scale contract") from exc


def encode_scaled_decimal(
    table: str, column: str, value: Decimal | str | int | None,
) -> int | None:
    """Encode NUMERIC(p,s) exactly; floating inputs must first use M5's codec."""
    precision, scale = _numeric_contract(table, column)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValueError("fixed-scale value must be Decimal, string, or integer")
    try:
        number = Decimal(value)
        quantum = Decimal(1).scaleb(-scale)
        rounded = number.quantize(quantum)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid fixed-scale decimal") from exc
    if not number.is_finite() or rounded != number:
        raise ValueError("fixed-scale decimal would require rounding")
    if abs(number) >= Decimal(10) ** (precision - scale):
        raise ValueError("fixed-scale decimal exceeds precision")
    scaled = int(rounded.scaleb(scale))
    if not MIN_I64 <= scaled <= MAX_I64:
        raise OverflowError("fixed-scale decimal exceeds SQLite INTEGER range")
    return scaled


def decode_scaled_decimal(table: str, column: str, value: int | None) -> Decimal | None:
    precision, scale = _numeric_contract(table, column)
    if value is None:
        return None
    if type(value) is not int or not MIN_I64 <= value <= MAX_I64:
        raise ValueError("stored fixed-scale value must be a 64-bit integer")
    if abs(value) > 10**precision - 1:
        raise ValueError("stored fixed-scale value exceeds precision")
    return Decimal(value).scaleb(-scale)


def _valid_uuid(value: object) -> int:
    try:
        encode_uuid(value)  # type: ignore[arg-type]
        return 1
    except ValueError:
        return 0


def _valid_date(value: object) -> int:
    try:
        return int(encode_date(value) is not None)  # type: ignore[arg-type]
    except ValueError:
        return 0


def _valid_timestamp(value: object) -> int:
    try:
        return int(encode_timestamp(value) is not None)  # type: ignore[arg-type]
    except ValueError:
        return 0


def configure_connection(connection: sqlite3.Connection) -> None:
    """Install validation functions and verify FK enforcement before any SQL tx."""
    if connection.in_transaction:
        raise ValueError("configure SQLite foreign keys before starting a transaction")
    connection.create_function("poc_valid_uuid", 1, _valid_uuid, deterministic=True)
    connection.create_function("poc_valid_date", 1, _valid_date, deterministic=True)
    connection.create_function("poc_valid_timestamp", 1, _valid_timestamp, deterministic=True)
    connection.execute("PRAGMA foreign_keys = ON")
    state = connection.execute("PRAGMA foreign_keys").fetchone()
    if state is None or state[0] != 1:
        raise RuntimeError("SQLite foreign-key enforcement is unavailable")


def connect_prototype(path: Path) -> sqlite3.Connection:
    """Open an existing prototype without ever creating a missing database."""
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("prototype database path is not a file")
    connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
    try:
        configure_connection(connection)
    except Exception:
        connection.close()
        raise
    return connection


def create_prototype_database(path: Path, *, scratch_path: Path) -> sqlite3.Connection:
    """Exclusively create a new, separate disposable prototype database.

    The caller owns and closes the returned connection and later disposes of
    the database. Existing files are never opened or replaced by this API.
    """
    target = Path(path).resolve(strict=False)
    scratch = Path(scratch_path).resolve(strict=False)
    if target == scratch:
        raise ValueError("prototype database must differ from DQ scratch")
    if not target.parent.is_dir():
        raise ValueError("prototype database parent directory must exist")
    with target.open("xb"):
        pass
    connection = connect_prototype(target)
    try:
        create_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection


def _numeric_check(table: str, column: str) -> str:
    precision, _ = _numeric_contract(table, column)
    limit = 10**precision - 1
    if limit > MAX_I64:
        raise ValueError("fixed-scale contract exceeds SQLite INTEGER range")
    return (
        f"CHECK ({column} IS NULL OR (typeof({column}) = 'integer' "
        f"AND {column} BETWEEN -{limit} AND {limit}))"
    )


def _int32_check(column: str) -> str:
    return f"CHECK ({column} IS NULL OR {column} BETWEEN {MIN_I32} AND {MAX_I32})"


def _bool_check(column: str) -> str:
    return f"CHECK ({column} IS NULL OR {column} IN (0, 1))"


def _date_check(column: str) -> str:
    return f"CHECK ({column} IS NULL OR poc_valid_date({column}) = 1)"


def _timestamp_check(column: str) -> str:
    return f"CHECK ({column} IS NULL OR poc_valid_timestamp({column}) = 1)"


def _run_fk(column: str) -> str:
    return (
        f"{column} TEXT NOT NULL REFERENCES prototype_runs(ingestion_run_id) "
        f"CHECK (poc_valid_uuid({column}) = 1)"
    )


TABLE_DDL = (
    """CREATE TABLE prototype_runs (
        ingestion_run_id TEXT PRIMARY KEY CHECK (poc_valid_uuid(ingestion_run_id) = 1),
        archive_identity TEXT NOT NULL CHECK (length(trim(archive_identity)) > 0),
        archive_size_bytes INTEGER NOT NULL CHECK (archive_size_bytes >= 0),
        archive_sha256 TEXT NOT NULL CHECK (length(archive_sha256) = 64
            AND archive_sha256 NOT GLOB '*[^0-9a-f]*'),
        transformation_version TEXT NOT NULL CHECK (length(trim(transformation_version)) > 0),
        settings_sha256 TEXT NOT NULL CHECK (length(settings_sha256) = 64
            AND settings_sha256 NOT GLOB '*[^0-9a-f]*'),
        accepted_sha256 TEXT NOT NULL CHECK (length(accepted_sha256) = 64
            AND accepted_sha256 NOT GLOB '*[^0-9a-f]*'),
        dq_sha256 TEXT NOT NULL CHECK (length(dq_sha256) = 64
            AND dq_sha256 NOT GLOB '*[^0-9a-f]*'),
        invalid_mask_order_json TEXT NOT NULL CHECK (json_valid(invalid_mask_order_json)),
        source_row_count INTEGER NOT NULL CHECK (source_row_count >= 0),
        accepted_row_count INTEGER NOT NULL CHECK (accepted_row_count >= 0),
        quarantined_row_count INTEGER NOT NULL CHECK (quarantined_row_count >= 0),
        duplicate_row_count INTEGER NOT NULL CHECK (duplicate_row_count >= 0),
        dq_event_count INTEGER NOT NULL CHECK (dq_event_count >= 0),
        CHECK (source_row_count = accepted_row_count + quarantined_row_count + duplicate_row_count)
    ) STRICT""",
    f"""CREATE TABLE customers (
        customer_id TEXT PRIMARY KEY CHECK (length(trim(customer_id)) > 0),
        customer_name TEXT, customer_type TEXT,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')}
    ) STRICT""",
    f"""CREATE TABLE products (
        product_id TEXT PRIMARY KEY CHECK (length(trim(product_id)) > 0),
        product_name TEXT, product_category TEXT, default_unit_weight_kg INTEGER,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')},
        {_numeric_check('products', 'default_unit_weight_kg')},
        CHECK (default_unit_weight_kg IS NULL OR default_unit_weight_kg >= 0)
    ) STRICT""",
    f"""CREATE TABLE suppliers (
        supplier_id TEXT PRIMARY KEY CHECK (length(trim(supplier_id)) > 0),
        supplier_name TEXT, supplier_city TEXT, supplier_lead_time_days INTEGER,
        supplier_rating INTEGER,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')},
        {_int32_check('supplier_lead_time_days')},
        {_numeric_check('suppliers', 'supplier_rating')},
        CHECK (supplier_lead_time_days IS NULL OR supplier_lead_time_days >= 0),
        CHECK (supplier_rating IS NULL OR supplier_rating BETWEEN 0 AND 500)
    ) STRICT""",
    f"""CREATE TABLE plants (
        plant_id TEXT PRIMARY KEY CHECK (length(trim(plant_id)) > 0),
        plant_city TEXT,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')}
    ) STRICT""",
    f"""CREATE TABLE warehouses (
        warehouse_id TEXT PRIMARY KEY CHECK (length(trim(warehouse_id)) > 0),
        warehouse_city TEXT,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')}
    ) STRICT""",
    f"""CREATE TABLE carriers (
        carrier_id TEXT PRIMARY KEY CHECK (length(trim(carrier_id)) > 0),
        carrier_name TEXT,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')}
    ) STRICT""",
    f"""CREATE TABLE vehicles (
        vehicle_id TEXT PRIMARY KEY CHECK (length(trim(vehicle_id)) > 0),
        vehicle_type TEXT, vehicle_capacity_kg INTEGER,
        {_run_fk('first_seen_run_id')}, {_run_fk('last_seen_run_id')},
        {_numeric_check('vehicles', 'vehicle_capacity_kg')},
        CHECK (vehicle_capacity_kg IS NULL OR vehicle_capacity_kg > 0)
    ) STRICT""",
    f"""CREATE TABLE orders (
        order_id TEXT PRIMARY KEY CHECK (length(trim(order_id)) > 0),
        customer_id TEXT NOT NULL REFERENCES customers(customer_id),
        order_date TEXT NOT NULL, order_status TEXT,
        {_run_fk('ingestion_run_id')}, {_date_check('order_date')}
    ) STRICT""",
    f"""CREATE TABLE order_lines (
        order_line_id TEXT PRIMARY KEY CHECK (length(trim(order_line_id)) > 0),
        order_id TEXT NOT NULL REFERENCES orders(order_id),
        product_id TEXT NOT NULL REFERENCES products(product_id),
        supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
        ordered_quantity INTEGER NOT NULL, unit_price INTEGER, order_value INTEGER,
        unit_weight_kg INTEGER, total_weight_kg INTEGER,
        {_run_fk('ingestion_run_id')},
        {_int32_check('ordered_quantity')},
        {_numeric_check('order_lines', 'unit_price')},
        {_numeric_check('order_lines', 'order_value')},
        {_numeric_check('order_lines', 'unit_weight_kg')},
        {_numeric_check('order_lines', 'total_weight_kg')},
        CHECK (ordered_quantity > 0),
        CHECK (unit_price IS NULL OR unit_price >= 0),
        CHECK (order_value IS NULL OR order_value >= 0),
        CHECK (unit_weight_kg IS NULL OR unit_weight_kg >= 0),
        CHECK (total_weight_kg IS NULL OR total_weight_kg >= 0)
    ) STRICT""",
    f"""CREATE TABLE production_records (
        production_order_id TEXT PRIMARY KEY CHECK (length(trim(production_order_id)) > 0),
        order_line_id TEXT NOT NULL REFERENCES order_lines(order_line_id),
        plant_id TEXT NOT NULL REFERENCES plants(plant_id),
        planned_production_qty INTEGER NOT NULL, actual_production_qty INTEGER NOT NULL,
        planned_start_date TEXT, actual_start_date TEXT,
        planned_completion_date TEXT, actual_completion_date TEXT,
        defective_quantity INTEGER NOT NULL, downtime_minutes INTEGER NOT NULL,
        {_run_fk('ingestion_run_id')},
        {_int32_check('planned_production_qty')}, {_int32_check('actual_production_qty')},
        {_int32_check('defective_quantity')}, {_int32_check('downtime_minutes')},
        {_date_check('planned_start_date')}, {_date_check('actual_start_date')},
        {_date_check('planned_completion_date')}, {_date_check('actual_completion_date')},
        CHECK (planned_production_qty >= 0), CHECK (actual_production_qty >= 0),
        CHECK (defective_quantity >= 0 AND defective_quantity <= actual_production_qty),
        CHECK (downtime_minutes >= 0),
        CHECK (actual_completion_date IS NULL OR actual_start_date IS NULL
            OR actual_completion_date >= actual_start_date)
    ) STRICT""",
    f"""CREATE TABLE inventory_fulfillment (
        inventory_record_id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_line_id TEXT NOT NULL UNIQUE REFERENCES order_lines(order_line_id),
        warehouse_id TEXT NOT NULL REFERENCES warehouses(warehouse_id),
        opening_stock INTEGER NOT NULL, received_quantity INTEGER NOT NULL,
        available_stock INTEGER NOT NULL, dispatched_quantity INTEGER NOT NULL,
        closing_stock INTEGER NOT NULL, reorder_level INTEGER NOT NULL,
        stockout_flag INTEGER NOT NULL,
        {_run_fk('ingestion_run_id')},
        {_int32_check('opening_stock')}, {_int32_check('received_quantity')},
        {_int32_check('available_stock')}, {_int32_check('dispatched_quantity')},
        {_int32_check('closing_stock')}, {_int32_check('reorder_level')},
        {_bool_check('stockout_flag')},
        CHECK (opening_stock >= 0 AND received_quantity >= 0 AND available_stock >= 0
            AND dispatched_quantity >= 0 AND closing_stock >= 0 AND reorder_level >= 0),
        CHECK (available_stock = opening_stock + received_quantity),
        CHECK (closing_stock = available_stock - dispatched_quantity)
    ) STRICT""",
    f"""CREATE TABLE shipments (
        shipment_id TEXT PRIMARY KEY CHECK (length(trim(shipment_id)) > 0),
        order_line_id TEXT NOT NULL REFERENCES order_lines(order_line_id),
        carrier_id TEXT NOT NULL REFERENCES carriers(carrier_id),
        vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id),
        origin TEXT NOT NULL CHECK (length(trim(origin)) > 0),
        destination TEXT NOT NULL CHECK (length(trim(destination)) > 0),
        distance_km INTEGER NOT NULL, pickup_date TEXT,
        promised_delivery_date TEXT, actual_delivery_date TEXT,
        shipped_quantity INTEGER NOT NULL, delivered_quantity INTEGER NOT NULL,
        damaged_quantity INTEGER NOT NULL, shipment_status TEXT,
        freight_cost INTEGER, freight_cost_per_kg INTEGER,
        pickup_timestamp TEXT, delivered_timestamp TEXT,
        transit_time_hours INTEGER, turnaround_time_hours INTEGER,
        on_time_flag INTEGER, in_full_flag INTEGER, otif_flag INTEGER,
        vehicle_utilization_pct INTEGER, delivery_delay_days INTEGER,
        damage_pct INTEGER, delay_reason TEXT,
        {_run_fk('ingestion_run_id')},
        {_numeric_check('shipments', 'distance_km')},
        {_numeric_check('shipments', 'freight_cost')},
        {_numeric_check('shipments', 'freight_cost_per_kg')},
        {_numeric_check('shipments', 'transit_time_hours')},
        {_numeric_check('shipments', 'turnaround_time_hours')},
        {_numeric_check('shipments', 'vehicle_utilization_pct')},
        {_numeric_check('shipments', 'damage_pct')},
        {_int32_check('shipped_quantity')}, {_int32_check('delivered_quantity')},
        {_int32_check('damaged_quantity')}, {_int32_check('delivery_delay_days')},
        {_date_check('pickup_date')}, {_date_check('promised_delivery_date')},
        {_date_check('actual_delivery_date')},
        {_timestamp_check('pickup_timestamp')}, {_timestamp_check('delivered_timestamp')},
        {_bool_check('on_time_flag')}, {_bool_check('in_full_flag')},
        {_bool_check('otif_flag')},
        CHECK (distance_km >= 0 AND shipped_quantity >= 0
            AND delivered_quantity >= 0 AND damaged_quantity >= 0),
        CHECK (delivered_quantity <= shipped_quantity),
        CHECK (damaged_quantity <= shipped_quantity),
        CHECK (freight_cost IS NULL OR freight_cost >= 0),
        CHECK (freight_cost_per_kg IS NULL OR freight_cost_per_kg >= 0),
        CHECK (transit_time_hours IS NULL OR transit_time_hours >= 0),
        CHECK (turnaround_time_hours IS NULL OR turnaround_time_hours >= 0),
        CHECK (vehicle_utilization_pct IS NULL OR vehicle_utilization_pct >= 0),
        CHECK (delivery_delay_days IS NULL OR delivery_delay_days >= 0),
        CHECK (damage_pct IS NULL OR damage_pct >= 0),
        CHECK (delivered_timestamp IS NULL OR pickup_timestamp IS NULL
            OR delivered_timestamp >= pickup_timestamp),
        CHECK (otif_flag IS NULL OR on_time_flag IS NULL OR in_full_flag IS NULL
            OR otif_flag = (on_time_flag AND in_full_flag))
    ) STRICT""",
)


VIEW_DDL = (
    """CREATE VIEW vw_production_performance AS
    SELECT pr.production_order_id, pr.order_line_id, pr.plant_id,
        ol.order_id, o.customer_id, ol.product_id, p.product_category,
        ol.supplier_id, pr.planned_production_qty, pr.actual_production_qty,
        pr.planned_start_date, pr.actual_start_date,
        pr.planned_completion_date, pr.actual_completion_date,
        pr.defective_quantity, pr.downtime_minutes, pr.ingestion_run_id
    FROM production_records AS pr
    JOIN order_lines AS ol ON ol.order_line_id = pr.order_line_id
    JOIN orders AS o ON o.order_id = ol.order_id
    JOIN products AS p ON p.product_id = ol.product_id""",
    """CREATE VIEW vw_inventory_health AS
    SELECT i.inventory_record_id, i.order_line_id, i.warehouse_id,
        ol.order_id, o.customer_id, ol.product_id, p.product_category,
        ol.supplier_id, o.order_date AS order_date_proxy,
        i.opening_stock, i.received_quantity, i.available_stock,
        i.dispatched_quantity, i.closing_stock, i.reorder_level,
        i.stockout_flag, i.ingestion_run_id
    FROM inventory_fulfillment AS i
    JOIN order_lines AS ol ON ol.order_line_id = i.order_line_id
    JOIN orders AS o ON o.order_id = ol.order_id
    JOIN products AS p ON p.product_id = ol.product_id""",
    """CREATE VIEW vw_delivery_performance AS
    WITH shipment_rollup AS (
        SELECT ol.order_line_id, ol.order_id, o.customer_id, ol.product_id,
            p.product_category, ol.supplier_id, ol.ordered_quantity,
            ol.ingestion_run_id, COUNT(s.shipment_id) AS shipment_count,
            COUNT(s.delivered_quantity) AS delivered_quantity_count,
            COALESCE(SUM(s.delivered_quantity), 0) AS delivered_quantity_total,
            COUNT(s.promised_delivery_date) AS promised_date_count,
            COUNT(DISTINCT s.promised_delivery_date) AS promised_date_distinct_count,
            MIN(s.promised_delivery_date) AS promised_date_candidate,
            COUNT(s.actual_delivery_date) AS actual_date_count,
            MAX(s.actual_delivery_date) AS final_actual_delivery_date
        FROM order_lines AS ol
        JOIN orders AS o ON o.order_id = ol.order_id
        JOIN products AS p ON p.product_id = ol.product_id
        LEFT JOIN shipments AS s ON s.order_line_id = ol.order_line_id
        GROUP BY ol.order_line_id, ol.order_id, o.customer_id,
            ol.product_id, p.product_category, ol.supplier_id,
            ol.ordered_quantity, ol.ingestion_run_id
    )
    SELECT order_line_id, order_id, customer_id, product_id, product_category,
        supplier_id, ordered_quantity, shipment_count,
        delivered_quantity_total,
        CASE WHEN shipment_count > 0 AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
             THEN promised_date_candidate END AS promised_delivery_date,
        final_actual_delivery_date,
        CASE WHEN shipment_count > 0 AND delivered_quantity_count = shipment_count
             THEN delivered_quantity_total >= ordered_quantity END AS line_in_full,
        CASE WHEN shipment_count > 0 AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
             AND actual_date_count = shipment_count
             THEN final_actual_delivery_date <= promised_date_candidate
             END AS line_on_time,
        CASE WHEN shipment_count > 0 AND delivered_quantity_count = shipment_count
             AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
             AND actual_date_count = shipment_count
             THEN final_actual_delivery_date <= promised_date_candidate
                  AND delivered_quantity_total >= ordered_quantity
             END AS line_otif,
        ingestion_run_id
    FROM shipment_rollup""",
    """CREATE VIEW vw_freight_cost_analysis AS
    SELECT s.shipment_id, s.order_line_id, ol.order_id, o.customer_id,
        ol.product_id, p.product_category, ol.supplier_id,
        s.carrier_id, s.vehicle_id, v.vehicle_type, v.vehicle_capacity_kg,
        ol.unit_weight_kg, s.pickup_date, s.actual_delivery_date,
        s.shipped_quantity, s.delivered_quantity, s.damaged_quantity,
        s.freight_cost, s.transit_time_hours, s.turnaround_time_hours,
        s.delivery_delay_days, s.ingestion_run_id
    FROM shipments AS s
    JOIN order_lines AS ol ON ol.order_line_id = s.order_line_id
    JOIN orders AS o ON o.order_id = ol.order_id
    JOIN products AS p ON p.product_id = ol.product_id
    JOIN vehicles AS v ON v.vehicle_id = s.vehicle_id""",
)


def create_schema(connection: sqlite3.Connection) -> None:
    """Create all prototype objects atomically on a new, empty database."""
    if sqlite3.sqlite_version_info < (3, 37, 0):
        raise RuntimeError("SQLite 3.37 or newer is required for STRICT tables")
    configure_connection(connection)
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in TABLE_DDL:
            connection.execute(statement)
        for statement in VIEW_DDL:
            connection.execute(statement)
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("prototype schema failed foreign-key validation")
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
