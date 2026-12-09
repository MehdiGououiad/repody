"""Index artifacts by SHA-256, to find the same file submitted in another case."""

from alembic import op

revision = "0017_artifacts_sha256_index"
down_revision = "0016_x100_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_index(op.f("ix_artifacts_sha256"), "artifacts", ["sha256"], unique=False)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index(op.f("ix_artifacts_sha256"), table_name="artifacts")
