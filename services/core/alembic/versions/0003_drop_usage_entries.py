"""Drop the unused usage_entries table: nothing ever wrote to it (ADR 014)."""

import sqlalchemy as sa

from alembic import op

revision = "0003_drop_usage_entries"
down_revision = "0002_artifact_bucket"


def upgrade() -> None:
    op.drop_index(op.f("ix_usage_entries_account_id"), table_name="usage_entries")
    op.drop_table("usage_entries")


def downgrade() -> None:
    op.create_table(
        "usage_entries",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column(
            "module",
            sa.Enum("core", "idp", "fraud", "operator", name="modulesource", native_enum=False),
            nullable=False,
        ),
        sa.Column("unit_kind", sa.String(), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("case_id", sa.String(), nullable=True),
        sa.Column("pending", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_usage_entries_case_id_cases"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_entries")),
    )
    op.create_index(
        op.f("ix_usage_entries_account_id"), "usage_entries", ["account_id"], unique=False
    )
