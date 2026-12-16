"""Keep the values read from a case's documents on the case, in their order, to export them."""

import sqlalchemy as sa
from alembic import op

revision = "0030_case_values"
down_revision = "0029_run_error_code"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("cases", sa.Column("extracted", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("cases", "extracted")
