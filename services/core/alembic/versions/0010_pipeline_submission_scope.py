"""Keep idempotency keys scoped to their pipeline submission type."""

from alembic import op

revision = "0010_pipeline_submission_scope"
down_revision = "0009_workflow_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE UNIQUE INDEX uq_pipeline_runs_account_kind_idempotency "
        "ON pipeline_runs (COALESCE(account_id, ''), kind, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )
    op.drop_index("uq_pipeline_runs_account_idempotency", table_name="pipeline_runs")


def downgrade() -> None:
    op.execute(
        "CREATE UNIQUE INDEX uq_pipeline_runs_account_idempotency "
        "ON pipeline_runs (COALESCE(account_id, ''), idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )
    op.drop_index("uq_pipeline_runs_account_kind_idempotency", table_name="pipeline_runs")
