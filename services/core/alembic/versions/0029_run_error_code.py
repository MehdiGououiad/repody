"""Say why a run failed in a way the apps can explain in the user's language."""

import sqlalchemy as sa
from alembic import op

revision = "0029_run_error_code"
down_revision = "0028_case_contents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("pipeline_runs", sa.Column("error_code", sa.String(32), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("pipeline_runs", "error_code")
