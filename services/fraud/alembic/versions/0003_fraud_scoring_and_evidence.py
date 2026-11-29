"""Add fraud scoring breakdown, structured finding evidence, PDQ/graph fingerprints, and policies."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "fraud_analyses",
        sa.Column(
            "document_type",
            sa.String(length=32),
            server_default="generic",
            nullable=False,
        ),
    )
    op.add_column(
        "fraud_analyses",
        sa.Column("policy_version", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "fraud_analyses",
        sa.Column("decision_band", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "fraud_analyses",
        sa.Column("score_breakdown", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.add_column(
        "fraud_findings",
        sa.Column(
            "signal_class",
            sa.String(length=24),
            server_default="corroborating",
            nullable=False,
        ),
    )
    op.add_column(
        "fraud_findings",
        sa.Column(
            "signal_family",
            sa.String(length=64),
            server_default="general",
            nullable=False,
        ),
    )
    op.add_column(
        "fraud_findings",
        sa.Column(
            "confidence",
            sa.Float(),
            server_default=sa.text("0.8"),
            nullable=False,
        ),
    )
    op.add_column(
        "fraud_findings",
        sa.Column("field_path", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "fraud_findings",
        sa.Column("evidence_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.add_column(
        "document_fingerprints",
        sa.Column("pdq_bits", sa.String(length=256), nullable=True),
    )
    op.add_column(
        "document_fingerprints",
        sa.Column("object_graph_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_fingerprints_account_graph",
        "document_fingerprints",
        ["account_id", "object_graph_hash"],
    )

    op.create_table(
        "fraud_policies",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(length=128), nullable=True),
        sa.Column("document_type", sa.String(length=32), nullable=False),
        sa.Column(
            "config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_fraud_policies"),
    )
    op.create_index("ix_fraud_policies_account_id", "fraud_policies", ["account_id"])
    op.create_index("ix_fraud_policies_document_type", "fraud_policies", ["document_type"])
    op.create_index(
        "ix_fraud_policies_account_doctype",
        "fraud_policies",
        ["account_id", "document_type"],
    )


def downgrade() -> None:
    op.drop_index("ix_fraud_policies_account_doctype", table_name="fraud_policies")
    op.drop_index("ix_fraud_policies_document_type", table_name="fraud_policies")
    op.drop_index("ix_fraud_policies_account_id", table_name="fraud_policies")
    op.drop_table("fraud_policies")

    op.drop_index("ix_fingerprints_account_graph", table_name="document_fingerprints")
    op.drop_column("document_fingerprints", "object_graph_hash")
    op.drop_column("document_fingerprints", "pdq_bits")

    op.drop_column("fraud_findings", "evidence_data")
    op.drop_column("fraud_findings", "field_path")
    op.drop_column("fraud_findings", "confidence")
    op.drop_column("fraud_findings", "signal_family")
    op.drop_column("fraud_findings", "signal_class")

    op.drop_column("fraud_analyses", "score_breakdown")
    op.drop_column("fraud_analyses", "decision_band")
    op.drop_column("fraud_analyses", "policy_version")
    op.drop_column("fraud_analyses", "document_type")
