"""Retain published workflow history after a workflow is archived."""

import sqlalchemy as sa
from alembic import op

revision = "0009_workflow_archive"
down_revision = "0008_workflow_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflows", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("workflows", "archived_at")
