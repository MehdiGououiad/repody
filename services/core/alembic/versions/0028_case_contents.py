"""Keep what a case's documents say on the case, to show it in the list and to search it."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0028_case_contents"
down_revision = "0027_artifact_page_count"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "cases", sa.Column("headline", postgresql.JSONB(), nullable=False, server_default="[]")
    )
    op.add_column("cases", sa.Column("search_text", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("cases", "search_text")
    op.drop_column("cases", "headline")
