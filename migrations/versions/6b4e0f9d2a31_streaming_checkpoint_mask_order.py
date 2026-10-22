"""Add ordered v2 M4 invalid-mask metadata and bounded recovery indexes.

Revision ID: 6b4e0f9d2a31
Revises: d4f82c9a17b3
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "6b4e0f9d2a31"
down_revision = "d4f82c9a17b3"
branch_labels = None
depends_on = None

_MASK_COLUMNS = (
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
_EXPECTED_ARRAY = "ARRAY[" + ",".join("'" + name + "'" for name in _MASK_COLUMNS) + "]::text[]"


def upgrade() -> None:
    op.add_column(
        "etl_checkpoints",
        sa.Column("invalid_mask_order", postgresql.ARRAY(sa.Text()), nullable=True),
        schema="ops",
    )
    op.create_check_constraint(
        op.f("ck_etl_checkpoints_v2_mask_order"),
        "etl_checkpoints",
        "(invalid_mask_order IS NULL AND transformation_version NOT LIKE 'm4-v2:%') "
        "OR (invalid_mask_order IS NOT NULL "
        "AND transformation_version ~ '^m4-v2:[0-9a-f]{64}:[0-9a-f]{64}$' "
        "AND array_ndims(invalid_mask_order) = 1 "
        "AND array_lower(invalid_mask_order, 1) = 1 "
        "AND cardinality(invalid_mask_order) = 43 "
        "AND array_position(invalid_mask_order, NULL) IS NULL "
        f"AND invalid_mask_order @> {_EXPECTED_ARRAY})",
        schema="ops",
    )
    op.create_index(
        "ix_quarantined_records_run_quarantine_id", "quarantined_records",
        ["ingestion_run_id", "quarantine_id"], schema="ops",
    )
    op.create_index(
        "ix_data_quality_events_run_event_id", "data_quality_events",
        ["ingestion_run_id", "event_id"], schema="ops",
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM ops.etl_checkpoints "
        "WHERE transformation_version LIKE 'm4-v2:%' OR invalid_mask_order IS NOT NULL)"
    )):
        raise RuntimeError("Refusing to remove v2 checkpoint metadata")
    op.drop_index("ix_data_quality_events_run_event_id", table_name="data_quality_events", schema="ops")
    op.drop_index("ix_quarantined_records_run_quarantine_id", table_name="quarantined_records", schema="ops")
    op.drop_constraint(op.f("ck_etl_checkpoints_v2_mask_order"), "etl_checkpoints", schema="ops", type_="check")
    op.drop_column("etl_checkpoints", "invalid_mask_order", schema="ops")
