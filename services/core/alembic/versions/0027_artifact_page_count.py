"""Keep the page count of each uploaded PDF, so a run holds the credits it can use."""

import sqlalchemy as sa
from alembic import op

revision = "0027_artifact_page_count"
down_revision = "0026_deleted_cases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("artifacts", sa.Column("page_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("artifacts", "page_count")
