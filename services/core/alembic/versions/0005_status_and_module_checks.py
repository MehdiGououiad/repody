"""Add the CHECK constraints the models declare but 0001 never created.

``cases.status``, ``approval_tasks.status`` and ``artifacts.module`` were created as plain strings
(``sa.Enum(native_enum=False)`` without ``create_constraint``, which SQLAlchemy 2.x defaults to
False), so any value could be stored. The values are the models' ``Literal`` types.

Revision ID: 0005_status_and_module_checks
Revises: 0004_control_plane_stages
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_status_and_module_checks"
down_revision: str | None = "0004_control_plane_stages"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECKS = (
    (
        "ck_cases_status",
        "cases",
        "status IN ('open', 'in_progress', 'waiting_maker', 'waiting_checker', 'approved', "
        "'rejected', 'failed')",
    ),
    (
        "ck_approval_tasks_status",
        "approval_tasks",
        "status IN ('waiting_maker', 'waiting_checker', 'approved', 'rejected', "
        "'returned_to_maker')",
    ),
    ("ck_artifacts_module", "artifacts", "module IN ('core', 'idp', 'fraud', 'operator')"),
)


def upgrade() -> None:
    for name, table, condition in _CHECKS:
        # The naming convention would prefix "ck_<table>_" again: pass the final name as-is.
        op.create_check_constraint(op.f(name), table, condition)


def downgrade() -> None:
    for name, table, _ in reversed(_CHECKS):
        op.drop_constraint(op.f(name), table, type_="check")
