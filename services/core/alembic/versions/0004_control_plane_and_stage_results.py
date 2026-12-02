"""Add control-plane stage results, artifact ordering/attribution, and fix artifact kind CHECK.

Revision ID: 0004_control_plane_and_stage_results
Revises: 0003_drop_usage_entries
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_control_plane_and_stage_results"
down_revision: str | None = "0003_drop_usage_entries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_ARTIFACT_KINDS = (
    "'source_document', 'pdf_revision_diff', 'forensic_heatmap', "
    "'browser_screenshot', 'playwright_trace', 'json_report'"
)
_NEW_ARTIFACT_KINDS = (
    "'source_document', 'page_preview', 'pdf_revision_diff', 'forensic_heatmap', "
    "'browser_screenshot', 'playwright_trace', 'json_report'"
)
_OLD_PIPELINE_STATUSES = "'queued', 'running', 'waiting_approval', 'done', 'rejected', 'failed'"
_NEW_PIPELINE_STATUSES = (
    "'queued', 'running', 'waiting_approval', 'done', 'rejected', 'failed', 'cancelled'"
)


def upgrade() -> None:
    # 1. Artifacts: fix CHECK constraint to include 'page_preview' and add position/attribution.
    op.execute("ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifactkind")
    op.execute("ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS ck_artifacts_kind")
    op.create_check_constraint(
        "ck_artifacts_kind",
        "artifacts",
        f"kind IN ({_NEW_ARTIFACT_KINDS})",
    )
    op.add_column(
        "artifacts",
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("artifacts", sa.Column("source_artifact_id", sa.String(), nullable=True))
    op.add_column("artifacts", sa.Column("page", sa.Integer(), nullable=True))

    # 2. Pipeline runs: add 'cancelled' status, account_id, kind, idempotency, error, approval link.
    op.execute("ALTER TABLE pipeline_runs DROP CONSTRAINT IF EXISTS pipelinestatus")
    op.execute("ALTER TABLE pipeline_runs DROP CONSTRAINT IF EXISTS ck_pipeline_runs_status")
    op.create_check_constraint(
        "ck_pipeline_runs_status",
        "pipeline_runs",
        f"status IN ({_NEW_PIPELINE_STATUSES})",
    )
    op.add_column("pipeline_runs", sa.Column("account_id", sa.String(), nullable=True))
    op.add_column(
        "pipeline_runs",
        sa.Column("kind", sa.String(32), nullable=False, server_default="pipeline"),
    )
    op.add_column("pipeline_runs", sa.Column("idempotency_key", sa.String(128), nullable=True))
    op.add_column("pipeline_runs", sa.Column("error", sa.Text(), nullable=True))
    op.add_column("pipeline_runs", sa.Column("latest_approval_id", sa.String(), nullable=True))
    op.create_index(op.f("ix_pipeline_runs_account_id"), "pipeline_runs", ["account_id"])
    op.create_index(
        op.f("ix_pipeline_runs_latest_approval_id"), "pipeline_runs", ["latest_approval_id"]
    )
    op.create_index(
        "ix_pipeline_runs_account_kind_created",
        "pipeline_runs",
        ["account_id", "kind", "created_at"],
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_pipeline_runs_account_idempotency "
        "ON pipeline_runs (COALESCE(account_id, ''), idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )

    # Backfill pipeline_runs.account_id from parent cases.
    op.execute(
        "UPDATE pipeline_runs pr SET account_id = c.account_id "
        "FROM cases c WHERE pr.case_id = c.id AND pr.account_id IS NULL"
    )

    # 3. Indexed stage results table (ADR 014).
    op.create_table(
        "pipeline_stage_results",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("pipeline_run_id", sa.String(), nullable=False),
        sa.Column("case_id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=True),
        sa.Column("stage_index", sa.Integer(), nullable=False),
        sa.Column("stage_kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="completed"),
        sa.Column("analysis_id", sa.String(), nullable=True),
        sa.Column("risk_score", sa.Integer(), nullable=True),
        sa.Column("severity", sa.String(16), nullable=True),
        sa.Column(
            "requires_four_eyes",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "short_circuit_recommended",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "output",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_pipeline_stage_results_pipeline_run_id_pipeline_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_pipeline_stage_results_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_stage_results")),
        sa.UniqueConstraint(
            "pipeline_run_id",
            "stage_index",
            name="uq_pipeline_stage_results_pipeline_run_id",
        ),
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_pipeline_run_id"),
        "pipeline_stage_results",
        ["pipeline_run_id"],
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_case_id"), "pipeline_stage_results", ["case_id"]
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_account_id"), "pipeline_stage_results", ["account_id"]
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_stage_kind"), "pipeline_stage_results", ["stage_kind"]
    )
    op.create_index(
        op.f("ix_pipeline_stage_results_analysis_id"), "pipeline_stage_results", ["analysis_id"]
    )
    op.create_index(
        "ix_stage_results_account_kind_created",
        "pipeline_stage_results",
        ["account_id", "stage_kind", "created_at"],
    )
    op.create_index(
        "ix_stage_results_account_severity",
        "pipeline_stage_results",
        ["account_id", "severity"],
    )


def downgrade() -> None:
    op.drop_table("pipeline_stage_results")
    op.execute("DROP INDEX IF EXISTS uq_pipeline_runs_account_idempotency")
    op.drop_index("ix_pipeline_runs_account_kind_created", table_name="pipeline_runs")
    op.drop_index(op.f("ix_pipeline_runs_latest_approval_id"), table_name="pipeline_runs")
    op.drop_index(op.f("ix_pipeline_runs_account_id"), table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "latest_approval_id")
    op.drop_column("pipeline_runs", "error")
    op.drop_column("pipeline_runs", "idempotency_key")
    op.drop_column("pipeline_runs", "kind")
    op.drop_column("pipeline_runs", "account_id")
    op.execute("ALTER TABLE pipeline_runs DROP CONSTRAINT IF EXISTS ck_pipeline_runs_status")
    op.create_check_constraint(
        "pipelinestatus",
        "pipeline_runs",
        f"status IN ({_OLD_PIPELINE_STATUSES})",
    )
    op.drop_column("artifacts", "page")
    op.drop_column("artifacts", "source_artifact_id")
    op.drop_column("artifacts", "position")
    op.execute("ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS ck_artifacts_kind")
    op.create_check_constraint(
        "artifactkind",
        "artifacts",
        f"kind IN ({_OLD_ARTIFACT_KINDS})",
    )
