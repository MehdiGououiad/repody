"""Database tables for ``repody_fraud`` (analyses, findings, policies, and perceptual fingerprints)."""

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import BIT
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from repody_common.contracts import FraudSeverity
from repody_fraud.infra.db import Base, CreatedAt, UtcDateTime
from repody_fraud.schemas.analyses import AnalysisMode
from repody_fraud.schemas.jobs import JobStatus

_ANALYSIS_FK = "fraud_analyses.id"


class FraudJob(Base):
    """Standalone scan request and its durable dispatch state."""

    __tablename__ = "fraud_jobs"
    __table_args__ = (
        UniqueConstraint("tenant_key", "idempotency_key"),
        Index("ix_fraud_jobs_status_created_at", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None]
    tenant_key: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    input_digest: Mapped[str] = mapped_column(String(64))
    input_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    upload_finished: Mapped[bool] = mapped_column(default=False)
    status: Mapped[JobStatus] = mapped_column(String(16))
    hatchet_run_id: Mapped[str | None]
    attempt_id: Mapped[str | None]
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey(_ANALYSIS_FK))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[CreatedAt]


class FraudScanAttempt(Base):
    """Evidence ownership for an attempt until it publishes or is swept."""

    __tablename__ = "fraud_scan_attempts"

    id: Mapped[str] = mapped_column(primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("fraud_jobs.id"), index=True)
    cleanup_after: Mapped[UtcDateTime] = mapped_column(index=True)


class FraudAnalysis(Base):
    """Forensic analysis summary row."""

    __tablename__ = "fraud_analyses"
    __table_args__ = (
        CheckConstraint("risk_score >= 0 AND risk_score <= 100", name="ck_fraud_risk_score_bounds"),
        Index("ix_fraud_analyses_account_case", "account_id", "case_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str | None] = mapped_column(index=True)
    account_id: Mapped[str | None] = mapped_column(index=True)
    mode: Mapped[AnalysisMode]
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    severity: Mapped[FraudSeverity] = mapped_column(default="clean")
    short_circuit_recommended: Mapped[bool] = mapped_column(default=False)
    requires_four_eyes: Mapped[bool] = mapped_column(default=False)
    explanation: Mapped[str | None] = mapped_column(Text)
    generated_artifacts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    source_filenames: Mapped[list[str]] = mapped_column(JSONB, default=list)
    document_type: Mapped[str] = mapped_column(
        String(32), default="generic", server_default="generic"
    )
    policy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_band: Mapped[str | None] = mapped_column(String(32), nullable=True)
    score_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[CreatedAt]

    findings: Mapped[list["FraudFindingRow"]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan"
    )


class FraudFindingRow(Base):
    """Explainable finding attached to a ``FraudAnalysis``."""

    __tablename__ = "fraud_findings"

    id: Mapped[str] = mapped_column(primary_key=True)
    analysis_id: Mapped[str] = mapped_column(
        ForeignKey(_ANALYSIS_FK, ondelete="CASCADE"), index=True
    )
    detector: Mapped[str]
    tier: Mapped[int] = mapped_column(Integer)
    code: Mapped[str]
    severity: Mapped[FraudSeverity]
    title: Mapped[str]
    detail: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[list[float] | None] = mapped_column(JSONB)
    source_artifact_id: Mapped[str | None]
    evidence_artifact_id: Mapped[str | None]
    signal_class: Mapped[str] = mapped_column(
        String(24), default="corroborating", server_default="corroborating"
    )
    signal_family: Mapped[str] = mapped_column(
        String(64), default="general", server_default="general"
    )
    confidence: Mapped[float] = mapped_column(Float, default=0.8, server_default="0.8")
    field_path: Mapped[str | None] = mapped_column(String(128), nullable=True)
    evidence_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    analysis: Mapped[FraudAnalysis] = relationship(back_populates="findings")


class DocumentFingerprint(Base):
    """Perceptual pHash / dHash / PDQ & PDF object-graph hash for template-reuse search."""

    __tablename__ = "document_fingerprints"
    __table_args__ = (
        Index("ix_fingerprints_account_sha", "account_id", "sha256"),
        Index("ix_fingerprints_account_graph", "account_id", "object_graph_hash"),
        Index(
            "ix_document_fingerprints_phash_hnsw",
            "phash_bits",
            postgresql_using="hnsw",
            postgresql_ops={"phash_bits": "bit_hamming_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    analysis_id: Mapped[str] = mapped_column(
        ForeignKey(_ANALYSIS_FK, ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str | None] = mapped_column(index=True)
    account_id: Mapped[str | None] = mapped_column(index=True)
    page: Mapped[int] = mapped_column(Integer, default=1)
    sha256: Mapped[str]
    phash_bits: Mapped[str] = mapped_column(BIT(64))
    dhash_bits: Mapped[str] = mapped_column(BIT(64))
    pdq_bits: Mapped[str | None] = mapped_column(String(256), nullable=True)
    object_graph_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[CreatedAt]


class FraudPolicyRow(Base):
    """Per-account, per-document-type calibrated fraud policy overrides."""

    __tablename__ = "fraud_policies"
    __table_args__ = (Index("ix_fraud_policies_account_doctype", "account_id", "document_type"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    document_type: Mapped[str] = mapped_column(String(32), index=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
