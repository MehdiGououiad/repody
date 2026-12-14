"""Track the active stage and start timestamp on pipeline runs for live UI progress."""

import sqlalchemy as sa
from alembic import op

revision = "0025_pipeline_stage_progress"
down_revision = "0024_idp_stage_handoff"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("pipeline_runs", sa.Column("current_stage_index", sa.Integer(), nullable=True))
    op.add_column(
        "pipeline_runs", sa.Column("current_stage_kind", sa.String(length=32), nullable=True)
    )
    op.add_column(
        "pipeline_runs",
        sa.Column("stage_started_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("pipeline_runs", "stage_started_at")
    op.drop_column("pipeline_runs", "current_stage_kind")
    op.drop_column("pipeline_runs", "current_stage_index")
