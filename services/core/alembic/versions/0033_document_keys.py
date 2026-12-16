"""Find the other cases that hold the same document."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0033_document_keys"
down_revision = "0032_replaced_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "cases",
        sa.Column(
            "document_keys", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False
        ),
    )
    op.create_index("ix_cases_document_keys", "cases", ["document_keys"], postgresql_using="gin")
    op.create_index("ix_artifacts_sha256", "artifacts", ["sha256"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_artifacts_sha256", table_name="artifacts")
    op.drop_index("ix_cases_document_keys", table_name="cases")
    op.drop_column("cases", "document_keys")
