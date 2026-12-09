"""Approval tasks can be ``cancelled``: their run ended before anyone decided.

Widens ``ck_approval_tasks_status``. The new constraint is added ``NOT VALID`` and validated
afterwards, so the table is not locked while existing rows are checked (PostgreSQL docs,
ALTER TABLE: "ADD table_constraint ... NOT VALID").

Revision ID: 0019_approval_cancelled
Revises: 0018_drop_artifacts_sha256_index
Create Date: 2026-12-09
"""

from alembic import op

revision = "0019_approval_cancelled"
down_revision = "0018_drop_artifacts_sha256_index"
branch_labels = None
depends_on = None

_OLD = "'waiting_maker', 'waiting_checker', 'approved', 'rejected', 'returned_to_maker'"
_NEW = _OLD + ", 'cancelled'"


def _replace(values: str) -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(op.f("ck_approval_tasks_status"), "approval_tasks", type_="check")
    op.execute(
        "ALTER TABLE approval_tasks ADD CONSTRAINT ck_approval_tasks_status "
        f"CHECK (status IN ({values})) NOT VALID"
    )
    op.execute("ALTER TABLE approval_tasks VALIDATE CONSTRAINT ck_approval_tasks_status")


def upgrade() -> None:
    _replace(_NEW)


def downgrade() -> None:
    op.execute("UPDATE approval_tasks SET status = 'rejected' WHERE status = 'cancelled'")
    _replace(_OLD)
