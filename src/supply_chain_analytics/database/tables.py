"""SQLAlchemy Core definitions for the M2 PostgreSQL schema."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, UUID

from supply_chain_analytics.database.metadata import metadata


OPS_SCHEMA = "ops"
ANALYTICS_SCHEMA = "analytics"
_V2_MASK_COLUMNS = (
    "ordered_quantity", "supplier_lead_time_days", "planned_production_qty",
    "actual_production_qty", "defective_quantity", "downtime_minutes",
    "opening_stock", "received_quantity", "available_stock", "dispatched_quantity",
    "closing_stock", "reorder_level", "shipped_quantity", "delivered_quantity",
    "damaged_quantity", "delivery_delay_days", "unit_price", "order_value",
    "unit_weight_kg", "total_weight_kg", "supplier_rating", "vehicle_capacity_kg",
    "distance_km", "freight_cost", "freight_cost_per_kg", "transit_time_hours",
    "turnaround_time_hours", "vehicle_utilization_pct", "damage_pct", "stockout_flag",
    "on_time_flag", "in_full_flag", "otif_flag", "order_date", "planned_start_date",
    "actual_start_date", "planned_completion_date", "actual_completion_date",
    "pickup_date", "promised_delivery_date", "actual_delivery_date",
    "pickup_timestamp", "delivered_timestamp",
)
_V2_MASK_ARRAY = "ARRAY[" + ",".join("'" + column + "'" for column in _V2_MASK_COLUMNS) + "]::text[]"


def _run_fk(column_name: str, *, nullable: bool = False) -> Column:
    return Column(
        column_name,
        UUID(as_uuid=True),
        ForeignKey("ops.ingestion_runs.ingestion_run_id"),
        nullable=nullable,
    )


ingestion_files = Table(
    "ingestion_files",
    metadata,
    Column("file_id", UUID(as_uuid=True), primary_key=True),
    Column("checksum_sha256", Text, nullable=False),
    Column("original_filename", Text, nullable=False),
    Column("archived_path", Text, nullable=False),
    Column("file_size_bytes", BigInteger, nullable=False),
    Column("source_type", Text, nullable=False),
    Column(
        "created_at",
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    ),
    UniqueConstraint("checksum_sha256"),
    CheckConstraint(
        "checksum_sha256 ~ '^[0-9A-Fa-f]{64}$'",
        name="checksum_sha256_format",
    ),
    CheckConstraint(
        "length(btrim(original_filename)) > 0", name="original_filename_nonblank"
    ),
    CheckConstraint(
        "length(btrim(archived_path)) > 0", name="archived_path_nonblank"
    ),
    CheckConstraint("length(btrim(source_type)) > 0", name="source_type_nonblank"),
    CheckConstraint("file_size_bytes >= 0", name="file_size_bytes_nonnegative"),
    schema=OPS_SCHEMA,
)


ingestion_runs = Table(
    "ingestion_runs",
    metadata,
    Column("ingestion_run_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "file_id",
        UUID(as_uuid=True),
        ForeignKey("ops.ingestion_files.file_id"),
        nullable=True,
    ),
    Column(
        "replay_of_run_id",
        UUID(as_uuid=True),
        ForeignKey("ops.ingestion_runs.ingestion_run_id", ondelete="SET NULL"),
    ),
    Column("source_type", Text, nullable=False),
    Column("source_identifier", Text),
    Column("original_filename", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column(
        "received_at",
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    ),
    Column("started_at", TIMESTAMP(timezone=True)),
    Column("completed_at", TIMESTAMP(timezone=True)),
    Column("source_row_count", BigInteger),
    Column("accepted_row_count", BigInteger),
    Column("quarantined_row_count", BigInteger),
    Column("duplicate_row_count", BigInteger),
    Column("warning_count", BigInteger),
    Column("error_count", BigInteger),
    Column("failure_code", Text),
    Column("failure_message", Text),
    CheckConstraint("length(btrim(source_type)) > 0", name="source_type_nonblank"),
    CheckConstraint(
        "source_identifier IS NULL OR length(btrim(source_identifier)) > 0",
        name="source_identifier_nonblank",
    ),
    CheckConstraint(
        "length(btrim(original_filename)) > 0", name="original_filename_nonblank"
    ),
    CheckConstraint("length(btrim(status)) > 0", name="status_nonblank"),
    CheckConstraint(
        "source_row_count IS NULL OR source_row_count >= 0",
        name="source_row_count_nonnegative",
    ),
    CheckConstraint(
        "accepted_row_count IS NULL OR accepted_row_count >= 0",
        name="accepted_row_count_nonnegative",
    ),
    CheckConstraint(
        "quarantined_row_count IS NULL OR quarantined_row_count >= 0",
        name="quarantined_row_count_nonnegative",
    ),
    CheckConstraint(
        "duplicate_row_count IS NULL OR duplicate_row_count >= 0",
        name="duplicate_row_count_nonnegative",
    ),
    CheckConstraint(
        "warning_count IS NULL OR warning_count >= 0",
        name="warning_count_nonnegative",
    ),
    CheckConstraint(
        "error_count IS NULL OR error_count >= 0", name="error_count_nonnegative"
    ),
    CheckConstraint(
        "completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at",
        name="completion_after_start",
    ),
    schema=OPS_SCHEMA,
)


etl_checkpoints = Table(
    "etl_checkpoints",
    metadata,
    Column("ingestion_run_id", UUID(as_uuid=True), ForeignKey("ops.ingestion_runs.ingestion_run_id"), primary_key=True),
    Column("accepted_sha256", Text, nullable=False),
    Column("dq_sha256", Text, nullable=False),
    Column("transformation_version", Text, nullable=False),
    Column("invalid_mask_order", ARRAY(Text)),
    Column("settings_sha256", Text, nullable=False),
    Column("batch_status", Text, nullable=False),
    Column("source_row_count", BigInteger, nullable=False),
    Column("accepted_row_count", BigInteger, nullable=False),
    Column("quarantined_row_count", BigInteger, nullable=False),
    Column("duplicate_row_count", BigInteger, nullable=False),
    Column("dq_event_count", BigInteger, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint("accepted_sha256 ~ '^[0-9a-f]{64}$'", name="accepted_sha256_format"),
    CheckConstraint("dq_sha256 ~ '^[0-9a-f]{64}$'", name="dq_sha256_format"),
    CheckConstraint("settings_sha256 ~ '^[0-9a-f]{64}$'", name="settings_sha256_format"),
    CheckConstraint("length(btrim(transformation_version)) > 0", name="transformation_version_nonblank"),
    CheckConstraint(
        "(invalid_mask_order IS NULL AND transformation_version NOT LIKE 'm4-v2:%') "
        "OR (invalid_mask_order IS NOT NULL "
        "AND transformation_version ~ '^m4-v2:[0-9a-f]{64}:[0-9a-f]{64}$' "
        "AND array_ndims(invalid_mask_order) = 1 "
        "AND array_lower(invalid_mask_order, 1) = 1 "
        "AND cardinality(invalid_mask_order) = 43 "
        "AND array_position(invalid_mask_order, NULL) IS NULL "
        f"AND invalid_mask_order @> {_V2_MASK_ARRAY})",
        name="v2_mask_order",
    ),
    CheckConstraint("batch_status IN ('READY_FOR_LOADING', 'REJECTED')", name="batch_status_valid"),
    CheckConstraint("source_row_count >= 0 AND accepted_row_count >= 0 AND quarantined_row_count >= 0 AND duplicate_row_count >= 0 AND dq_event_count >= 0", name="counts_nonnegative"),
    schema=OPS_SCHEMA,
)


quarantined_records = Table(
    "quarantined_records",
    metadata,
    Column(
        "quarantine_id",
        BigInteger,
        Identity(always=True),
        primary_key=True,
    ),
    _run_fk("ingestion_run_id"),
    Column("source_row_number", BigInteger, nullable=False),
    Column("record_type", Text, nullable=False),
    Column("business_key", Text),
    Column("raw_record", JSONB, nullable=False),
    Column("reason_code", Text, nullable=False),
    Column("reason_message", Text),
    Column("resolution_status", Text, nullable=False),
    Column(
        "created_at",
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    ),
    Column("resolved_at", TIMESTAMP(timezone=True)),
    CheckConstraint("source_row_number > 0", name="source_row_number_positive"),
    CheckConstraint("length(btrim(record_type)) > 0", name="record_type_nonblank"),
    CheckConstraint("length(btrim(reason_code)) > 0", name="reason_code_nonblank"),
    CheckConstraint(
        "length(btrim(resolution_status)) > 0", name="resolution_status_nonblank"
    ),
    CheckConstraint(
        "resolved_at IS NULL OR resolved_at >= created_at",
        name="resolution_after_creation",
    ),
    schema=OPS_SCHEMA,
)


data_quality_events = Table(
    "data_quality_events",
    metadata,
    Column("event_id", BigInteger, Identity(always=True), primary_key=True),
    _run_fk("ingestion_run_id"),
    Column(
        "quarantine_id",
        BigInteger,
        ForeignKey("ops.quarantined_records.quarantine_id", ondelete="SET NULL"),
    ),
    Column("source_row_number", BigInteger),
    Column("record_type", Text, nullable=False),
    Column("business_key", Text),
    Column("field_name", Text),
    Column("rule_code", Text, nullable=False),
    Column("issue_type", Text, nullable=False),
    Column("severity", Text, nullable=False),
    Column("action", Text, nullable=False),
    Column("before_value", JSONB),
    Column("after_value", JSONB),
    Column("message", Text),
    Column(
        "created_at",
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    ),
    CheckConstraint(
        "source_row_number IS NULL OR source_row_number > 0",
        name="source_row_number_positive",
    ),
    CheckConstraint("length(btrim(record_type)) > 0", name="record_type_nonblank"),
    CheckConstraint("length(btrim(rule_code)) > 0", name="rule_code_nonblank"),
    CheckConstraint("length(btrim(issue_type)) > 0", name="issue_type_nonblank"),
    CheckConstraint("length(btrim(severity)) > 0", name="severity_nonblank"),
    CheckConstraint("length(btrim(action)) > 0", name="action_nonblank"),
    schema=OPS_SCHEMA,
)


ai_insight_generations = Table(
    "ai_insight_generations",
    metadata,
    Column("generation_id", UUID(as_uuid=True), primary_key=True),
    _run_fk("ingestion_run_id"),
    Column("request_key", Text, nullable=False),
    Column("filter_hash", Text, nullable=False),
    Column("evidence_hash", Text, nullable=False),
    Column("generation_no", Integer, nullable=False),
    Column("status", Text, nullable=False),
    Column("evidence_snapshot", JSONB, nullable=False),
    Column("model_id", Text, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("schema_version", Text, nullable=False),
    Column("validated_output", JSONB),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False),
    Column("lease_expires_at", TIMESTAMP(timezone=True), nullable=False),
    Column("finished_at", TIMESTAMP(timezone=True)),
    Column("prompt_tokens", Integer),
    Column("completion_tokens", Integer),
    Column("total_tokens", Integer),
    Column("safe_error_code", Text),
    UniqueConstraint("request_key", "generation_no"),
    CheckConstraint("generation_no > 0", name="generation_no_positive"),
    CheckConstraint("status IN ('PENDING', 'SUCCEEDED', 'FAILED')", name="status_valid"),
    CheckConstraint(
        "request_key ~ '^[0-9a-f]{64}$' AND filter_hash ~ '^[0-9a-f]{64}$' "
        "AND evidence_hash ~ '^[0-9a-f]{64}$'", name="hashes_sha256"
    ),
    CheckConstraint(
        "length(btrim(model_id)) > 0 AND length(btrim(prompt_version)) > 0 "
        "AND length(btrim(schema_version)) > 0", name="identifiers_nonblank"
    ),
    CheckConstraint(
        "jsonb_typeof(evidence_snapshot) = 'object' "
        "AND octet_length(evidence_snapshot::text) <= 16384", name="evidence_bounded"
    ),
    CheckConstraint(
        "validated_output IS NULL OR (jsonb_typeof(validated_output) = 'object' "
        "AND octet_length(validated_output::text) <= 16384)", name="output_bounded"
    ),
    CheckConstraint(
        "created_at <= started_at AND started_at < lease_expires_at "
        "AND (finished_at IS NULL OR finished_at >= started_at)", name="timestamps_valid"
    ),
    CheckConstraint(
        "(status = 'PENDING' AND finished_at IS NULL AND validated_output IS NULL "
        "AND safe_error_code IS NULL) OR "
        "(status = 'SUCCEEDED' AND finished_at IS NOT NULL AND validated_output IS NOT NULL "
        "AND safe_error_code IS NULL) OR "
        "(status = 'FAILED' AND finished_at IS NOT NULL AND validated_output IS NULL "
        "AND safe_error_code IS NOT NULL)", name="outcome_consistent"
    ),
    CheckConstraint(
        "(prompt_tokens IS NULL OR prompt_tokens >= 0) AND "
        "(completion_tokens IS NULL OR completion_tokens >= 0) AND "
        "(total_tokens IS NULL OR total_tokens >= 0)", name="tokens_nonnegative"
    ),
    CheckConstraint(
        "safe_error_code IS NULL OR safe_error_code IN "
        "('LEASE_EXPIRED', 'AUTHENTICATION', 'RATE_LIMIT', 'TIMEOUT', "
        "'PROVIDER_UNAVAILABLE', 'INVALID_OUTPUT', 'PROVIDER_ERROR')",
        name="safe_error_code_valid",
    ),
    schema=OPS_SCHEMA,
)


customers = Table(
    "customers",
    metadata,
    Column("customer_id", Text, primary_key=True),
    Column("customer_name", Text),
    Column("customer_type", Text),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(customer_id)) > 0", name="customer_id_nonblank"),
    schema=ANALYTICS_SCHEMA,
)


products = Table(
    "products",
    metadata,
    Column("product_id", Text, primary_key=True),
    Column("product_name", Text),
    Column("product_category", Text),
    Column("default_unit_weight_kg", Numeric(14, 3)),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(product_id)) > 0", name="product_id_nonblank"),
    CheckConstraint(
        "default_unit_weight_kg IS NULL OR default_unit_weight_kg >= 0",
        name="default_unit_weight_nonnegative",
    ),
    schema=ANALYTICS_SCHEMA,
)


suppliers = Table(
    "suppliers",
    metadata,
    Column("supplier_id", Text, primary_key=True),
    Column("supplier_name", Text),
    Column("supplier_city", Text),
    Column("supplier_lead_time_days", Integer),
    Column("supplier_rating", Numeric(3, 2)),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(supplier_id)) > 0", name="supplier_id_nonblank"),
    CheckConstraint(
        "supplier_lead_time_days IS NULL OR supplier_lead_time_days >= 0",
        name="supplier_lead_time_nonnegative",
    ),
    CheckConstraint(
        "supplier_rating IS NULL OR supplier_rating BETWEEN 0 AND 5",
        name="supplier_rating_scale",
    ),
    schema=ANALYTICS_SCHEMA,
)


plants = Table(
    "plants",
    metadata,
    Column("plant_id", Text, primary_key=True),
    Column("plant_city", Text),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(plant_id)) > 0", name="plant_id_nonblank"),
    schema=ANALYTICS_SCHEMA,
)


warehouses = Table(
    "warehouses",
    metadata,
    Column("warehouse_id", Text, primary_key=True),
    Column("warehouse_city", Text),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(warehouse_id)) > 0", name="warehouse_id_nonblank"),
    schema=ANALYTICS_SCHEMA,
)


carriers = Table(
    "carriers",
    metadata,
    Column("carrier_id", Text, primary_key=True),
    Column("carrier_name", Text),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(carrier_id)) > 0", name="carrier_id_nonblank"),
    schema=ANALYTICS_SCHEMA,
)


vehicles = Table(
    "vehicles",
    metadata,
    Column("vehicle_id", Text, primary_key=True),
    Column("vehicle_type", Text),
    Column("vehicle_capacity_kg", Numeric(14, 3)),
    _run_fk("first_seen_run_id"),
    _run_fk("last_seen_run_id"),
    CheckConstraint("length(btrim(vehicle_id)) > 0", name="vehicle_id_nonblank"),
    CheckConstraint(
        "vehicle_capacity_kg IS NULL OR vehicle_capacity_kg > 0",
        name="vehicle_capacity_positive",
    ),
    schema=ANALYTICS_SCHEMA,
)


orders = Table(
    "orders",
    metadata,
    Column("order_id", Text, primary_key=True),
    Column(
        "customer_id",
        Text,
        ForeignKey("analytics.customers.customer_id"),
        nullable=False,
    ),
    Column("order_date", Date, nullable=False),
    Column("order_status", Text),
    _run_fk("ingestion_run_id"),
    CheckConstraint("length(btrim(order_id)) > 0", name="order_id_nonblank"),
    schema=ANALYTICS_SCHEMA,
)


order_lines = Table(
    "order_lines",
    metadata,
    Column("order_line_id", Text, primary_key=True),
    Column(
        "order_id",
        Text,
        ForeignKey("analytics.orders.order_id"),
        nullable=False,
    ),
    Column(
        "product_id",
        Text,
        ForeignKey("analytics.products.product_id"),
        nullable=False,
    ),
    Column(
        "supplier_id",
        Text,
        ForeignKey("analytics.suppliers.supplier_id"),
        nullable=False,
    ),
    Column("ordered_quantity", Integer, nullable=False),
    Column("unit_price", Numeric(18, 2)),
    Column("order_value", Numeric(18, 2)),
    Column("unit_weight_kg", Numeric(14, 3)),
    Column("total_weight_kg", Numeric(14, 3)),
    _run_fk("ingestion_run_id"),
    CheckConstraint(
        "length(btrim(order_line_id)) > 0", name="order_line_id_nonblank"
    ),
    CheckConstraint("ordered_quantity > 0", name="ordered_quantity_positive"),
    CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="unit_price_nonnegative"),
    CheckConstraint("order_value IS NULL OR order_value >= 0", name="order_value_nonnegative"),
    CheckConstraint(
        "unit_weight_kg IS NULL OR unit_weight_kg >= 0",
        name="unit_weight_nonnegative",
    ),
    CheckConstraint(
        "total_weight_kg IS NULL OR total_weight_kg >= 0",
        name="total_weight_nonnegative",
    ),
    schema=ANALYTICS_SCHEMA,
)


production_records = Table(
    "production_records",
    metadata,
    Column("production_order_id", Text, primary_key=True),
    Column(
        "order_line_id",
        Text,
        ForeignKey("analytics.order_lines.order_line_id"),
        nullable=False,
    ),
    Column(
        "plant_id",
        Text,
        ForeignKey("analytics.plants.plant_id"),
        nullable=False,
    ),
    Column("planned_production_qty", Integer, nullable=False),
    Column("actual_production_qty", Integer, nullable=False),
    Column("planned_start_date", Date),
    Column("actual_start_date", Date),
    Column("planned_completion_date", Date),
    Column("actual_completion_date", Date),
    Column("defective_quantity", Integer, nullable=False),
    Column("downtime_minutes", Integer, nullable=False),
    _run_fk("ingestion_run_id"),
    CheckConstraint(
        "length(btrim(production_order_id)) > 0",
        name="production_order_id_nonblank",
    ),
    CheckConstraint(
        "planned_production_qty >= 0", name="planned_production_qty_nonnegative"
    ),
    CheckConstraint(
        "actual_production_qty >= 0", name="actual_production_qty_nonnegative"
    ),
    CheckConstraint("defective_quantity >= 0", name="defective_quantity_nonnegative"),
    CheckConstraint(
        "defective_quantity <= actual_production_qty",
        name="defective_not_above_actual",
    ),
    CheckConstraint("downtime_minutes >= 0", name="downtime_minutes_nonnegative"),
    CheckConstraint(
        "actual_completion_date IS NULL OR actual_start_date IS NULL "
        "OR actual_completion_date >= actual_start_date",
        name="actual_completion_after_start",
    ),
    schema=ANALYTICS_SCHEMA,
)


inventory_fulfillment = Table(
    "inventory_fulfillment",
    metadata,
    Column(
        "inventory_record_id",
        BigInteger,
        Identity(always=True),
        primary_key=True,
    ),
    Column(
        "order_line_id",
        Text,
        ForeignKey("analytics.order_lines.order_line_id"),
        nullable=False,
    ),
    Column(
        "warehouse_id",
        Text,
        ForeignKey("analytics.warehouses.warehouse_id"),
        nullable=False,
    ),
    Column("opening_stock", Integer, nullable=False),
    Column("received_quantity", Integer, nullable=False),
    Column("available_stock", Integer, nullable=False),
    Column("dispatched_quantity", Integer, nullable=False),
    Column("closing_stock", Integer, nullable=False),
    Column("reorder_level", Integer, nullable=False),
    Column("stockout_flag", Boolean, nullable=False),
    _run_fk("ingestion_run_id"),
    UniqueConstraint("order_line_id"),
    CheckConstraint("opening_stock >= 0", name="opening_stock_nonnegative"),
    CheckConstraint("received_quantity >= 0", name="received_quantity_nonnegative"),
    CheckConstraint("available_stock >= 0", name="available_stock_nonnegative"),
    CheckConstraint("dispatched_quantity >= 0", name="dispatched_quantity_nonnegative"),
    CheckConstraint("closing_stock >= 0", name="closing_stock_nonnegative"),
    CheckConstraint("reorder_level >= 0", name="reorder_level_nonnegative"),
    CheckConstraint(
        "available_stock = opening_stock + received_quantity",
        name="available_stock_equation",
    ),
    CheckConstraint(
        "closing_stock = available_stock - dispatched_quantity",
        name="closing_stock_equation",
    ),
    schema=ANALYTICS_SCHEMA,
)


shipments = Table(
    "shipments",
    metadata,
    Column("shipment_id", Text, primary_key=True),
    Column(
        "order_line_id",
        Text,
        ForeignKey("analytics.order_lines.order_line_id"),
        nullable=False,
    ),
    Column(
        "carrier_id",
        Text,
        ForeignKey("analytics.carriers.carrier_id"),
        nullable=False,
    ),
    Column(
        "vehicle_id",
        Text,
        ForeignKey("analytics.vehicles.vehicle_id"),
        nullable=False,
    ),
    Column("origin", Text, nullable=False),
    Column("destination", Text, nullable=False),
    Column("distance_km", Numeric(14, 2), nullable=False),
    Column("pickup_date", Date),
    Column("promised_delivery_date", Date),
    Column("actual_delivery_date", Date),
    Column("shipped_quantity", Integer, nullable=False),
    Column("delivered_quantity", Integer, nullable=False),
    Column("damaged_quantity", Integer, nullable=False),
    Column("shipment_status", Text),
    Column("freight_cost", Numeric(18, 2)),
    Column("freight_cost_per_kg", Numeric(18, 4)),
    Column("pickup_timestamp", TIMESTAMP(timezone=False)),
    Column("delivered_timestamp", TIMESTAMP(timezone=False)),
    Column("transit_time_hours", Numeric(14, 2)),
    Column("turnaround_time_hours", Numeric(14, 2)),
    Column("on_time_flag", Boolean),
    Column("in_full_flag", Boolean),
    Column("otif_flag", Boolean),
    Column("vehicle_utilization_pct", Numeric(7, 3)),
    Column("delivery_delay_days", Integer),
    Column("damage_pct", Numeric(7, 3)),
    Column("delay_reason", Text),
    _run_fk("ingestion_run_id"),
    CheckConstraint("length(btrim(shipment_id)) > 0", name="shipment_id_nonblank"),
    CheckConstraint("length(btrim(origin)) > 0", name="origin_nonblank"),
    CheckConstraint("length(btrim(destination)) > 0", name="destination_nonblank"),
    CheckConstraint("distance_km >= 0", name="distance_nonnegative"),
    CheckConstraint("shipped_quantity >= 0", name="shipped_quantity_nonnegative"),
    CheckConstraint("delivered_quantity >= 0", name="delivered_quantity_nonnegative"),
    CheckConstraint("damaged_quantity >= 0", name="damaged_quantity_nonnegative"),
    CheckConstraint(
        "delivered_quantity <= shipped_quantity",
        name="delivered_not_above_shipped",
    ),
    CheckConstraint(
        "damaged_quantity <= shipped_quantity", name="damaged_not_above_shipped"
    ),
    CheckConstraint("freight_cost IS NULL OR freight_cost >= 0", name="freight_cost_nonnegative"),
    CheckConstraint(
        "freight_cost_per_kg IS NULL OR freight_cost_per_kg >= 0",
        name="freight_cost_per_kg_nonnegative",
    ),
    CheckConstraint(
        "transit_time_hours IS NULL OR transit_time_hours >= 0",
        name="transit_time_nonnegative",
    ),
    CheckConstraint(
        "turnaround_time_hours IS NULL OR turnaround_time_hours >= 0",
        name="turnaround_time_nonnegative",
    ),
    CheckConstraint(
        "vehicle_utilization_pct IS NULL OR vehicle_utilization_pct >= 0",
        name="vehicle_utilization_nonnegative",
    ),
    CheckConstraint(
        "delivery_delay_days IS NULL OR delivery_delay_days >= 0",
        name="delivery_delay_nonnegative",
    ),
    CheckConstraint("damage_pct IS NULL OR damage_pct >= 0", name="damage_pct_nonnegative"),
    CheckConstraint(
        "delivered_timestamp IS NULL OR pickup_timestamp IS NULL "
        "OR delivered_timestamp >= pickup_timestamp",
        name="delivery_after_pickup",
    ),
    CheckConstraint(
        "otif_flag IS NULL OR on_time_flag IS NULL OR in_full_flag IS NULL "
        "OR otif_flag = (on_time_flag AND in_full_flag)",
        name="otif_consistency",
    ),
    schema=ANALYTICS_SCHEMA,
)


# Operational indexes.
Index("ix_ingestion_runs_file_id", ingestion_runs.c.file_id)
Index("ix_ingestion_runs_replay_of_run_id", ingestion_runs.c.replay_of_run_id)
Index("ix_ingestion_runs_status_received_at", ingestion_runs.c.status, ingestion_runs.c.received_at)
Index(
    "ix_ingestion_runs_unresolved",
    ingestion_runs.c.received_at,
    postgresql_where=ingestion_runs.c.completed_at.is_(None),
)
Index(
    "ix_ingestion_runs_failed",
    ingestion_runs.c.received_at,
    postgresql_where=ingestion_runs.c.failure_code.is_not(None),
)
Index("ix_quarantined_records_ingestion_run_id", quarantined_records.c.ingestion_run_id)
Index("ix_quarantined_records_run_quarantine_id", quarantined_records.c.ingestion_run_id, quarantined_records.c.quarantine_id)
Index(
    "ix_quarantined_records_unresolved",
    quarantined_records.c.ingestion_run_id,
    postgresql_where=quarantined_records.c.resolved_at.is_(None),
)
Index(
    "ix_data_quality_events_run_severity",
    data_quality_events.c.ingestion_run_id,
    data_quality_events.c.severity,
)
Index("ix_data_quality_events_quarantine_id", data_quality_events.c.quarantine_id)
Index("ix_data_quality_events_run_event_id", data_quality_events.c.ingestion_run_id, data_quality_events.c.event_id)
Index(
    "ix_ai_insight_generations_pending_request",
    ai_insight_generations.c.request_key,
    unique=True,
    postgresql_where=ai_insight_generations.c.status == "PENDING",
)
Index(
    "ix_ai_insight_generations_run_created_at",
    ai_insight_generations.c.ingestion_run_id,
    ai_insight_generations.c.created_at.desc(),
)


# Master lineage indexes.
for table in (customers, products, suppliers, plants, warehouses, carriers, vehicles):
    Index(f"ix_{table.name}_first_seen_run_id", table.c.first_seen_run_id)
    Index(f"ix_{table.name}_last_seen_run_id", table.c.last_seen_run_id)


# Transaction and dashboard-oriented indexes.
Index("ix_orders_customer_order_date", orders.c.customer_id, orders.c.order_date)
Index("ix_orders_order_date", orders.c.order_date)
Index("ix_orders_ingestion_run_id", orders.c.ingestion_run_id)
Index("ix_order_lines_order_id", order_lines.c.order_id)
Index("ix_order_lines_product_id", order_lines.c.product_id)
Index("ix_order_lines_supplier_id", order_lines.c.supplier_id)
Index("ix_order_lines_ingestion_run_id", order_lines.c.ingestion_run_id)
Index("ix_production_records_order_line_id", production_records.c.order_line_id)
Index(
    "ix_production_records_plant_completion",
    production_records.c.plant_id,
    production_records.c.actual_completion_date,
)
Index("ix_production_records_ingestion_run_id", production_records.c.ingestion_run_id)
Index(
    "ix_inventory_fulfillment_warehouse_stockout",
    inventory_fulfillment.c.warehouse_id,
    inventory_fulfillment.c.stockout_flag,
)
Index("ix_inventory_fulfillment_ingestion_run_id", inventory_fulfillment.c.ingestion_run_id)
Index(
    "ix_inventory_fulfillment_stockout",
    inventory_fulfillment.c.warehouse_id,
    postgresql_where=inventory_fulfillment.c.stockout_flag.is_(True),
)
Index("ix_shipments_order_line_id", shipments.c.order_line_id)
Index("ix_shipments_vehicle_id", shipments.c.vehicle_id)
Index(
    "ix_shipments_carrier_actual_delivery",
    shipments.c.carrier_id,
    shipments.c.actual_delivery_date,
)
Index("ix_shipments_promised_delivery_date", shipments.c.promised_delivery_date)
Index("ix_shipments_actual_delivery_date", shipments.c.actual_delivery_date)
Index("ix_shipments_ingestion_run_id", shipments.c.ingestion_run_id)
Index(
    "ix_shipments_otif_failure",
    shipments.c.actual_delivery_date,
    postgresql_where=shipments.c.otif_flag.is_(False),
)
