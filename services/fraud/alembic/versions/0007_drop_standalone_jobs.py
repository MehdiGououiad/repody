"""Drop standalone fraud_scan_attempts and fraud_jobs tables (retired by ADR 014)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("fraud_scan_attempts")
    op.drop_table("fraud_jobs")


def downgrade() -> None:
    op.create_table(
        "fraud_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=True),
        sa.Column("tenant_key", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("input_data", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("upload_finished", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("hatchet_run_id", sa.String(), nullable=True),
        sa.Column("attempt_id", sa.String(), nullable=True),
        sa.Column("analysis_id", sa.String(), sa.ForeignKey("fraud_analyses.id"), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_key", "idempotency_key"),
    )
    op.create_index("ix_fraud_jobs_status_created_at", "fraud_jobs", ["status", "created_at"])
    op.create_table(
        "fraud_scan_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), sa.ForeignKey("fraud_jobs.id"), nullable=False),
        sa.Column("cleanup_after", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_fraud_scan_attempts_job_id", "fraud_scan_attempts", ["job_id"])
    op.create_index(
        "ix_fraud_scan_attempts_cleanup_after", "fraud_scan_attempts", ["cleanup_after"]
    )
