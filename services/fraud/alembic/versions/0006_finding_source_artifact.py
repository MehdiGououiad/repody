"""Add finding source_artifact_id and HNSW Hamming index on document_fingerprints."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fraud_findings", sa.Column("source_artifact_id", sa.String(), nullable=True))
    op.create_index(
        "ix_document_fingerprints_phash_hnsw",
        "document_fingerprints",
        ["phash_bits"],
        postgresql_using="hnsw",
        postgresql_ops={"phash_bits": "bit_hamming_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_document_fingerprints_phash_hnsw", table_name="document_fingerprints")
    op.drop_column("fraud_findings", "source_artifact_id")
