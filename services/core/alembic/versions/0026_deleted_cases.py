"""Keep what is left to clean up after a case is deleted: its running work and its files."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026_deleted_cases"
down_revision = "0025_pipeline_stage_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deleted_cases",
        sa.Column("case_id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=True),
        sa.Column("file_prefixes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("other_files", postgresql.JSONB(), nullable=False),
        sa.Column("hatchet_run_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("runs_stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("case_id", name=op.f("pk_deleted_cases")),
    )
    op.execute("ALTER TABLE deleted_cases ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE deleted_cases FORCE ROW LEVEL SECURITY")
    owned = """(
        (SELECT current_setting('app.is_platform_admin', true)) = 'true'
        OR (
            NULLIF((SELECT current_setting('app.tenant_id', true)), '') IS NOT NULL
            AND account_id = (SELECT current_setting('app.tenant_id', true))
        )
    )"""
    op.execute(
        "CREATE POLICY deleted_cases_tenant_isolation ON deleted_cases "
        f"USING {owned} WITH CHECK {owned}"
    )


def downgrade() -> None:
    op.drop_table("deleted_cases")
