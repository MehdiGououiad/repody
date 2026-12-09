"""Drop the artifacts SHA-256 index: the file-reuse finding it served was removed."""

from alembic import op

revision = "0018_drop_artifacts_sha256_index"
down_revision = "0017_artifacts_sha256_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index(op.f("ix_artifacts_sha256"), table_name="artifacts")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_index(op.f("ix_artifacts_sha256"), "artifacts", ["sha256"], unique=False)
