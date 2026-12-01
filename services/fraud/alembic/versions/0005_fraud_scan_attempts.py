"""Track evidence from standalone Fraud attempts."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fraud_scan_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), sa.ForeignKey("fraud_jobs.id"), nullable=False),
        sa.Column("cleanup_after", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_fraud_scan_attempts_job_id", "fraud_scan_attempts", ["job_id"])
    op.create_index("ix_fraud_scan_attempts_cleanup_after", "fraud_scan_attempts", ["cleanup_after"])
    op.execute(
        """
        INSERT INTO fraud_scan_attempts (id, job_id, cleanup_after)
        SELECT attempt_id, id, now() + interval '20 minutes'
        FROM fraud_jobs
        WHERE attempt_id IS NOT NULL AND analysis_id IS NULL
        """
    )


def downgrade() -> None:
    op.drop_table("fraud_scan_attempts")
