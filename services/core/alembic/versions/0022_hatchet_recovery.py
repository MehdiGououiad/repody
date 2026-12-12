"""Keep cancellation intent and schedule acknowledged workflow checks under pipeline RLS."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0022_hatchet_recovery"
down_revision = "0021_submission_fingerprint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("pipeline_runs", sa.Column("pending_cancellations", ARRAY(sa.Text())))
    op.add_column("pipeline_runs", sa.Column("hatchet_check_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_pipeline_runs_hatchet_check",
        "pipeline_runs",
        ["hatchet_check_at"],
        postgresql_where=sa.text(
            "pending_cancellations IS NOT NULL OR (hatchet_run_id IS NOT NULL AND finished_at IS NULL)"
        ),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_pipeline_runs_hatchet_check", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "hatchet_check_at")
    op.drop_column("pipeline_runs", "pending_cancellations")
