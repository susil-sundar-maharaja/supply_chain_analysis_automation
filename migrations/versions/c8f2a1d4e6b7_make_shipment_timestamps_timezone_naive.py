"""Preserve shipment source timestamps as timezone-naive wall-clock values.

Revision ID: c8f2a1d4e6b7
Revises: 8e5f3a2c1d7b
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "c8f2a1d4e6b7"
down_revision = "8e5f3a2c1d7b"
branch_labels = None
depends_on = None


_EMPTY_SHIPMENTS_GUARD = sa.text(
    """
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM analytics.shipments LIMIT 1) THEN
            RAISE EXCEPTION
                'shipment timestamp type migration requires an empty analytics.shipments table';
        END IF;
    END
    $$
    """
)


def upgrade() -> None:
    """Change shipment timestamps without inventing conversion timezone semantics."""
    op.execute(_EMPTY_SHIPMENTS_GUARD)
    for column_name in ("pickup_timestamp", "delivered_timestamp"):
        op.alter_column(
            "shipments",
            column_name,
            schema="analytics",
            existing_type=postgresql.TIMESTAMP(timezone=True),
            type_=postgresql.TIMESTAMP(timezone=False),
            existing_nullable=True,
        )


def downgrade() -> None:
    """Restore TIMESTAMPTZ only when no wall-clock business rows exist."""
    op.execute(_EMPTY_SHIPMENTS_GUARD)
    for column_name in ("pickup_timestamp", "delivered_timestamp"):
        op.alter_column(
            "shipments",
            column_name,
            schema="analytics",
            existing_type=postgresql.TIMESTAMP(timezone=False),
            type_=postgresql.TIMESTAMP(timezone=True),
            existing_nullable=True,
        )
