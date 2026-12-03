"""Record whether each Checker decision's Hatchet event was pushed (a one-column outbox).

The decision commits before its event is pushed; when the push fails, the waiting pipeline would
not wake until its deadline. ``decision_event_pushed_at`` stays NULL until the push succeeds, and
the upkeep cron pushes what is left.

Revision ID: 0006_approval_decision_outbox
Revises: 0005_status_and_module_checks
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_approval_decision_outbox"
down_revision: str | None = "0005_status_and_module_checks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "approval_tasks",
        sa.Column("decision_event_pushed_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Decisions taken before this revision were pushed then (or their pipelines have ended).
    op.execute(
        "UPDATE approval_tasks SET decision_event_pushed_at = checker_decided_at "
        "WHERE checker_decided_at IS NOT NULL"
    )
    op.create_index(
        "ix_approval_tasks_decision_event_pending",
        "approval_tasks",
        ["checker_decided_at"],
        postgresql_where=sa.text(
            "checker_decided_at IS NOT NULL AND decision_event_pushed_at IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_approval_tasks_decision_event_pending", table_name="approval_tasks")
    op.drop_column("approval_tasks", "decision_event_pushed_at")
