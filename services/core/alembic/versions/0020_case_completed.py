"""Cases can be ``completed``: their pipeline finished with no review to decide.

Before, a run that ended ``done`` without a Four-Eyes gate left its case ``in_progress`` for good.
Widens ``ck_cases_status`` (added ``NOT VALID``, then validated, so the table is not locked while
existing rows are checked) and moves those cases to ``completed``.

Revision ID: 0020_case_completed
Revises: 0019_approval_cancelled
Create Date: 2026-12-09
"""

from alembic import op

revision = "0020_case_completed"
down_revision = "0019_approval_cancelled"
branch_labels = None
depends_on = None

_OLD = (
    "'open', 'in_progress', 'waiting_maker', 'waiting_checker', 'approved', 'rejected', 'failed'"
)
_NEW = _OLD + ", 'completed'"


def _replace(values: str) -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(op.f("ck_cases_status"), "cases", type_="check")
    op.execute(
        f"ALTER TABLE cases ADD CONSTRAINT ck_cases_status CHECK (status IN ({values})) NOT VALID"
    )
    op.execute("ALTER TABLE cases VALIDATE CONSTRAINT ck_cases_status")


def upgrade() -> None:
    _replace(_NEW)
    # Every account's rows: the cases table forces row-level security.
    op.execute("SELECT set_config('app.is_platform_admin', 'true', true)")
    op.execute(
        """
        UPDATE cases SET status = 'completed'
        WHERE status = 'in_progress'
          AND EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.case_id = cases.id AND r.status = 'done')
          AND NOT EXISTS (
            SELECT 1 FROM pipeline_runs r
            WHERE r.case_id = cases.id
              AND r.status IN ('queued', 'running', 'waiting_approval')
          )
        """
    )


def downgrade() -> None:
    op.execute("SELECT set_config('app.is_platform_admin', 'true', true)")
    op.execute("UPDATE cases SET status = 'in_progress' WHERE status = 'completed'")
    _replace(_OLD)
