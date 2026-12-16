"""Keep a document that was sent by mistake, marked with the one that replaced it."""

import sqlalchemy as sa
from alembic import op

revision = "0032_replaced_documents"
down_revision = "0031_people"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("artifacts", sa.Column("superseded_by", sa.String(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("artifacts", "superseded_by")
