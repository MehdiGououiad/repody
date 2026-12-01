"""Persist standalone Fraud jobs and their dispatch state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fraud_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String()),
        sa.Column("tenant_key", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128)),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("input_data", JSONB(none_as_null=True)),
        sa.Column("upload_finished", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("hatchet_run_id", sa.String()),
        sa.Column("attempt_id", sa.String()),
        sa.Column("analysis_id", sa.String(), sa.ForeignKey("fraud_analyses.id")),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_key", "idempotency_key"),
    )
    op.create_index("ix_fraud_jobs_status_created_at", "fraud_jobs", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("fraud_jobs")
