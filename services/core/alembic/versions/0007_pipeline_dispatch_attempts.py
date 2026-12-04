"""Count each queued pipeline's failed dispatch attempts.

The recovery cron retried an undispatchable row forever, and the oldest 20 such rows blocked every
newer one. A row now fails after a bounded number of attempts.

Revision ID: 0007_pipeline_dispatch_attempts
Revises: 0006_approval_decision_outbox
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_pipeline_dispatch_attempts"
down_revision: str | None = "0006_approval_decision_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_runs",
        sa.Column("dispatch_attempts", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("pipeline_runs", "dispatch_attempts")
