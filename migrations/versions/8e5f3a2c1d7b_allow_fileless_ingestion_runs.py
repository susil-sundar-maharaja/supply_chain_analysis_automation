"""Allow rejected or failed ingestion runs without a canonical file.

Revision ID: 8e5f3a2c1d7b
Revises: 537b44e1f4d2
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "8e5f3a2c1d7b"
down_revision = "537b44e1f4d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "ingestion_runs",
        "file_id",
        schema="ops",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "ingestion_runs",
        "file_id",
        schema="ops",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
    )
