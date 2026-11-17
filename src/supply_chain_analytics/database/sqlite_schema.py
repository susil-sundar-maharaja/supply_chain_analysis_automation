"""Immutable permanent SQLite revisions 1 and 2.

Business DDL and views are copied from the reviewed S2 prototype, with only
prototype_runs foreign keys redirected to ingestion_runs. Keep historical SQL
immutable: future changes require a new numbered migration, never edits to v1.
PostgreSQL schema and migration history remain independent and unchanged.

Revision 2 (QUOTE-M2) only adds the transporter quotation tables and indexes
(PRD §10.5). It never alters revision-1 objects and adds no triggers, because
drift validation compares exact CREATE TABLE/INDEX/VIEW text.
"""
REVISION = 2
APPLICATION_ID = 0x53434131
OPERATIONAL_TABLES = (
    'ingestion_files', 'ingestion_runs', 'etl_checkpoints',
    'quarantined_records', 'data_quality_events', 'ai_insight_generations',
)
# Quote tables are written only by quote intake; deliberately not OPERATIONAL_TABLES.
QUOTE_TABLES = (
    'quote_files', 'quote_intake_runs', 'carrier_quotes',
    'carrier_quote_history', 'quote_quarantine',
)
MIGRATIONS = {1: (
    """CREATE TABLE schema_migrations (
    revision INTEGER PRIMARY KEY CHECK(revision > 0),
    ddl_sha256 TEXT NOT NULL CHECK(sca_sha256(ddl_sha256, 0) = 1),
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z')
        CHECK(sca_valid_utc(applied_at) = 1)
) STRICT""",
    """CREATE TABLE ingestion_files (file_id TEXT NOT NULL CHECK (file_id IS NULL OR poc_valid_uuid(file_id) = 1),
checksum_sha256 TEXT NOT NULL CHECK (sca_sha256(checksum_sha256, 1) = 1),
original_filename TEXT NOT NULL CHECK (original_filename IS NULL OR length(trim(original_filename)) > 0),
archived_path TEXT NOT NULL CHECK (archived_path IS NULL OR length(trim(archived_path)) > 0),
file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
source_type TEXT NOT NULL CHECK (source_type IS NULL OR length(trim(source_type)) > 0),
created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (created_at IS NULL OR sca_valid_utc(created_at) = 1),
PRIMARY KEY (file_id),
UNIQUE(checksum_sha256)) STRICT""",
    """CREATE TABLE ingestion_runs (ingestion_run_id TEXT NOT NULL CHECK (ingestion_run_id IS NULL OR poc_valid_uuid(ingestion_run_id) = 1),
file_id TEXT REFERENCES ingestion_files(file_id) CHECK (file_id IS NULL OR poc_valid_uuid(file_id) = 1),
replay_of_run_id TEXT REFERENCES ingestion_runs(ingestion_run_id) ON DELETE SET NULL CHECK (replay_of_run_id IS NULL OR poc_valid_uuid(replay_of_run_id) = 1),
source_type TEXT NOT NULL CHECK (source_type IS NULL OR length(trim(source_type)) > 0),
source_identifier TEXT CHECK (source_identifier IS NULL OR length(trim(source_identifier)) > 0),
original_filename TEXT NOT NULL CHECK (original_filename IS NULL OR length(trim(original_filename)) > 0),
status TEXT NOT NULL CHECK (status IS NULL OR length(trim(status)) > 0),
received_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (received_at IS NULL OR sca_valid_utc(received_at) = 1),
started_at TEXT CHECK (started_at IS NULL OR sca_valid_utc(started_at) = 1),
completed_at TEXT CHECK (completed_at IS NULL OR sca_valid_utc(completed_at) = 1),
source_row_count INTEGER CHECK (source_row_count IS NULL OR source_row_count >= 0),
accepted_row_count INTEGER CHECK (accepted_row_count IS NULL OR accepted_row_count >= 0),
quarantined_row_count INTEGER CHECK (quarantined_row_count IS NULL OR quarantined_row_count >= 0),
duplicate_row_count INTEGER CHECK (duplicate_row_count IS NULL OR duplicate_row_count >= 0),
warning_count INTEGER CHECK (warning_count IS NULL OR warning_count >= 0),
error_count INTEGER CHECK (error_count IS NULL OR error_count >= 0),
failure_code TEXT,
failure_message TEXT,
PRIMARY KEY(ingestion_run_id),
CHECK(completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)) STRICT""",
    """CREATE TABLE etl_checkpoints (ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (ingestion_run_id IS NULL OR poc_valid_uuid(ingestion_run_id) = 1),
accepted_sha256 TEXT NOT NULL CHECK (sca_sha256(accepted_sha256, 0) = 1),
dq_sha256 TEXT NOT NULL CHECK (sca_sha256(dq_sha256, 0) = 1),
transformation_version TEXT NOT NULL CHECK (transformation_version IS NULL OR length(trim(transformation_version)) > 0),
invalid_mask_order TEXT,
settings_sha256 TEXT NOT NULL CHECK (sca_sha256(settings_sha256, 0) = 1),
batch_status TEXT NOT NULL CHECK(batch_status IN ('READY_FOR_LOADING','REJECTED')),
source_row_count INTEGER NOT NULL CHECK (source_row_count IS NULL OR source_row_count >= 0),
accepted_row_count INTEGER NOT NULL CHECK (accepted_row_count IS NULL OR accepted_row_count >= 0),
quarantined_row_count INTEGER NOT NULL CHECK (quarantined_row_count IS NULL OR quarantined_row_count >= 0),
duplicate_row_count INTEGER NOT NULL CHECK (duplicate_row_count IS NULL OR duplicate_row_count >= 0),
dq_event_count INTEGER NOT NULL CHECK (dq_event_count IS NULL OR dq_event_count >= 0),
created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (created_at IS NULL OR sca_valid_utc(created_at) = 1),
PRIMARY KEY(ingestion_run_id),
CHECK(sca_valid_checkpoint(transformation_version, invalid_mask_order) = 1)) STRICT""",
    """CREATE TABLE quarantined_records (quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (ingestion_run_id IS NULL OR poc_valid_uuid(ingestion_run_id) = 1),
source_row_number INTEGER NOT NULL CHECK(source_row_number > 0),
record_type TEXT NOT NULL CHECK (record_type IS NULL OR length(trim(record_type)) > 0),
business_key TEXT,
raw_record TEXT NOT NULL CHECK(json_valid(raw_record)),
reason_code TEXT NOT NULL CHECK (reason_code IS NULL OR length(trim(reason_code)) > 0),
reason_message TEXT,
resolution_status TEXT NOT NULL CHECK (resolution_status IS NULL OR length(trim(resolution_status)) > 0),
created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (created_at IS NULL OR sca_valid_utc(created_at) = 1),
resolved_at TEXT CHECK (resolved_at IS NULL OR sca_valid_utc(resolved_at) = 1),
CHECK(resolved_at IS NULL OR resolved_at >= created_at)) STRICT""",
    """CREATE TABLE data_quality_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT,
ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (ingestion_run_id IS NULL OR poc_valid_uuid(ingestion_run_id) = 1),
quarantine_id INTEGER REFERENCES quarantined_records(quarantine_id) ON DELETE SET NULL,
source_row_number INTEGER CHECK(source_row_number IS NULL OR source_row_number > 0),
record_type TEXT NOT NULL CHECK (record_type IS NULL OR length(trim(record_type)) > 0),
business_key TEXT,
field_name TEXT,
rule_code TEXT NOT NULL CHECK (rule_code IS NULL OR length(trim(rule_code)) > 0),
issue_type TEXT NOT NULL CHECK (issue_type IS NULL OR length(trim(issue_type)) > 0),
severity TEXT NOT NULL CHECK (severity IS NULL OR length(trim(severity)) > 0),
action TEXT NOT NULL CHECK (action IS NULL OR length(trim(action)) > 0),
before_value TEXT CHECK(before_value IS NULL OR json_valid(before_value)),
after_value TEXT CHECK(after_value IS NULL OR json_valid(after_value)),
message TEXT,
created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (created_at IS NULL OR sca_valid_utc(created_at) = 1)) STRICT""",
    """CREATE TABLE ai_insight_generations (generation_id TEXT NOT NULL CHECK (generation_id IS NULL OR poc_valid_uuid(generation_id) = 1),
ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (ingestion_run_id IS NULL OR poc_valid_uuid(ingestion_run_id) = 1),
request_key TEXT NOT NULL CHECK (sca_sha256(request_key, 0) = 1),
filter_hash TEXT NOT NULL CHECK (sca_sha256(filter_hash, 0) = 1),
evidence_hash TEXT NOT NULL CHECK (sca_sha256(evidence_hash, 0) = 1),
generation_no INTEGER NOT NULL CHECK(generation_no > 0),
status TEXT NOT NULL CHECK(status IN ('PENDING','SUCCEEDED','FAILED')),
evidence_snapshot TEXT NOT NULL CHECK(sca_json_object(evidence_snapshot) = 1),
model_id TEXT NOT NULL CHECK (model_id IS NULL OR length(trim(model_id)) > 0),
prompt_version TEXT NOT NULL CHECK (prompt_version IS NULL OR length(trim(prompt_version)) > 0),
schema_version TEXT NOT NULL CHECK (schema_version IS NULL OR length(trim(schema_version)) > 0),
validated_output TEXT CHECK(validated_output IS NULL OR sca_json_object(validated_output) = 1),
created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z') CHECK (created_at IS NULL OR sca_valid_utc(created_at) = 1),
started_at TEXT NOT NULL CHECK (started_at IS NULL OR sca_valid_utc(started_at) = 1),
lease_expires_at TEXT NOT NULL CHECK (lease_expires_at IS NULL OR sca_valid_utc(lease_expires_at) = 1),
finished_at TEXT CHECK (finished_at IS NULL OR sca_valid_utc(finished_at) = 1),
prompt_tokens INTEGER CHECK (prompt_tokens IS NULL OR prompt_tokens >= 0),
completion_tokens INTEGER CHECK (completion_tokens IS NULL OR completion_tokens >= 0),
total_tokens INTEGER CHECK (total_tokens IS NULL OR total_tokens >= 0),
safe_error_code TEXT,
PRIMARY KEY(generation_id),
UNIQUE(request_key, generation_no),
CHECK(created_at <= started_at AND started_at < lease_expires_at AND (finished_at IS NULL OR finished_at >= started_at)),
CHECK((status = 'PENDING' AND finished_at IS NULL AND validated_output IS NULL AND safe_error_code IS NULL) OR (status = 'SUCCEEDED' AND finished_at IS NOT NULL AND validated_output IS NOT NULL AND safe_error_code IS NULL) OR (status = 'FAILED' AND finished_at IS NOT NULL AND validated_output IS NULL AND safe_error_code IS NOT NULL)),
CHECK(safe_error_code IS NULL OR safe_error_code IN ('LEASE_EXPIRED','AUTHENTICATION','RATE_LIMIT','TIMEOUT','PROVIDER_UNAVAILABLE','INVALID_OUTPUT','PROVIDER_ERROR'))) STRICT""",
    """CREATE TABLE customers (
        customer_id TEXT PRIMARY KEY CHECK (length(trim(customer_id)) > 0),
        customer_name TEXT, customer_type TEXT,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1)
    ) STRICT""",
    """CREATE TABLE products (
        product_id TEXT PRIMARY KEY CHECK (length(trim(product_id)) > 0),
        product_name TEXT, product_category TEXT, default_unit_weight_kg INTEGER,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1),
        CHECK (default_unit_weight_kg IS NULL OR (typeof(default_unit_weight_kg) = 'integer' AND default_unit_weight_kg BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (default_unit_weight_kg IS NULL OR default_unit_weight_kg >= 0)
    ) STRICT""",
    """CREATE TABLE suppliers (
        supplier_id TEXT PRIMARY KEY CHECK (length(trim(supplier_id)) > 0),
        supplier_name TEXT, supplier_city TEXT, supplier_lead_time_days INTEGER,
        supplier_rating INTEGER,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1),
        CHECK (supplier_lead_time_days IS NULL OR supplier_lead_time_days BETWEEN -2147483648 AND 2147483647),
        CHECK (supplier_rating IS NULL OR (typeof(supplier_rating) = 'integer' AND supplier_rating BETWEEN -999 AND 999)),
        CHECK (supplier_lead_time_days IS NULL OR supplier_lead_time_days >= 0),
        CHECK (supplier_rating IS NULL OR supplier_rating BETWEEN 0 AND 500)
    ) STRICT""",
    """CREATE TABLE plants (
        plant_id TEXT PRIMARY KEY CHECK (length(trim(plant_id)) > 0),
        plant_city TEXT,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1)
    ) STRICT""",
    """CREATE TABLE warehouses (
        warehouse_id TEXT PRIMARY KEY CHECK (length(trim(warehouse_id)) > 0),
        warehouse_city TEXT,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1)
    ) STRICT""",
    """CREATE TABLE carriers (
        carrier_id TEXT PRIMARY KEY CHECK (length(trim(carrier_id)) > 0),
        carrier_name TEXT,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1)
    ) STRICT""",
    """CREATE TABLE vehicles (
        vehicle_id TEXT PRIMARY KEY CHECK (length(trim(vehicle_id)) > 0),
        vehicle_type TEXT, vehicle_capacity_kg INTEGER,
        first_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(first_seen_run_id) = 1), last_seen_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(last_seen_run_id) = 1),
        CHECK (vehicle_capacity_kg IS NULL OR (typeof(vehicle_capacity_kg) = 'integer' AND vehicle_capacity_kg BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (vehicle_capacity_kg IS NULL OR vehicle_capacity_kg > 0)
    ) STRICT""",
    """CREATE TABLE orders (
        order_id TEXT PRIMARY KEY CHECK (length(trim(order_id)) > 0),
        customer_id TEXT NOT NULL REFERENCES customers(customer_id),
        order_date TEXT NOT NULL, order_status TEXT,
        ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(ingestion_run_id) = 1), CHECK (order_date IS NULL OR poc_valid_date(order_date) = 1)
    ) STRICT""",
    """CREATE TABLE order_lines (
        order_line_id TEXT PRIMARY KEY CHECK (length(trim(order_line_id)) > 0),
        order_id TEXT NOT NULL REFERENCES orders(order_id),
        product_id TEXT NOT NULL REFERENCES products(product_id),
        supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
        ordered_quantity INTEGER NOT NULL, unit_price INTEGER, order_value INTEGER,
        unit_weight_kg INTEGER, total_weight_kg INTEGER,
        ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(ingestion_run_id) = 1),
        CHECK (ordered_quantity IS NULL OR ordered_quantity BETWEEN -2147483648 AND 2147483647),
        CHECK (unit_price IS NULL OR (typeof(unit_price) = 'integer' AND unit_price BETWEEN -999999999999999999 AND 999999999999999999)),
        CHECK (order_value IS NULL OR (typeof(order_value) = 'integer' AND order_value BETWEEN -999999999999999999 AND 999999999999999999)),
        CHECK (unit_weight_kg IS NULL OR (typeof(unit_weight_kg) = 'integer' AND unit_weight_kg BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (total_weight_kg IS NULL OR (typeof(total_weight_kg) = 'integer' AND total_weight_kg BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (ordered_quantity > 0),
        CHECK (unit_price IS NULL OR unit_price >= 0),
        CHECK (order_value IS NULL OR order_value >= 0),
        CHECK (unit_weight_kg IS NULL OR unit_weight_kg >= 0),
        CHECK (total_weight_kg IS NULL OR total_weight_kg >= 0)
    ) STRICT""",
    """CREATE TABLE production_records (
        production_order_id TEXT PRIMARY KEY CHECK (length(trim(production_order_id)) > 0),
        order_line_id TEXT NOT NULL REFERENCES order_lines(order_line_id),
        plant_id TEXT NOT NULL REFERENCES plants(plant_id),
        planned_production_qty INTEGER NOT NULL, actual_production_qty INTEGER NOT NULL,
        planned_start_date TEXT, actual_start_date TEXT,
        planned_completion_date TEXT, actual_completion_date TEXT,
        defective_quantity INTEGER NOT NULL, downtime_minutes INTEGER NOT NULL,
        ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(ingestion_run_id) = 1),
        CHECK (planned_production_qty IS NULL OR planned_production_qty BETWEEN -2147483648 AND 2147483647), CHECK (actual_production_qty IS NULL OR actual_production_qty BETWEEN -2147483648 AND 2147483647),
        CHECK (defective_quantity IS NULL OR defective_quantity BETWEEN -2147483648 AND 2147483647), CHECK (downtime_minutes IS NULL OR downtime_minutes BETWEEN -2147483648 AND 2147483647),
        CHECK (planned_start_date IS NULL OR poc_valid_date(planned_start_date) = 1), CHECK (actual_start_date IS NULL OR poc_valid_date(actual_start_date) = 1),
        CHECK (planned_completion_date IS NULL OR poc_valid_date(planned_completion_date) = 1), CHECK (actual_completion_date IS NULL OR poc_valid_date(actual_completion_date) = 1),
        CHECK (planned_production_qty >= 0), CHECK (actual_production_qty >= 0),
        CHECK (defective_quantity >= 0 AND defective_quantity <= actual_production_qty),
        CHECK (downtime_minutes >= 0),
        CHECK (actual_completion_date IS NULL OR actual_start_date IS NULL
            OR actual_completion_date >= actual_start_date)
    ) STRICT""",
    """CREATE TABLE inventory_fulfillment (
        inventory_record_id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_line_id TEXT NOT NULL UNIQUE REFERENCES order_lines(order_line_id),
        warehouse_id TEXT NOT NULL REFERENCES warehouses(warehouse_id),
        opening_stock INTEGER NOT NULL, received_quantity INTEGER NOT NULL,
        available_stock INTEGER NOT NULL, dispatched_quantity INTEGER NOT NULL,
        closing_stock INTEGER NOT NULL, reorder_level INTEGER NOT NULL,
        stockout_flag INTEGER NOT NULL,
        ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(ingestion_run_id) = 1),
        CHECK (opening_stock IS NULL OR opening_stock BETWEEN -2147483648 AND 2147483647), CHECK (received_quantity IS NULL OR received_quantity BETWEEN -2147483648 AND 2147483647),
        CHECK (available_stock IS NULL OR available_stock BETWEEN -2147483648 AND 2147483647), CHECK (dispatched_quantity IS NULL OR dispatched_quantity BETWEEN -2147483648 AND 2147483647),
        CHECK (closing_stock IS NULL OR closing_stock BETWEEN -2147483648 AND 2147483647), CHECK (reorder_level IS NULL OR reorder_level BETWEEN -2147483648 AND 2147483647),
        CHECK (stockout_flag IS NULL OR stockout_flag IN (0, 1)),
        CHECK (opening_stock >= 0 AND received_quantity >= 0 AND available_stock >= 0
            AND dispatched_quantity >= 0 AND closing_stock >= 0 AND reorder_level >= 0),
        CHECK (available_stock = opening_stock + received_quantity),
        CHECK (closing_stock = available_stock - dispatched_quantity)
    ) STRICT""",
    """CREATE TABLE shipments (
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
        ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(ingestion_run_id) CHECK (poc_valid_uuid(ingestion_run_id) = 1),
        CHECK (distance_km IS NULL OR (typeof(distance_km) = 'integer' AND distance_km BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (freight_cost IS NULL OR (typeof(freight_cost) = 'integer' AND freight_cost BETWEEN -999999999999999999 AND 999999999999999999)),
        CHECK (freight_cost_per_kg IS NULL OR (typeof(freight_cost_per_kg) = 'integer' AND freight_cost_per_kg BETWEEN -999999999999999999 AND 999999999999999999)),
        CHECK (transit_time_hours IS NULL OR (typeof(transit_time_hours) = 'integer' AND transit_time_hours BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (turnaround_time_hours IS NULL OR (typeof(turnaround_time_hours) = 'integer' AND turnaround_time_hours BETWEEN -99999999999999 AND 99999999999999)),
        CHECK (vehicle_utilization_pct IS NULL OR (typeof(vehicle_utilization_pct) = 'integer' AND vehicle_utilization_pct BETWEEN -9999999 AND 9999999)),
        CHECK (damage_pct IS NULL OR (typeof(damage_pct) = 'integer' AND damage_pct BETWEEN -9999999 AND 9999999)),
        CHECK (shipped_quantity IS NULL OR shipped_quantity BETWEEN -2147483648 AND 2147483647), CHECK (delivered_quantity IS NULL OR delivered_quantity BETWEEN -2147483648 AND 2147483647),
        CHECK (damaged_quantity IS NULL OR damaged_quantity BETWEEN -2147483648 AND 2147483647), CHECK (delivery_delay_days IS NULL OR delivery_delay_days BETWEEN -2147483648 AND 2147483647),
        CHECK (pickup_date IS NULL OR poc_valid_date(pickup_date) = 1), CHECK (promised_delivery_date IS NULL OR poc_valid_date(promised_delivery_date) = 1),
        CHECK (actual_delivery_date IS NULL OR poc_valid_date(actual_delivery_date) = 1),
        CHECK (pickup_timestamp IS NULL OR poc_valid_timestamp(pickup_timestamp) = 1), CHECK (delivered_timestamp IS NULL OR poc_valid_timestamp(delivered_timestamp) = 1),
        CHECK (on_time_flag IS NULL OR on_time_flag IN (0, 1)), CHECK (in_full_flag IS NULL OR in_full_flag IN (0, 1)),
        CHECK (otif_flag IS NULL OR otif_flag IN (0, 1)),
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
    """CREATE INDEX ix_runs_file ON ingestion_runs(file_id)""",
    """CREATE INDEX ix_runs_replay ON ingestion_runs(replay_of_run_id)""",
    """CREATE INDEX ix_runs_status_received ON ingestion_runs(status, received_at, ingestion_run_id)""",
    """CREATE INDEX ix_runs_unresolved ON ingestion_runs(received_at) WHERE completed_at IS NULL""",
    """CREATE INDEX ix_runs_failed ON ingestion_runs(received_at) WHERE failure_code IS NOT NULL""",
    """CREATE INDEX ix_quarantine_run_id ON quarantined_records(ingestion_run_id, quarantine_id)""",
    """CREATE INDEX ix_quarantine_unresolved ON quarantined_records(ingestion_run_id) WHERE resolved_at IS NULL""",
    """CREATE INDEX ix_events_run_id ON data_quality_events(ingestion_run_id, event_id)""",
    """CREATE INDEX ix_events_run_severity ON data_quality_events(ingestion_run_id, severity)""",
    """CREATE INDEX ix_events_quarantine ON data_quality_events(quarantine_id)""",
    """CREATE UNIQUE INDEX ix_ai_pending ON ai_insight_generations(request_key) WHERE status = 'PENDING'""",
    """CREATE INDEX ix_ai_run_created ON ai_insight_generations(ingestion_run_id, created_at DESC)""",
    """CREATE INDEX ix_customers_first_seen_run_id ON customers(first_seen_run_id)""",
    """CREATE INDEX ix_customers_last_seen_run_id ON customers(last_seen_run_id)""",
    """CREATE INDEX ix_products_first_seen_run_id ON products(first_seen_run_id)""",
    """CREATE INDEX ix_products_last_seen_run_id ON products(last_seen_run_id)""",
    """CREATE INDEX ix_suppliers_first_seen_run_id ON suppliers(first_seen_run_id)""",
    """CREATE INDEX ix_suppliers_last_seen_run_id ON suppliers(last_seen_run_id)""",
    """CREATE INDEX ix_plants_first_seen_run_id ON plants(first_seen_run_id)""",
    """CREATE INDEX ix_plants_last_seen_run_id ON plants(last_seen_run_id)""",
    """CREATE INDEX ix_warehouses_first_seen_run_id ON warehouses(first_seen_run_id)""",
    """CREATE INDEX ix_warehouses_last_seen_run_id ON warehouses(last_seen_run_id)""",
    """CREATE INDEX ix_carriers_first_seen_run_id ON carriers(first_seen_run_id)""",
    """CREATE INDEX ix_carriers_last_seen_run_id ON carriers(last_seen_run_id)""",
    """CREATE INDEX ix_vehicles_first_seen_run_id ON vehicles(first_seen_run_id)""",
    """CREATE INDEX ix_vehicles_last_seen_run_id ON vehicles(last_seen_run_id)""",
    """CREATE INDEX ix_orders_ingestion_run_id ON orders(ingestion_run_id)""",
    """CREATE INDEX ix_order_lines_ingestion_run_id ON order_lines(ingestion_run_id)""",
    """CREATE INDEX ix_production_records_ingestion_run_id ON production_records(ingestion_run_id)""",
    """CREATE INDEX ix_inventory_fulfillment_ingestion_run_id ON inventory_fulfillment(ingestion_run_id)""",
    """CREATE INDEX ix_shipments_ingestion_run_id ON shipments(ingestion_run_id)""",
    """CREATE INDEX ix_orders_customer_date ON orders(customer_id, order_date)""",
    """CREATE INDEX ix_lines_order ON order_lines(order_id)""",
    """CREATE INDEX ix_lines_product ON order_lines(product_id)""",
    """CREATE INDEX ix_lines_supplier ON order_lines(supplier_id)""",
    """CREATE INDEX ix_production_line ON production_records(order_line_id)""",
    """CREATE INDEX ix_production_plant_date ON production_records(plant_id, actual_completion_date)""",
    """CREATE INDEX ix_inventory_warehouse ON inventory_fulfillment(warehouse_id, stockout_flag)""",
    """CREATE INDEX ix_shipments_line ON shipments(order_line_id)""",
    """CREATE INDEX ix_shipments_vehicle ON shipments(vehicle_id)""",
    """CREATE INDEX ix_shipments_carrier_date ON shipments(carrier_id, actual_delivery_date)""",
    """CREATE INDEX ix_shipments_promised ON shipments(promised_delivery_date)""",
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
)}

_UTC_NOW = "(strftime('%Y-%m-%dT%H:%M:%f','now') || '000Z')"
# Shared by current and history rows. Rates are fixed-scale-4 INR integers.
_QUOTE_COLUMNS = f"""carrier_id TEXT NOT NULL REFERENCES carriers(carrier_id) CHECK (length(trim(carrier_id)) > 0),
customer_id TEXT REFERENCES customers(customer_id) CHECK (customer_id IS NULL OR (length(trim(customer_id)) > 0 AND customer_id <> '*')),
customer_key TEXT NOT NULL CHECK (customer_key = coalesce(customer_id, '*')),
origin TEXT NOT NULL CHECK (length(origin) > 0 AND origin = trim(origin)),
destination TEXT NOT NULL CHECK (length(destination) > 0 AND destination = trim(destination)),
rate_per_kg_inr INTEGER NOT NULL CHECK (typeof(rate_per_kg_inr) = 'integer' AND rate_per_kg_inr > 0 AND rate_per_kg_inr < 100000000000000),
extra_charges_per_kg_inr INTEGER NOT NULL CHECK (typeof(extra_charges_per_kg_inr) = 'integer' AND extra_charges_per_kg_inr >= 0 AND extra_charges_per_kg_inr < 100000000000000),
extra_charges_note TEXT CHECK (extra_charges_note IS NULL OR length(extra_charges_note) <= 500),
quote_date TEXT NOT NULL CHECK (poc_valid_date(quote_date) = 1),
intake_run_id TEXT NOT NULL CHECK (poc_valid_uuid(intake_run_id) = 1),
source_file_sha256 TEXT NOT NULL CHECK (sca_sha256(source_file_sha256, 0) = 1),
source_row_number INTEGER NOT NULL CHECK (source_row_number >= 2),
accepted_at TEXT NOT NULL DEFAULT {_UTC_NOW} CHECK (sca_valid_utc(accepted_at) = 1)"""
# Run, file and checksum provenance must agree (composite FK, declarative).
_QUOTE_PROVENANCE = 'FOREIGN KEY (intake_run_id, source_file_sha256) REFERENCES quote_intake_runs(intake_run_id, checksum_sha256)'
_COUNTS = ('source_row_count', 'blank_row_count', 'duplicate_row_count', 'quarantined_row_count',
           'current_row_count', 'file_history_row_count', 'replaced_row_count', 'noop_row_count')
MIGRATIONS[2] = (
    f"""CREATE TABLE quote_files (file_id TEXT NOT NULL PRIMARY KEY CHECK (poc_valid_uuid(file_id) = 1),
checksum_sha256 TEXT NOT NULL UNIQUE CHECK (sca_sha256(checksum_sha256, 0) = 1),
original_filename TEXT NOT NULL CHECK (length(trim(original_filename)) > 0),
archived_path TEXT NOT NULL CHECK (length(trim(archived_path)) > 0),
file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes > 0),
created_at TEXT NOT NULL DEFAULT {_UTC_NOW} CHECK (sca_valid_utc(created_at) = 1),
UNIQUE (file_id, checksum_sha256)) STRICT""",
    f"""CREATE TABLE quote_intake_runs (intake_run_id TEXT NOT NULL PRIMARY KEY CHECK (poc_valid_uuid(intake_run_id) = 1),
file_id TEXT CHECK (file_id IS NULL OR poc_valid_uuid(file_id) = 1),
checksum_sha256 TEXT CHECK (checksum_sha256 IS NULL OR sca_sha256(checksum_sha256, 0) = 1),
source_identifier TEXT NOT NULL CHECK (length(trim(source_identifier)) > 0),
original_filename TEXT NOT NULL CHECK (length(trim(original_filename)) > 0),
status TEXT NOT NULL CHECK (status IN ('RECEIVED','APPLIED','DUPLICATE','REJECTED','FAILED')),
received_at TEXT NOT NULL DEFAULT {_UTC_NOW} CHECK (sca_valid_utc(received_at) = 1),
completed_at TEXT CHECK (completed_at IS NULL OR sca_valid_utc(completed_at) = 1),
{chr(10).join(f'{name} INTEGER CHECK ({name} IS NULL OR {name} >= 0),' for name in _COUNTS)}
failure_code TEXT CHECK (failure_code IS NULL OR (length(failure_code) > 0 AND failure_code = upper(failure_code))),
failure_message TEXT CHECK (failure_message IS NULL OR length(trim(failure_message)) > 0),
CHECK ((file_id IS NULL) = (checksum_sha256 IS NULL)),
CHECK (status <> 'APPLIED' OR (file_id IS NOT NULL AND completed_at IS NOT NULL
    AND {' AND '.join(f'{name} IS NOT NULL' for name in _COUNTS)}
    AND source_row_count = blank_row_count + duplicate_row_count + quarantined_row_count
        + current_row_count + file_history_row_count + noop_row_count)),
FOREIGN KEY (file_id, checksum_sha256) REFERENCES quote_files(file_id, checksum_sha256),
UNIQUE (intake_run_id, checksum_sha256)) STRICT""",
    """CREATE UNIQUE INDEX ux_quote_runs_applied ON quote_intake_runs(checksum_sha256) WHERE status = 'APPLIED'""",
    """CREATE INDEX ix_quote_runs_source ON quote_intake_runs(source_identifier)""",
    """CREATE INDEX ix_quote_runs_unresolved ON quote_intake_runs(received_at) WHERE completed_at IS NULL""",
    f"""CREATE TABLE carrier_quotes ({_QUOTE_COLUMNS},
{_QUOTE_PROVENANCE},
PRIMARY KEY (carrier_id, customer_key, origin, destination)) STRICT""",
    """CREATE INDEX ix_carrier_quotes_run ON carrier_quotes(intake_run_id)""",
    f"""CREATE TABLE carrier_quote_history (history_id INTEGER PRIMARY KEY AUTOINCREMENT,
{_QUOTE_COLUMNS},
history_reason TEXT NOT NULL CHECK (history_reason IN ('REPLACED','OLDER_IN_FILE')),
archived_by_run_id TEXT NOT NULL REFERENCES quote_intake_runs(intake_run_id) CHECK (poc_valid_uuid(archived_by_run_id) = 1),
archived_at TEXT NOT NULL DEFAULT {_UTC_NOW} CHECK (sca_valid_utc(archived_at) = 1),
{_QUOTE_PROVENANCE},
CHECK (history_reason <> 'OLDER_IN_FILE' OR intake_run_id = archived_by_run_id)) STRICT""",
    """CREATE INDEX ix_quote_history_key ON carrier_quote_history(carrier_id, customer_key, origin, destination, quote_date)""",
    """CREATE INDEX ix_quote_history_archived_by ON carrier_quote_history(archived_by_run_id)""",
    f"""CREATE TABLE quote_quarantine (quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
intake_run_id TEXT NOT NULL REFERENCES quote_intake_runs(intake_run_id) CHECK (poc_valid_uuid(intake_run_id) = 1),
source_row_number INTEGER NOT NULL CHECK (source_row_number >= 2),
business_key TEXT CHECK (business_key IS NULL OR length(trim(business_key)) > 0),
raw_record TEXT NOT NULL CHECK (json_valid(raw_record) AND length(raw_record) <= 8192),
reason_code TEXT NOT NULL CHECK (length(reason_code) > 0 AND reason_code = upper(reason_code)),
reason_message TEXT NOT NULL CHECK (length(trim(reason_message)) > 0),
created_at TEXT NOT NULL DEFAULT {_UTC_NOW} CHECK (sca_valid_utc(created_at) = 1),
UNIQUE (intake_run_id, source_row_number)) STRICT""",
)
