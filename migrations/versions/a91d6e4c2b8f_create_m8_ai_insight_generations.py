"""Create the separate M8 AI generation lifecycle.

Revision ID: a91d6e4c2b8f
Revises: f6a7b8c9d0e1
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "a91d6e4c2b8f"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_insight_generations",
        sa.Column("generation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_key", sa.Text(), nullable=False),
        sa.Column("filter_hash", sa.Text(), nullable=False),
        sa.Column("evidence_hash", sa.Text(), nullable=False),
        sa.Column("generation_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("evidence_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("validated_output", postgresql.JSONB()),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("lease_expires_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("finished_at", postgresql.TIMESTAMP(timezone=True)),
        sa.Column("prompt_tokens", sa.Integer()),
        sa.Column("completion_tokens", sa.Integer()),
        sa.Column("total_tokens", sa.Integer()),
        sa.Column("safe_error_code", sa.Text()),
        sa.PrimaryKeyConstraint("generation_id", name=op.f("pk_ai_insight_generations")),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"], ["ops.ingestion_runs.ingestion_run_id"],
            name=op.f("fk_ai_insight_generations_ingestion_run_id_ingestion_runs"),
        ),
        sa.UniqueConstraint("request_key", "generation_no", name=op.f("uq_ai_insight_generations_request_key_generation_no")),
        sa.CheckConstraint("generation_no > 0", name=op.f("ck_ai_insight_generations_generation_no_positive")),
        sa.CheckConstraint("status IN ('PENDING', 'SUCCEEDED', 'FAILED')", name=op.f("ck_ai_insight_generations_status_valid")),
        sa.CheckConstraint(
            "request_key ~ '^[0-9a-f]{64}$' AND filter_hash ~ '^[0-9a-f]{64}$' "
            "AND evidence_hash ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_ai_insight_generations_hashes_sha256"),
        ),
        sa.CheckConstraint(
            "length(btrim(model_id)) > 0 AND length(btrim(prompt_version)) > 0 "
            "AND length(btrim(schema_version)) > 0",
            name=op.f("ck_ai_insight_generations_identifiers_nonblank"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(evidence_snapshot) = 'object' "
            "AND octet_length(evidence_snapshot::text) <= 16384",
            name=op.f("ck_ai_insight_generations_evidence_bounded"),
        ),
        sa.CheckConstraint(
            "validated_output IS NULL OR (jsonb_typeof(validated_output) = 'object' "
            "AND octet_length(validated_output::text) <= 16384)",
            name=op.f("ck_ai_insight_generations_output_bounded"),
        ),
        sa.CheckConstraint(
            "created_at <= started_at AND started_at < lease_expires_at "
            "AND (finished_at IS NULL OR finished_at >= started_at)",
            name=op.f("ck_ai_insight_generations_timestamps_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND finished_at IS NULL AND validated_output IS NULL "
            "AND safe_error_code IS NULL) OR "
            "(status = 'SUCCEEDED' AND finished_at IS NOT NULL AND validated_output IS NOT NULL "
            "AND safe_error_code IS NULL) OR "
            "(status = 'FAILED' AND finished_at IS NOT NULL AND validated_output IS NULL "
            "AND safe_error_code IS NOT NULL)",
            name=op.f("ck_ai_insight_generations_outcome_consistent"),
        ),
        sa.CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0) AND "
            "(completion_tokens IS NULL OR completion_tokens >= 0) AND "
            "(total_tokens IS NULL OR total_tokens >= 0)",
            name=op.f("ck_ai_insight_generations_tokens_nonnegative"),
        ),
        sa.CheckConstraint(
            "safe_error_code IS NULL OR safe_error_code IN "
            "('LEASE_EXPIRED', 'AUTHENTICATION', 'RATE_LIMIT', 'TIMEOUT', "
            "'PROVIDER_UNAVAILABLE', 'INVALID_OUTPUT', 'PROVIDER_ERROR')",
            name=op.f("ck_ai_insight_generations_safe_error_code_valid"),
        ),
        schema="ops",
    )
    op.create_index(
        "ix_ai_insight_generations_pending_request", "ai_insight_generations", ["request_key"],
        unique=True, schema="ops", postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_ai_insight_generations_run_created_at", "ai_insight_generations",
        ["ingestion_run_id", sa.text("created_at DESC")], schema="ops",
    )


def downgrade() -> None:
    op.drop_index("ix_ai_insight_generations_run_created_at", table_name="ai_insight_generations", schema="ops")
    op.drop_index("ix_ai_insight_generations_pending_request", table_name="ai_insight_generations", schema="ops")
    op.drop_table("ai_insight_generations", schema="ops")
