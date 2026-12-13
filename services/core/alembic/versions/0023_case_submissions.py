"""Remember verified standalone submissions on their tenant-scoped case."""

import sqlalchemy as sa
from alembic import op

revision = "0023_case_submissions"
down_revision = "0022_hatchet_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("cases", sa.Column("submission_key", sa.String(64)))
    op.add_column("cases", sa.Column("request_sha256", sa.String(64)))
    op.create_index(
        "uq_cases_submission_key",
        "cases",
        ["submission_key"],
        unique=True,
        postgresql_where=sa.text("submission_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("uq_cases_submission_key", table_name="cases")
    op.drop_column("cases", "request_sha256")
    op.drop_column("cases", "submission_key")
