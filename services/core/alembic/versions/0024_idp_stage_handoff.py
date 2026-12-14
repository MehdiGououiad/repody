"""Persist the private IDP handoff atomically with its stage receipt."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024_idp_stage_handoff"
down_revision = "0023_case_submissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("pipeline_stage_results", sa.Column("idp_handoff", JSONB()))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("pipeline_stage_results", "idp_handoff")
