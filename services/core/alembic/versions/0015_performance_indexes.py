"""Add hot RLS/outbox composite indexes and drop redundant single-column indexes."""

import sqlalchemy as sa
from alembic import op

revision = "0015_performance_indexes"
down_revision = "0014_audit_chains_rls_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")

    # Partial index for the 1-minute pipeline dispatch recovery outbox cron.
    op.create_index(
        "ix_pipeline_runs_pending_dispatch",
        "pipeline_runs",
        ["dispatch_attempts", "created_at"],
        unique=False,
        postgresql_where=sa.text(
            "hatchet_run_id IS NULL AND dispatch_input IS NOT NULL AND status = 'queued'"
        ),
    )

    # Tenant-leading / partition-leading composite indexes for hot RLS list & window queries.
    op.create_index(
        "ix_cases_account_created_id",
        "cases",
        ["account_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_account_seq",
        "audit_events",
        ["account_id", "seq"],
        unique=False,
    )
    op.create_index(
        "ix_approval_tasks_case_created_id",
        "approval_tasks",
        ["case_id", "created_at", "id"],
        unique=False,
    )

    # Drop single-column indexes fully superseded by composite/unique indexes with the same prefix.
    op.drop_index(op.f("ix_cases_account_id"), table_name="cases")
    op.drop_index(op.f("ix_pipeline_runs_account_id"), table_name="pipeline_runs")
    op.drop_index(
        op.f("ix_pipeline_stage_results_account_id"), table_name="pipeline_stage_results"
    )
    op.drop_index(
        op.f("ix_pipeline_stage_results_pipeline_run_id"), table_name="pipeline_stage_results"
    )
    op.drop_index(op.f("ix_approval_tasks_case_id"), table_name="approval_tasks")
    op.drop_index(op.f("ix_audit_checkpoints_chain_key"), table_name="audit_checkpoints")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")

    op.create_index(
        op.f("ix_audit_checkpoints_chain_key"), "audit_checkpoints", ["chain_key"], unique=False
    )
    op.create_index(op.f("ix_approval_tasks_case_id"), "approval_tasks", ["case_id"], unique=False)
    op.create_index(
        op.f("ix_pipeline_stage_results_pipeline_run_id"),
        "pipeline_stage_results",
        ["pipeline_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_account_id"),
        "pipeline_stage_results",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_pipeline_runs_account_id"), "pipeline_runs", ["account_id"], unique=False
    )
    op.create_index(op.f("ix_cases_account_id"), "cases", ["account_id"], unique=False)

    op.drop_index("ix_approval_tasks_case_created_id", table_name="approval_tasks")
    op.drop_index("ix_audit_events_account_seq", table_name="audit_events")
    op.drop_index("ix_cases_account_created_id", table_name="cases")
    op.drop_index("ix_pipeline_runs_pending_dispatch", table_name="pipeline_runs")
