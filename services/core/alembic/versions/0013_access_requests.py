"""Store public access requests and hourly intake limits in Core."""

import sqlalchemy as sa
from alembic import op

revision = "0013_access_requests"
down_revision = "0012_credit_reservations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "access_requests",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("company", sa.String(200), nullable=False),
        sa.Column("sector", sa.String(100), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("locale", sa.String(2), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("account_id", sa.String()),
        sa.Column("decided_by", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('new', 'approved', 'declined')",
            name=op.f("ck_access_requests_valid_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_access_requests")),
    )
    op.create_index(
        "ix_access_requests_pending_email",
        "access_requests",
        ["email"],
        unique=True,
        postgresql_where=sa.text("status = 'new'"),
    )
    op.create_index(
        "ix_access_requests_status_created", "access_requests", ["status", "created_at"]
    )
    op.create_table(
        "access_request_windows",
        sa.Column("network_key", sa.String(64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint(
            "network_key", "started_at", name=op.f("pk_access_request_windows")
        ),
    )
    op.create_index("ix_access_request_windows_started", "access_request_windows", ["started_at"])


def downgrade() -> None:
    op.drop_table("access_request_windows")
    op.drop_table("access_requests")
