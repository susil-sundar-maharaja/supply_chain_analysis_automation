"""Add immutable M4 reconstruction checkpoints.

Revision ID: d4f82c9a17b3
Revises: a91d6e4c2b8f
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "d4f82c9a17b3"
down_revision = "a91d6e4c2b8f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "etl_checkpoints",
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("accepted_sha256", sa.Text(), nullable=False),
        sa.Column("dq_sha256", sa.Text(), nullable=False),
        sa.Column("transformation_version", sa.Text(), nullable=False),
        sa.Column("settings_sha256", sa.Text(), nullable=False),
        sa.Column("batch_status", sa.Text(), nullable=False),
        sa.Column("source_row_count", sa.BigInteger(), nullable=False),
        sa.Column("accepted_row_count", sa.BigInteger(), nullable=False),
        sa.Column("quarantined_row_count", sa.BigInteger(), nullable=False),
        sa.Column("duplicate_row_count", sa.BigInteger(), nullable=False),
        sa.Column("dq_event_count", sa.BigInteger(), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("accepted_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_etl_checkpoints_accepted_sha256_format")),
        sa.CheckConstraint("dq_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_etl_checkpoints_dq_sha256_format")),
        sa.CheckConstraint("settings_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_etl_checkpoints_settings_sha256_format")),
        sa.CheckConstraint("length(btrim(transformation_version)) > 0", name=op.f("ck_etl_checkpoints_transformation_version_nonblank")),
        sa.CheckConstraint("batch_status IN ('READY_FOR_LOADING', 'REJECTED')", name=op.f("ck_etl_checkpoints_batch_status_valid")),
        sa.CheckConstraint("source_row_count >= 0 AND accepted_row_count >= 0 AND quarantined_row_count >= 0 AND duplicate_row_count >= 0 AND dq_event_count >= 0", name=op.f("ck_etl_checkpoints_counts_nonnegative")),
        sa.ForeignKeyConstraint(["ingestion_run_id"], ["ops.ingestion_runs.ingestion_run_id"], name=op.f("fk_etl_checkpoints_ingestion_run_id_ingestion_runs")),
        sa.PrimaryKeyConstraint("ingestion_run_id", name=op.f("pk_etl_checkpoints")),
        schema="ops",
    )


def downgrade() -> None:
    op.drop_table("etl_checkpoints", schema="ops")
