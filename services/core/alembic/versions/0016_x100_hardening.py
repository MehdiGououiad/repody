"""Lease tokens, InitPlan-cached RLS policies, audit_checkpoints RLS, and index hygiene."""

import sqlalchemy as sa
from alembic import op

revision = "0016_x100_hardening"
down_revision = "0015_performance_indexes"
branch_labels = None
depends_on = None

_DIRECT_TENANT_TABLES = (
    "cases",
    "pipeline_runs",
    "pipeline_stage_results",
    "workflows",
    "credit_entries",
    "credit_reservations",
    "audit_events",
)
_CASE_CHILD_TABLES = ("artifacts", "approval_tasks", "field_overrides")


def _replace_direct_policy(table: str, *, initplan: bool) -> None:
    is_admin = (
        "(SELECT current_setting('app.is_platform_admin', true)) = 'true'"
        if initplan
        else "current_setting('app.is_platform_admin', true) = 'true'"
    )
    tenant = (
        "(SELECT current_setting('app.tenant_id', true))"
        if initplan
        else "current_setting('app.tenant_id', true)"
    )
    op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.execute(
        f"""
        CREATE POLICY {table}_tenant_isolation ON {table}
        USING (
            {is_admin}
            OR (
                NULLIF({tenant}, '') IS NOT NULL
                AND account_id = {tenant}
            )
        )
        WITH CHECK (
            {is_admin}
            OR (
                NULLIF({tenant}, '') IS NOT NULL
                AND account_id = {tenant}
            )
        )
        """
    )


def _replace_case_child_policy(table: str, *, initplan: bool) -> None:
    is_admin = (
        "(SELECT current_setting('app.is_platform_admin', true)) = 'true'"
        if initplan
        else "current_setting('app.is_platform_admin', true) = 'true'"
    )
    tenant = (
        "(SELECT current_setting('app.tenant_id', true))"
        if initplan
        else "current_setting('app.tenant_id', true)"
    )
    op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.execute(
        f"""
        CREATE POLICY {table}_tenant_isolation ON {table}
        USING (
            {is_admin}
            OR EXISTS (
                SELECT 1 FROM cases c
                WHERE c.id = {table}.case_id
                  AND NULLIF({tenant}, '') IS NOT NULL
                  AND c.account_id = {tenant}
            )
        )
        WITH CHECK (
            {is_admin}
            OR EXISTS (
                SELECT 1 FROM cases c
                WHERE c.id = {table}.case_id
                  AND NULLIF({tenant}, '') IS NOT NULL
                  AND c.account_id = {tenant}
            )
        )
        """
    )


