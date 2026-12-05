"""Track pending extraction credits independently from the settled ledger."""

import sqlalchemy as sa
from alembic import op


revision = "0012_credit_reservations"
down_revision = "0011_core_credit_entries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credit_reservations",
        sa.Column("pipeline_id", sa.String(), nullable=False),
        sa.Column("stage_index", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.String(128), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("started", sa.Boolean(), server_default="false", nullable=False),
        sa.CheckConstraint("amount > 0", name=op.f("ck_credit_reservations_amount_positive")),
        sa.ForeignKeyConstraint(
            ["pipeline_id"], ["pipeline_runs.id"],
            name=op.f("fk_credit_reservations_pipeline_id_pipeline_runs"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("pipeline_id", "stage_index", name=op.f("pk_credit_reservations")),
    )
    op.create_index(op.f("ix_credit_reservations_account_id"), "credit_reservations", ["account_id"])


def downgrade() -> None:
    op.drop_table("credit_reservations")
