"""Keep grants and native extraction debits in Core without backfilling history."""

import sqlalchemy as sa
from alembic import op

revision = "0011_core_credit_entries"
down_revision = "0010_pipeline_submission_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credit_entries",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(128), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("pipeline_id", sa.String(), nullable=True),
        sa.Column("stage_index", sa.Integer(), nullable=True),
        sa.Column("request_key", sa.String(128), nullable=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("actor_sub", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind = 'grant' AND amount > 0 AND account_id IS NOT NULL"
    " AND request_key IS NOT NULL AND pipeline_id IS NULL AND stage_index IS NULL"
    " OR kind = 'extraction' AND amount < 0 AND request_key IS NULL"
    " AND pipeline_id IS NOT NULL AND stage_index IS NOT NULL AND stage_index >= 0",
            name=op.f("ck_credit_entries_source"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_entries")),
        sa.UniqueConstraint(
            "account_id", "request_key", name=op.f("uq_credit_entries_account_id_request_key")
        ),
        sa.UniqueConstraint(
            "pipeline_id", "stage_index", name=op.f("uq_credit_entries_pipeline_id_stage_index")
        ),
    )
    op.create_index(op.f("ix_credit_entries_account_id"), "credit_entries", ["account_id"])


def downgrade() -> None:
    op.drop_table("credit_entries")
