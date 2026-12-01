"""Preserve artifact locations and unacknowledged pipeline dispatches."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0002_artifact_bucket"
down_revision = "0001_initial_core_schema"


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("bucket", sa.String(), nullable=True))
    op.add_column("pipeline_runs", sa.Column("dispatch_input", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "dispatch_input")
    op.drop_column("artifacts", "bucket")