def _replace_workflow_versions_policy(*, initplan: bool) -> None:
    is_admin = (
        "(SELECT current_setting('app.is_platform_admin', true)) = 'true'"
        if initplan
        else "current_setting('app.is_platform_admin', true) = 'true'"
    )
    tenant = (
        "(SELECT current_setting('app.tenant_id', true))"
        if initplan
        else "current_setting('app.tenant_id', true)"
    )
    op.execute("DROP POLICY IF EXISTS workflow_versions_tenant_isolation ON workflow_versions")
    op.execute(
        f"""
        CREATE POLICY workflow_versions_tenant_isolation ON workflow_versions
        USING (
            {is_admin}
            OR EXISTS (
                SELECT 1 FROM workflows w
                WHERE w.id = workflow_versions.workflow_id
                  AND NULLIF({tenant}, '') IS NOT NULL
                  AND w.account_id = {tenant}
            )
        )
        WITH CHECK (
            {is_admin}
            OR EXISTS (
                SELECT 1 FROM workflows w
                WHERE w.id = workflow_versions.workflow_id
                  AND NULLIF({tenant}, '') IS NOT NULL
                  AND w.account_id = {tenant}
            )
        )
        """
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")

    # 1. Lease ownership tokens prevent expired holders from releasing a newer holder's lease.
    op.add_column("access_requests", sa.Column("lease_token", sa.String(64), nullable=True))
    op.add_column("tenant_member_ops", sa.Column("lease_token", sa.String(64), nullable=True))

    # 2. Wrap current_setting() in scalar subqueries so Postgres evaluates them once per query
    #    as an InitPlan instead of per-row, and protect audit_checkpoints with FORCE RLS.
    for table in _DIRECT_TENANT_TABLES:
        _replace_direct_policy(table, initplan=True)
    for table in _CASE_CHILD_TABLES:
        _replace_case_child_policy(table, initplan=True)
    _replace_workflow_versions_policy(initplan=True)

    op.execute("ALTER TABLE audit_checkpoints ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_checkpoints FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY audit_checkpoints_tenant_isolation ON audit_checkpoints
        USING (
            (SELECT current_setting('app.is_platform_admin', true)) = 'true'
            OR (
                NULLIF((SELECT current_setting('app.tenant_id', true)), '') IS NOT NULL
                AND chain_key = (SELECT current_setting('app.tenant_id', true))
            )
        )
        WITH CHECK (
            (SELECT current_setting('app.is_platform_admin', true)) = 'true'
            OR (
                NULLIF((SELECT current_setting('app.tenant_id', true)), '') IS NOT NULL
                AND chain_key = (SELECT current_setting('app.tenant_id', true))
            )
        )
        """
    )

    # 3. Add missing partial/composite indexes for case audit filtering, admin audit list,
    #    and Four-Eyes approval queue listing.
    op.create_index(
        "ix_audit_events_detail_case_id",
        "audit_events",
        [sa.text("(detail ->> 'case_id')")],
        unique=False,
        postgresql_where=sa.text("detail ? 'case_id'"),
    )
    op.create_index(
        "ix_audit_events_admin_seq",
        "audit_events",
        ["seq"],
        unique=False,
        postgresql_where=sa.text(
            "action LIKE 'tenant.%' OR action LIKE 'access.%' OR action = 'credits.granted'"
        ),
    )
    op.create_index(
        "ix_approval_tasks_status_created_id",
        "approval_tasks",
        ["status", "created_at", "id"],
        unique=False,
    )

    # 4. Drop unused / superseded single-column indexes.
    op.drop_index(op.f("ix_audit_events_account_id"), table_name="audit_events")
    op.drop_index("ix_audit_events_created", table_name="audit_events")
    op.drop_index(op.f("ix_pipeline_runs_latest_approval_id"), table_name="pipeline_runs")
    op.drop_index(op.f("ix_field_overrides_case_id"), table_name="field_overrides")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")

    op.create_index(
        op.f("ix_field_overrides_case_id"), "field_overrides", ["case_id"], unique=False
    )
    op.create_index(
        op.f("ix_pipeline_runs_latest_approval_id"),
        "pipeline_runs",
        ["latest_approval_id"],
        unique=False,
    )
    op.create_index("ix_audit_events_created", "audit_events", ["created_at"], unique=False)
    op.create_index(op.f("ix_audit_events_account_id"), "audit_events", ["account_id"], unique=False)

    op.drop_index("ix_approval_tasks_status_created_id", table_name="approval_tasks")
    op.drop_index("ix_audit_events_admin_seq", table_name="audit_events")
    op.drop_index("ix_audit_events_detail_case_id", table_name="audit_events")

    op.execute("DROP POLICY IF EXISTS audit_checkpoints_tenant_isolation ON audit_checkpoints")
    op.execute("ALTER TABLE audit_checkpoints NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_checkpoints DISABLE ROW LEVEL SECURITY")

    _replace_workflow_versions_policy(initplan=False)
    for table in _CASE_CHILD_TABLES:
        _replace_case_child_policy(table, initplan=False)
    for table in _DIRECT_TENANT_TABLES:
        _replace_direct_policy(table, initplan=False)

    op.drop_column("tenant_member_ops", "lease_token")
    op.drop_column("access_requests", "lease_token")
