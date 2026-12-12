"""Keep request identity after dispatch clears the Hatchet payload."""

import sqlalchemy as sa
from alembic import op

revision = "0021_submission_fingerprint"
down_revision = "0020_case_completed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("pipeline_runs", sa.Column("request_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "request_sha256")
