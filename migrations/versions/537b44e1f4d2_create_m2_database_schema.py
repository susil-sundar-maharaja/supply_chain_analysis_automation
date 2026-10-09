"""create M2 database schema

Revision ID: 537b44e1f4d2
Revises: 
Create Date: 2026-10-09 14:50:06.111932
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '537b44e1f4d2'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("CREATE SCHEMA ops"))
    op.execute(sa.text("CREATE SCHEMA analytics"))

    op.create_table('ingestion_files',
    sa.Column('file_id', sa.UUID(), nullable=False),
    sa.Column('checksum_sha256', sa.Text(), nullable=False),
    sa.Column('original_filename', sa.Text(), nullable=False),
    sa.Column('archived_path', sa.Text(), nullable=False),
    sa.Column('file_size_bytes', sa.BigInteger(), nullable=False),
    sa.Column('source_type', sa.Text(), nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.CheckConstraint("checksum_sha256 ~ '^[0-9A-Fa-f]{64}$'", name=op.f('ck_ingestion_files_checksum_sha256_format')),
    sa.CheckConstraint('file_size_bytes >= 0', name=op.f('ck_ingestion_files_file_size_bytes_nonnegative')),
    sa.CheckConstraint('length(btrim(archived_path)) > 0', name=op.f('ck_ingestion_files_archived_path_nonblank')),
    sa.CheckConstraint('length(btrim(original_filename)) > 0', name=op.f('ck_ingestion_files_original_filename_nonblank')),
    sa.CheckConstraint('length(btrim(source_type)) > 0', name=op.f('ck_ingestion_files_source_type_nonblank')),
    sa.PrimaryKeyConstraint('file_id', name=op.f('pk_ingestion_files')),
    sa.UniqueConstraint('checksum_sha256', name=op.f('uq_ingestion_files_checksum_sha256')),
    schema='ops'
    )
    op.create_table('ingestion_runs',
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.Column('file_id', sa.UUID(), nullable=False),
    sa.Column('replay_of_run_id', sa.UUID(), nullable=True),
    sa.Column('source_type', sa.Text(), nullable=False),
    sa.Column('source_identifier', sa.Text(), nullable=True),
    sa.Column('original_filename', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('received_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.Column('started_at', postgresql.TIMESTAMP(timezone=True), nullable=True),
    sa.Column('completed_at', postgresql.TIMESTAMP(timezone=True), nullable=True),
    sa.Column('source_row_count', sa.BigInteger(), nullable=True),
    sa.Column('accepted_row_count', sa.BigInteger(), nullable=True),
    sa.Column('quarantined_row_count', sa.BigInteger(), nullable=True),
    sa.Column('duplicate_row_count', sa.BigInteger(), nullable=True),
    sa.Column('warning_count', sa.BigInteger(), nullable=True),
    sa.Column('error_count', sa.BigInteger(), nullable=True),
    sa.Column('failure_code', sa.Text(), nullable=True),
    sa.Column('failure_message', sa.Text(), nullable=True),
    sa.CheckConstraint('accepted_row_count IS NULL OR accepted_row_count >= 0', name=op.f('ck_ingestion_runs_accepted_row_count_nonnegative')),
    sa.CheckConstraint('completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at', name=op.f('ck_ingestion_runs_completion_after_start')),
    sa.CheckConstraint('duplicate_row_count IS NULL OR duplicate_row_count >= 0', name=op.f('ck_ingestion_runs_duplicate_row_count_nonnegative')),
    sa.CheckConstraint('error_count IS NULL OR error_count >= 0', name=op.f('ck_ingestion_runs_error_count_nonnegative')),
    sa.CheckConstraint('length(btrim(original_filename)) > 0', name=op.f('ck_ingestion_runs_original_filename_nonblank')),
    sa.CheckConstraint('length(btrim(source_type)) > 0', name=op.f('ck_ingestion_runs_source_type_nonblank')),
    sa.CheckConstraint('length(btrim(status)) > 0', name=op.f('ck_ingestion_runs_status_nonblank')),
    sa.CheckConstraint('quarantined_row_count IS NULL OR quarantined_row_count >= 0', name=op.f('ck_ingestion_runs_quarantined_row_count_nonnegative')),
    sa.CheckConstraint('source_identifier IS NULL OR length(btrim(source_identifier)) > 0', name=op.f('ck_ingestion_runs_source_identifier_nonblank')),
    sa.CheckConstraint('source_row_count IS NULL OR source_row_count >= 0', name=op.f('ck_ingestion_runs_source_row_count_nonnegative')),
    sa.CheckConstraint('warning_count IS NULL OR warning_count >= 0', name=op.f('ck_ingestion_runs_warning_count_nonnegative')),
    sa.ForeignKeyConstraint(['file_id'], ['ops.ingestion_files.file_id'], name=op.f('fk_ingestion_runs_file_id_ingestion_files')),
    sa.ForeignKeyConstraint(['replay_of_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_ingestion_runs_replay_of_run_id_ingestion_runs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('ingestion_run_id', name=op.f('pk_ingestion_runs')),
    schema='ops'
    )
    op.create_index('ix_ingestion_runs_failed', 'ingestion_runs', ['received_at'], unique=False, schema='ops', postgresql_where=sa.text('failure_code IS NOT NULL'))
    op.create_index('ix_ingestion_runs_file_id', 'ingestion_runs', ['file_id'], unique=False, schema='ops')
    op.create_index('ix_ingestion_runs_replay_of_run_id', 'ingestion_runs', ['replay_of_run_id'], unique=False, schema='ops')
    op.create_index('ix_ingestion_runs_status_received_at', 'ingestion_runs', ['status', 'received_at'], unique=False, schema='ops')
    op.create_index('ix_ingestion_runs_unresolved', 'ingestion_runs', ['received_at'], unique=False, schema='ops', postgresql_where=sa.text('completed_at IS NULL'))
    op.create_table('carriers',
    sa.Column('carrier_id', sa.Text(), nullable=False),
    sa.Column('carrier_name', sa.Text(), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(carrier_id)) > 0', name=op.f('ck_carriers_carrier_id_nonblank')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_carriers_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_carriers_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('carrier_id', name=op.f('pk_carriers')),
    schema='analytics'
    )
    op.create_index('ix_carriers_first_seen_run_id', 'carriers', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_carriers_last_seen_run_id', 'carriers', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('customers',
    sa.Column('customer_id', sa.Text(), nullable=False),
    sa.Column('customer_name', sa.Text(), nullable=True),
    sa.Column('customer_type', sa.Text(), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(customer_id)) > 0', name=op.f('ck_customers_customer_id_nonblank')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_customers_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_customers_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('customer_id', name=op.f('pk_customers')),
    schema='analytics'
    )
    op.create_index('ix_customers_first_seen_run_id', 'customers', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_customers_last_seen_run_id', 'customers', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('plants',
    sa.Column('plant_id', sa.Text(), nullable=False),
    sa.Column('plant_city', sa.Text(), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(plant_id)) > 0', name=op.f('ck_plants_plant_id_nonblank')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_plants_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_plants_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('plant_id', name=op.f('pk_plants')),
    schema='analytics'
    )
    op.create_index('ix_plants_first_seen_run_id', 'plants', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_plants_last_seen_run_id', 'plants', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('products',
    sa.Column('product_id', sa.Text(), nullable=False),
    sa.Column('product_name', sa.Text(), nullable=True),
    sa.Column('product_category', sa.Text(), nullable=True),
    sa.Column('default_unit_weight_kg', sa.Numeric(precision=14, scale=3), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('default_unit_weight_kg IS NULL OR default_unit_weight_kg >= 0', name=op.f('ck_products_default_unit_weight_nonnegative')),
    sa.CheckConstraint('length(btrim(product_id)) > 0', name=op.f('ck_products_product_id_nonblank')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_products_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_products_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('product_id', name=op.f('pk_products')),
    schema='analytics'
    )
    op.create_index('ix_products_first_seen_run_id', 'products', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_products_last_seen_run_id', 'products', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('suppliers',
    sa.Column('supplier_id', sa.Text(), nullable=False),
    sa.Column('supplier_name', sa.Text(), nullable=True),
    sa.Column('supplier_city', sa.Text(), nullable=True),
    sa.Column('supplier_lead_time_days', sa.Integer(), nullable=True),
    sa.Column('supplier_rating', sa.Numeric(precision=3, scale=2), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(supplier_id)) > 0', name=op.f('ck_suppliers_supplier_id_nonblank')),
    sa.CheckConstraint('supplier_lead_time_days IS NULL OR supplier_lead_time_days >= 0', name=op.f('ck_suppliers_supplier_lead_time_nonnegative')),
    sa.CheckConstraint('supplier_rating IS NULL OR supplier_rating BETWEEN 0 AND 5', name=op.f('ck_suppliers_supplier_rating_scale')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_suppliers_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_suppliers_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('supplier_id', name=op.f('pk_suppliers')),
    schema='analytics'
    )
    op.create_index('ix_suppliers_first_seen_run_id', 'suppliers', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_suppliers_last_seen_run_id', 'suppliers', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('vehicles',
    sa.Column('vehicle_id', sa.Text(), nullable=False),
    sa.Column('vehicle_type', sa.Text(), nullable=True),
    sa.Column('vehicle_capacity_kg', sa.Numeric(precision=14, scale=3), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(vehicle_id)) > 0', name=op.f('ck_vehicles_vehicle_id_nonblank')),
    sa.CheckConstraint('vehicle_capacity_kg IS NULL OR vehicle_capacity_kg > 0', name=op.f('ck_vehicles_vehicle_capacity_positive')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_vehicles_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_vehicles_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('vehicle_id', name=op.f('pk_vehicles')),
    schema='analytics'
    )
    op.create_index('ix_vehicles_first_seen_run_id', 'vehicles', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_vehicles_last_seen_run_id', 'vehicles', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('warehouses',
    sa.Column('warehouse_id', sa.Text(), nullable=False),
    sa.Column('warehouse_city', sa.Text(), nullable=True),
    sa.Column('first_seen_run_id', sa.UUID(), nullable=False),
    sa.Column('last_seen_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(warehouse_id)) > 0', name=op.f('ck_warehouses_warehouse_id_nonblank')),
    sa.ForeignKeyConstraint(['first_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_warehouses_first_seen_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['last_seen_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_warehouses_last_seen_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('warehouse_id', name=op.f('pk_warehouses')),
    schema='analytics'
    )
    op.create_index('ix_warehouses_first_seen_run_id', 'warehouses', ['first_seen_run_id'], unique=False, schema='analytics')
    op.create_index('ix_warehouses_last_seen_run_id', 'warehouses', ['last_seen_run_id'], unique=False, schema='analytics')
    op.create_table('quarantined_records',
    sa.Column('quarantine_id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.Column('source_row_number', sa.BigInteger(), nullable=False),
    sa.Column('record_type', sa.Text(), nullable=False),
    sa.Column('business_key', sa.Text(), nullable=True),
    sa.Column('raw_record', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('reason_code', sa.Text(), nullable=False),
    sa.Column('reason_message', sa.Text(), nullable=True),
    sa.Column('resolution_status', sa.Text(), nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.Column('resolved_at', postgresql.TIMESTAMP(timezone=True), nullable=True),
    sa.CheckConstraint('length(btrim(reason_code)) > 0', name=op.f('ck_quarantined_records_reason_code_nonblank')),
    sa.CheckConstraint('length(btrim(record_type)) > 0', name=op.f('ck_quarantined_records_record_type_nonblank')),
    sa.CheckConstraint('length(btrim(resolution_status)) > 0', name=op.f('ck_quarantined_records_resolution_status_nonblank')),
    sa.CheckConstraint('resolved_at IS NULL OR resolved_at >= created_at', name=op.f('ck_quarantined_records_resolution_after_creation')),
    sa.CheckConstraint('source_row_number > 0', name=op.f('ck_quarantined_records_source_row_number_positive')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_quarantined_records_ingestion_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('quarantine_id', name=op.f('pk_quarantined_records')),
    schema='ops'
    )
    op.create_index('ix_quarantined_records_ingestion_run_id', 'quarantined_records', ['ingestion_run_id'], unique=False, schema='ops')
    op.create_index('ix_quarantined_records_unresolved', 'quarantined_records', ['ingestion_run_id'], unique=False, schema='ops', postgresql_where=sa.text('resolved_at IS NULL'))
    op.create_table('orders',
    sa.Column('order_id', sa.Text(), nullable=False),
    sa.Column('customer_id', sa.Text(), nullable=False),
    sa.Column('order_date', sa.Date(), nullable=False),
    sa.Column('order_status', sa.Text(), nullable=True),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(order_id)) > 0', name=op.f('ck_orders_order_id_nonblank')),
    sa.ForeignKeyConstraint(['customer_id'], ['analytics.customers.customer_id'], name=op.f('fk_orders_customer_id_customers')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_orders_ingestion_run_id_ingestion_runs')),
    sa.PrimaryKeyConstraint('order_id', name=op.f('pk_orders')),
    schema='analytics'
    )
    op.create_index('ix_orders_customer_order_date', 'orders', ['customer_id', 'order_date'], unique=False, schema='analytics')
    op.create_index('ix_orders_ingestion_run_id', 'orders', ['ingestion_run_id'], unique=False, schema='analytics')
    op.create_index('ix_orders_order_date', 'orders', ['order_date'], unique=False, schema='analytics')
    op.create_table('data_quality_events',
    sa.Column('event_id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.Column('quarantine_id', sa.BigInteger(), nullable=True),
    sa.Column('source_row_number', sa.BigInteger(), nullable=True),
    sa.Column('record_type', sa.Text(), nullable=False),
    sa.Column('business_key', sa.Text(), nullable=True),
    sa.Column('field_name', sa.Text(), nullable=True),
    sa.Column('rule_code', sa.Text(), nullable=False),
    sa.Column('issue_type', sa.Text(), nullable=False),
    sa.Column('severity', sa.Text(), nullable=False),
    sa.Column('action', sa.Text(), nullable=False),
    sa.Column('before_value', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('after_value', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.CheckConstraint('length(btrim(action)) > 0', name=op.f('ck_data_quality_events_action_nonblank')),
    sa.CheckConstraint('length(btrim(issue_type)) > 0', name=op.f('ck_data_quality_events_issue_type_nonblank')),
    sa.CheckConstraint('length(btrim(record_type)) > 0', name=op.f('ck_data_quality_events_record_type_nonblank')),
    sa.CheckConstraint('length(btrim(rule_code)) > 0', name=op.f('ck_data_quality_events_rule_code_nonblank')),
    sa.CheckConstraint('length(btrim(severity)) > 0', name=op.f('ck_data_quality_events_severity_nonblank')),
    sa.CheckConstraint('source_row_number IS NULL OR source_row_number > 0', name=op.f('ck_data_quality_events_source_row_number_positive')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_data_quality_events_ingestion_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['quarantine_id'], ['ops.quarantined_records.quarantine_id'], name=op.f('fk_data_quality_events_quarantine_id_quarantined_records'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('event_id', name=op.f('pk_data_quality_events')),
    schema='ops'
    )
    op.create_index('ix_data_quality_events_quarantine_id', 'data_quality_events', ['quarantine_id'], unique=False, schema='ops')
    op.create_index('ix_data_quality_events_run_severity', 'data_quality_events', ['ingestion_run_id', 'severity'], unique=False, schema='ops')
    op.create_table('order_lines',
    sa.Column('order_line_id', sa.Text(), nullable=False),
    sa.Column('order_id', sa.Text(), nullable=False),
    sa.Column('product_id', sa.Text(), nullable=False),
    sa.Column('supplier_id', sa.Text(), nullable=False),
    sa.Column('ordered_quantity', sa.Integer(), nullable=False),
    sa.Column('unit_price', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('order_value', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('unit_weight_kg', sa.Numeric(precision=14, scale=3), nullable=True),
    sa.Column('total_weight_kg', sa.Numeric(precision=14, scale=3), nullable=True),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('length(btrim(order_line_id)) > 0', name=op.f('ck_order_lines_order_line_id_nonblank')),
    sa.CheckConstraint('order_value IS NULL OR order_value >= 0', name=op.f('ck_order_lines_order_value_nonnegative')),
    sa.CheckConstraint('ordered_quantity > 0', name=op.f('ck_order_lines_ordered_quantity_positive')),
    sa.CheckConstraint('total_weight_kg IS NULL OR total_weight_kg >= 0', name=op.f('ck_order_lines_total_weight_nonnegative')),
    sa.CheckConstraint('unit_price IS NULL OR unit_price >= 0', name=op.f('ck_order_lines_unit_price_nonnegative')),
    sa.CheckConstraint('unit_weight_kg IS NULL OR unit_weight_kg >= 0', name=op.f('ck_order_lines_unit_weight_nonnegative')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_order_lines_ingestion_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['order_id'], ['analytics.orders.order_id'], name=op.f('fk_order_lines_order_id_orders')),
    sa.ForeignKeyConstraint(['product_id'], ['analytics.products.product_id'], name=op.f('fk_order_lines_product_id_products')),
    sa.ForeignKeyConstraint(['supplier_id'], ['analytics.suppliers.supplier_id'], name=op.f('fk_order_lines_supplier_id_suppliers')),
    sa.PrimaryKeyConstraint('order_line_id', name=op.f('pk_order_lines')),
    schema='analytics'
    )
    op.create_index('ix_order_lines_ingestion_run_id', 'order_lines', ['ingestion_run_id'], unique=False, schema='analytics')
    op.create_index('ix_order_lines_order_id', 'order_lines', ['order_id'], unique=False, schema='analytics')
    op.create_index('ix_order_lines_product_id', 'order_lines', ['product_id'], unique=False, schema='analytics')
    op.create_index('ix_order_lines_supplier_id', 'order_lines', ['supplier_id'], unique=False, schema='analytics')
    op.create_table('inventory_fulfillment',
    sa.Column('inventory_record_id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('order_line_id', sa.Text(), nullable=False),
    sa.Column('warehouse_id', sa.Text(), nullable=False),
    sa.Column('opening_stock', sa.Integer(), nullable=False),
    sa.Column('received_quantity', sa.Integer(), nullable=False),
    sa.Column('available_stock', sa.Integer(), nullable=False),
    sa.Column('dispatched_quantity', sa.Integer(), nullable=False),
    sa.Column('closing_stock', sa.Integer(), nullable=False),
    sa.Column('reorder_level', sa.Integer(), nullable=False),
    sa.Column('stockout_flag', sa.Boolean(), nullable=False),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('available_stock = opening_stock + received_quantity', name=op.f('ck_inventory_fulfillment_available_stock_equation')),
    sa.CheckConstraint('available_stock >= 0', name=op.f('ck_inventory_fulfillment_available_stock_nonnegative')),
    sa.CheckConstraint('closing_stock = available_stock - dispatched_quantity', name=op.f('ck_inventory_fulfillment_closing_stock_equation')),
    sa.CheckConstraint('closing_stock >= 0', name=op.f('ck_inventory_fulfillment_closing_stock_nonnegative')),
    sa.CheckConstraint('dispatched_quantity >= 0', name=op.f('ck_inventory_fulfillment_dispatched_quantity_nonnegative')),
    sa.CheckConstraint('opening_stock >= 0', name=op.f('ck_inventory_fulfillment_opening_stock_nonnegative')),
    sa.CheckConstraint('received_quantity >= 0', name=op.f('ck_inventory_fulfillment_received_quantity_nonnegative')),
    sa.CheckConstraint('reorder_level >= 0', name=op.f('ck_inventory_fulfillment_reorder_level_nonnegative')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_inventory_fulfillment_ingestion_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['order_line_id'], ['analytics.order_lines.order_line_id'], name=op.f('fk_inventory_fulfillment_order_line_id_order_lines')),
    sa.ForeignKeyConstraint(['warehouse_id'], ['analytics.warehouses.warehouse_id'], name=op.f('fk_inventory_fulfillment_warehouse_id_warehouses')),
    sa.PrimaryKeyConstraint('inventory_record_id', name=op.f('pk_inventory_fulfillment')),
    sa.UniqueConstraint('order_line_id', name=op.f('uq_inventory_fulfillment_order_line_id')),
    schema='analytics'
    )
    op.create_index('ix_inventory_fulfillment_ingestion_run_id', 'inventory_fulfillment', ['ingestion_run_id'], unique=False, schema='analytics')
    op.create_index('ix_inventory_fulfillment_stockout', 'inventory_fulfillment', ['warehouse_id'], unique=False, schema='analytics', postgresql_where=sa.text('stockout_flag IS true'))
    op.create_index('ix_inventory_fulfillment_warehouse_stockout', 'inventory_fulfillment', ['warehouse_id', 'stockout_flag'], unique=False, schema='analytics')
    op.create_table('production_records',
    sa.Column('production_order_id', sa.Text(), nullable=False),
    sa.Column('order_line_id', sa.Text(), nullable=False),
    sa.Column('plant_id', sa.Text(), nullable=False),
    sa.Column('planned_production_qty', sa.Integer(), nullable=False),
    sa.Column('actual_production_qty', sa.Integer(), nullable=False),
    sa.Column('planned_start_date', sa.Date(), nullable=True),
    sa.Column('actual_start_date', sa.Date(), nullable=True),
    sa.Column('planned_completion_date', sa.Date(), nullable=True),
    sa.Column('actual_completion_date', sa.Date(), nullable=True),
    sa.Column('defective_quantity', sa.Integer(), nullable=False),
    sa.Column('downtime_minutes', sa.Integer(), nullable=False),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('actual_completion_date IS NULL OR actual_start_date IS NULL OR actual_completion_date >= actual_start_date', name=op.f('ck_production_records_actual_completion_after_start')),
    sa.CheckConstraint('actual_production_qty >= 0', name=op.f('ck_production_records_actual_production_qty_nonnegative')),
    sa.CheckConstraint('defective_quantity <= actual_production_qty', name=op.f('ck_production_records_defective_not_above_actual')),
    sa.CheckConstraint('defective_quantity >= 0', name=op.f('ck_production_records_defective_quantity_nonnegative')),
    sa.CheckConstraint('downtime_minutes >= 0', name=op.f('ck_production_records_downtime_minutes_nonnegative')),
    sa.CheckConstraint('length(btrim(production_order_id)) > 0', name=op.f('ck_production_records_production_order_id_nonblank')),
    sa.CheckConstraint('planned_production_qty >= 0', name=op.f('ck_production_records_planned_production_qty_nonnegative')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_production_records_ingestion_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['order_line_id'], ['analytics.order_lines.order_line_id'], name=op.f('fk_production_records_order_line_id_order_lines')),
    sa.ForeignKeyConstraint(['plant_id'], ['analytics.plants.plant_id'], name=op.f('fk_production_records_plant_id_plants')),
    sa.PrimaryKeyConstraint('production_order_id', name=op.f('pk_production_records')),
    schema='analytics'
    )
    op.create_index('ix_production_records_ingestion_run_id', 'production_records', ['ingestion_run_id'], unique=False, schema='analytics')
    op.create_index('ix_production_records_order_line_id', 'production_records', ['order_line_id'], unique=False, schema='analytics')
    op.create_index('ix_production_records_plant_completion', 'production_records', ['plant_id', 'actual_completion_date'], unique=False, schema='analytics')
    op.create_table('shipments',
    sa.Column('shipment_id', sa.Text(), nullable=False),
    sa.Column('order_line_id', sa.Text(), nullable=False),
    sa.Column('carrier_id', sa.Text(), nullable=False),
    sa.Column('vehicle_id', sa.Text(), nullable=False),
    sa.Column('origin', sa.Text(), nullable=False),
    sa.Column('destination', sa.Text(), nullable=False),
    sa.Column('distance_km', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('pickup_date', sa.Date(), nullable=True),
    sa.Column('promised_delivery_date', sa.Date(), nullable=True),
    sa.Column('actual_delivery_date', sa.Date(), nullable=True),
    sa.Column('shipped_quantity', sa.Integer(), nullable=False),
    sa.Column('delivered_quantity', sa.Integer(), nullable=False),
    sa.Column('damaged_quantity', sa.Integer(), nullable=False),
    sa.Column('shipment_status', sa.Text(), nullable=True),
    sa.Column('freight_cost', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('freight_cost_per_kg', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('pickup_timestamp', postgresql.TIMESTAMP(timezone=True), nullable=True),
    sa.Column('delivered_timestamp', postgresql.TIMESTAMP(timezone=True), nullable=True),
    sa.Column('transit_time_hours', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('turnaround_time_hours', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('on_time_flag', sa.Boolean(), nullable=True),
    sa.Column('in_full_flag', sa.Boolean(), nullable=True),
    sa.Column('otif_flag', sa.Boolean(), nullable=True),
    sa.Column('vehicle_utilization_pct', sa.Numeric(precision=7, scale=3), nullable=True),
    sa.Column('delivery_delay_days', sa.Integer(), nullable=True),
    sa.Column('damage_pct', sa.Numeric(precision=7, scale=3), nullable=True),
    sa.Column('delay_reason', sa.Text(), nullable=True),
    sa.Column('ingestion_run_id', sa.UUID(), nullable=False),
    sa.CheckConstraint('damage_pct IS NULL OR damage_pct >= 0', name=op.f('ck_shipments_damage_pct_nonnegative')),
    sa.CheckConstraint('damaged_quantity <= shipped_quantity', name=op.f('ck_shipments_damaged_not_above_shipped')),
    sa.CheckConstraint('damaged_quantity >= 0', name=op.f('ck_shipments_damaged_quantity_nonnegative')),
    sa.CheckConstraint('delivered_quantity <= shipped_quantity', name=op.f('ck_shipments_delivered_not_above_shipped')),
    sa.CheckConstraint('delivered_quantity >= 0', name=op.f('ck_shipments_delivered_quantity_nonnegative')),
    sa.CheckConstraint('delivered_timestamp IS NULL OR pickup_timestamp IS NULL OR delivered_timestamp >= pickup_timestamp', name=op.f('ck_shipments_delivery_after_pickup')),
    sa.CheckConstraint('delivery_delay_days IS NULL OR delivery_delay_days >= 0', name=op.f('ck_shipments_delivery_delay_nonnegative')),
    sa.CheckConstraint('distance_km >= 0', name=op.f('ck_shipments_distance_nonnegative')),
    sa.CheckConstraint('freight_cost IS NULL OR freight_cost >= 0', name=op.f('ck_shipments_freight_cost_nonnegative')),
    sa.CheckConstraint('freight_cost_per_kg IS NULL OR freight_cost_per_kg >= 0', name=op.f('ck_shipments_freight_cost_per_kg_nonnegative')),
    sa.CheckConstraint('length(btrim(destination)) > 0', name=op.f('ck_shipments_destination_nonblank')),
    sa.CheckConstraint('length(btrim(origin)) > 0', name=op.f('ck_shipments_origin_nonblank')),
    sa.CheckConstraint('length(btrim(shipment_id)) > 0', name=op.f('ck_shipments_shipment_id_nonblank')),
    sa.CheckConstraint('otif_flag IS NULL OR on_time_flag IS NULL OR in_full_flag IS NULL OR otif_flag = (on_time_flag AND in_full_flag)', name=op.f('ck_shipments_otif_consistency')),
    sa.CheckConstraint('shipped_quantity >= 0', name=op.f('ck_shipments_shipped_quantity_nonnegative')),
    sa.CheckConstraint('transit_time_hours IS NULL OR transit_time_hours >= 0', name=op.f('ck_shipments_transit_time_nonnegative')),
    sa.CheckConstraint('turnaround_time_hours IS NULL OR turnaround_time_hours >= 0', name=op.f('ck_shipments_turnaround_time_nonnegative')),
    sa.CheckConstraint('vehicle_utilization_pct IS NULL OR vehicle_utilization_pct >= 0', name=op.f('ck_shipments_vehicle_utilization_nonnegative')),
    sa.ForeignKeyConstraint(['carrier_id'], ['analytics.carriers.carrier_id'], name=op.f('fk_shipments_carrier_id_carriers')),
    sa.ForeignKeyConstraint(['ingestion_run_id'], ['ops.ingestion_runs.ingestion_run_id'], name=op.f('fk_shipments_ingestion_run_id_ingestion_runs')),
    sa.ForeignKeyConstraint(['order_line_id'], ['analytics.order_lines.order_line_id'], name=op.f('fk_shipments_order_line_id_order_lines')),
    sa.ForeignKeyConstraint(['vehicle_id'], ['analytics.vehicles.vehicle_id'], name=op.f('fk_shipments_vehicle_id_vehicles')),
    sa.PrimaryKeyConstraint('shipment_id', name=op.f('pk_shipments')),
    schema='analytics'
    )
    op.create_index('ix_shipments_actual_delivery_date', 'shipments', ['actual_delivery_date'], unique=False, schema='analytics')
    op.create_index('ix_shipments_carrier_actual_delivery', 'shipments', ['carrier_id', 'actual_delivery_date'], unique=False, schema='analytics')
    op.create_index('ix_shipments_ingestion_run_id', 'shipments', ['ingestion_run_id'], unique=False, schema='analytics')
    op.create_index('ix_shipments_order_line_id', 'shipments', ['order_line_id'], unique=False, schema='analytics')
    op.create_index('ix_shipments_otif_failure', 'shipments', ['actual_delivery_date'], unique=False, schema='analytics', postgresql_where=sa.text('otif_flag IS false'))
    op.create_index('ix_shipments_promised_delivery_date', 'shipments', ['promised_delivery_date'], unique=False, schema='analytics')
    op.create_index('ix_shipments_vehicle_id', 'shipments', ['vehicle_id'], unique=False, schema='analytics')
def downgrade() -> None:
    op.drop_index('ix_shipments_vehicle_id', table_name='shipments', schema='analytics')
    op.drop_index('ix_shipments_promised_delivery_date', table_name='shipments', schema='analytics')
    op.drop_index('ix_shipments_otif_failure', table_name='shipments', schema='analytics', postgresql_where=sa.text('otif_flag IS false'))
    op.drop_index('ix_shipments_order_line_id', table_name='shipments', schema='analytics')
    op.drop_index('ix_shipments_ingestion_run_id', table_name='shipments', schema='analytics')
    op.drop_index('ix_shipments_carrier_actual_delivery', table_name='shipments', schema='analytics')
    op.drop_index('ix_shipments_actual_delivery_date', table_name='shipments', schema='analytics')
    op.drop_table('shipments', schema='analytics')
    op.drop_index('ix_production_records_plant_completion', table_name='production_records', schema='analytics')
    op.drop_index('ix_production_records_order_line_id', table_name='production_records', schema='analytics')
    op.drop_index('ix_production_records_ingestion_run_id', table_name='production_records', schema='analytics')
    op.drop_table('production_records', schema='analytics')
    op.drop_index('ix_inventory_fulfillment_warehouse_stockout', table_name='inventory_fulfillment', schema='analytics')
    op.drop_index('ix_inventory_fulfillment_stockout', table_name='inventory_fulfillment', schema='analytics', postgresql_where=sa.text('stockout_flag IS true'))
    op.drop_index('ix_inventory_fulfillment_ingestion_run_id', table_name='inventory_fulfillment', schema='analytics')
    op.drop_table('inventory_fulfillment', schema='analytics')
    op.drop_index('ix_order_lines_supplier_id', table_name='order_lines', schema='analytics')
    op.drop_index('ix_order_lines_product_id', table_name='order_lines', schema='analytics')
    op.drop_index('ix_order_lines_order_id', table_name='order_lines', schema='analytics')
    op.drop_index('ix_order_lines_ingestion_run_id', table_name='order_lines', schema='analytics')
    op.drop_table('order_lines', schema='analytics')
    op.drop_index('ix_data_quality_events_run_severity', table_name='data_quality_events', schema='ops')
    op.drop_index('ix_data_quality_events_quarantine_id', table_name='data_quality_events', schema='ops')
    op.drop_table('data_quality_events', schema='ops')
    op.drop_index('ix_orders_order_date', table_name='orders', schema='analytics')
    op.drop_index('ix_orders_ingestion_run_id', table_name='orders', schema='analytics')
    op.drop_index('ix_orders_customer_order_date', table_name='orders', schema='analytics')
    op.drop_table('orders', schema='analytics')
    op.drop_index('ix_quarantined_records_unresolved', table_name='quarantined_records', schema='ops', postgresql_where=sa.text('resolved_at IS NULL'))
    op.drop_index('ix_quarantined_records_ingestion_run_id', table_name='quarantined_records', schema='ops')
    op.drop_table('quarantined_records', schema='ops')
    op.drop_index('ix_warehouses_last_seen_run_id', table_name='warehouses', schema='analytics')
    op.drop_index('ix_warehouses_first_seen_run_id', table_name='warehouses', schema='analytics')
    op.drop_table('warehouses', schema='analytics')
    op.drop_index('ix_vehicles_last_seen_run_id', table_name='vehicles', schema='analytics')
    op.drop_index('ix_vehicles_first_seen_run_id', table_name='vehicles', schema='analytics')
    op.drop_table('vehicles', schema='analytics')
    op.drop_index('ix_suppliers_last_seen_run_id', table_name='suppliers', schema='analytics')
    op.drop_index('ix_suppliers_first_seen_run_id', table_name='suppliers', schema='analytics')
    op.drop_table('suppliers', schema='analytics')
    op.drop_index('ix_products_last_seen_run_id', table_name='products', schema='analytics')
    op.drop_index('ix_products_first_seen_run_id', table_name='products', schema='analytics')
    op.drop_table('products', schema='analytics')
    op.drop_index('ix_plants_last_seen_run_id', table_name='plants', schema='analytics')
    op.drop_index('ix_plants_first_seen_run_id', table_name='plants', schema='analytics')
    op.drop_table('plants', schema='analytics')
    op.drop_index('ix_customers_last_seen_run_id', table_name='customers', schema='analytics')
    op.drop_index('ix_customers_first_seen_run_id', table_name='customers', schema='analytics')
    op.drop_table('customers', schema='analytics')
    op.drop_index('ix_carriers_last_seen_run_id', table_name='carriers', schema='analytics')
    op.drop_index('ix_carriers_first_seen_run_id', table_name='carriers', schema='analytics')
    op.drop_table('carriers', schema='analytics')
    op.drop_index('ix_ingestion_runs_unresolved', table_name='ingestion_runs', schema='ops', postgresql_where=sa.text('completed_at IS NULL'))
    op.drop_index('ix_ingestion_runs_status_received_at', table_name='ingestion_runs', schema='ops')
    op.drop_index('ix_ingestion_runs_replay_of_run_id', table_name='ingestion_runs', schema='ops')
    op.drop_index('ix_ingestion_runs_file_id', table_name='ingestion_runs', schema='ops')
    op.drop_index('ix_ingestion_runs_failed', table_name='ingestion_runs', schema='ops', postgresql_where=sa.text('failure_code IS NOT NULL'))
    op.drop_table('ingestion_runs', schema='ops')
    op.drop_table('ingestion_files', schema='ops')
    op.execute(sa.text("DROP SCHEMA analytics"))
    op.execute(sa.text("DROP SCHEMA ops"))
