"""The names behind the ids of the audit trail and the approvals."""

import sqlalchemy as sa
from alembic import op

revision = "0031_people"
down_revision = "0030_case_values"
branch_labels = None
depends_on = None

_IS_ADMIN = "(SELECT current_setting('app.is_platform_admin', true)) = 'true'"
_TENANT = "(SELECT current_setting('app.tenant_id', true))"
_OWN = f"{_IS_ADMIN} OR (NULLIF({_TENANT}, '') IS NOT NULL AND account_id = {_TENANT})"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "people",
        sa.Column("account_id", sa.String(), primary_key=True),  # '' for Repody's own people
        sa.Column("subject", sa.String(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
    )
    op.execute("ALTER TABLE people ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE people FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY people_tenant_isolation ON people USING ({_OWN}) WITH CHECK ({_OWN})")


def downgrade() -> None:
    op.drop_table("people")
