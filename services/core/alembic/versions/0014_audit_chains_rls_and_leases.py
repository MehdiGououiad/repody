"""Per-account audit chains, append-only trigger, tenant RLS policies, and HTTP leases."""

import sqlalchemy as sa
from alembic import op

revision = "0014_audit_chains_rls_leases"
down_revision = "0013_access_requests"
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


def upgrade() -> None:
    # 1. Access request provisioning lease (no DB lock across Keycloak HTTP)
    op.drop_index("ix_access_requests_pending_email", table_name="access_requests")
    op.drop_constraint("ck_access_requests_valid_status", "access_requests", type_="check")
    op.alter_column(
        "access_requests",
        "status",
        existing_type=sa.String(10),
        type_=sa.String(16),
        existing_nullable=False,
    )
    op.add_column(
        "access_requests",
        sa.Column("provisioning_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_access_requests_valid_status",
        "access_requests",
        "status IN ('new', 'provisioning', 'approved', 'declined')",
    )
    op.create_index(
        "ix_access_requests_pending_email",
        "access_requests",
        ["email"],
        unique=True,
        postgresql_where=sa.text("status IN ('new', 'provisioning')"),
    )

    # 2. Tenant member operation lease table (replaces advisory lock across Keycloak HTTP)
    op.create_table(
        "tenant_member_ops",
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_tenant_member_ops")),
    )

    # 3. Per-account audit chains + checkpoints + append-only trigger
    op.add_column("audit_events", sa.Column("chain_key", sa.String(128), nullable=True))
    op.add_column("audit_events", sa.Column("chain_seq", sa.BigInteger(), nullable=True))
    op.execute(
        """
        WITH numbered AS (
            SELECT
                id,
                COALESCE(account_id, '__platform__') AS ck,
                ROW_NUMBER() OVER (
                    PARTITION BY COALESCE(account_id, '__platform__')
                    ORDER BY seq
                ) AS cs
            FROM audit_events
        )
        UPDATE audit_events AS ae
        SET chain_key = numbered.ck, chain_seq = numbered.cs
        FROM numbered
        WHERE ae.id = numbered.id
        """
    )
    op.alter_column("audit_events", "chain_key", nullable=False)
    op.alter_column("audit_events", "chain_seq", nullable=False)
    op.create_unique_constraint(
        "uq_audit_events_chain_key_chain_seq",
        "audit_events",
        ["chain_key", "chain_seq"],
    )

    op.create_table(
        "audit_checkpoints",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("chain_key", sa.String(128), nullable=False),
        sa.Column("up_to_seq", sa.BigInteger(), nullable=False),
        sa.Column("tip_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_checkpoints")),
        sa.UniqueConstraint(
            "chain_key", "up_to_seq", name="uq_audit_checkpoints_chain_key_up_to_seq"
        ),
    )
    op.create_index(
        op.f("ix_audit_checkpoints_chain_key"), "audit_checkpoints", ["chain_key"], unique=False
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION repody_forbid_audit_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only' USING ERRCODE = '42501';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_append_only
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW
        EXECUTE FUNCTION repody_forbid_audit_mutation();
        """
    )

    # 4. Row-Level Security (RLS) defense-in-depth on all tenant-scoped tables
    for table in _DIRECT_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {table}
            USING (
                current_setting('app.is_platform_admin', true) = 'true'
                OR (
                    NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                    AND account_id = current_setting('app.tenant_id', true)
                )
            )
            WITH CHECK (
                current_setting('app.is_platform_admin', true) = 'true'
                OR (
                    NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                    AND account_id = current_setting('app.tenant_id', true)
                )
            )
            """
        )

    for table in _CASE_CHILD_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {table}
            USING (
                current_setting('app.is_platform_admin', true) = 'true'
                OR EXISTS (
                    SELECT 1 FROM cases c
                    WHERE c.id = {table}.case_id
                      AND NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                      AND c.account_id = current_setting('app.tenant_id', true)
                )
            )
            WITH CHECK (
                current_setting('app.is_platform_admin', true) = 'true'
                OR EXISTS (
                    SELECT 1 FROM cases c
                    WHERE c.id = {table}.case_id
                      AND NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                      AND c.account_id = current_setting('app.tenant_id', true)
                )
            )
            """
        )

    op.execute("ALTER TABLE workflow_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY workflow_versions_tenant_isolation ON workflow_versions
        USING (
            current_setting('app.is_platform_admin', true) = 'true'
            OR EXISTS (
                SELECT 1 FROM workflows w
                WHERE w.id = workflow_versions.workflow_id
                  AND NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                  AND w.account_id = current_setting('app.tenant_id', true)
            )
        )
        WITH CHECK (
            current_setting('app.is_platform_admin', true) = 'true'
            OR EXISTS (
                SELECT 1 FROM workflows w
                WHERE w.id = workflow_versions.workflow_id
                  AND NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                  AND w.account_id = current_setting('app.tenant_id', true)
            )
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS workflow_versions_tenant_isolation ON workflow_versions")
    op.execute("ALTER TABLE workflow_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions DISABLE ROW LEVEL SECURITY")

    for table in _CASE_CHILD_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    for table in _DIRECT_TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS repody_forbid_audit_mutation()")
    op.drop_index(op.f("ix_audit_checkpoints_chain_key"), table_name="audit_checkpoints")
    op.drop_table("audit_checkpoints")
    op.drop_constraint("uq_audit_events_chain_key_chain_seq", "audit_events", type_="unique")
    op.drop_column("audit_events", "chain_seq")
    op.drop_column("audit_events", "chain_key")

    op.drop_table("tenant_member_ops")

    op.drop_index("ix_access_requests_pending_email", table_name="access_requests")
    op.drop_constraint("ck_access_requests_valid_status", "access_requests", type_="check")
    op.drop_column("access_requests", "provisioning_started_at")
    op.alter_column(
        "access_requests",
        "status",
        existing_type=sa.String(16),
        type_=sa.String(10),
        existing_nullable=False,
    )
    op.create_check_constraint(
        "ck_access_requests_valid_status",
        "access_requests",
        "status IN ('new', 'approved', 'declined')",
    )
    op.create_index(
        "ix_access_requests_pending_email",
        "access_requests",
        ["email"],
        unique=True,
        postgresql_where=sa.text("status = 'new'"),
    )
