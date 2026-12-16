"""Database tables for ``repody_core`` (domain-agnostic cases, pipelines, approvals, audit log)."""

from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from repody_common.contracts import ArtifactKind, FraudSeverity, ModuleSource
from repody_core.infra.db import Base, CreatedAt, UpdatedAt, UtcDateTime
from repody_core.schemas.access import AccessStatus
from repody_core.schemas.approvals import ApprovalStatus
from repody_core.schemas.cases import CaseStatus, PipelineStatus, RunErrorCode
from repody_core.schemas.pipelines import PipelineKind


class AccessRequest(Base):
    __tablename__ = "access_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('new', 'provisioning', 'approved', 'declined')",
            name="ck_access_requests_valid_status",
        ),
        Index(
            "ix_access_requests_pending_email",
            "email",
            unique=True,
            postgresql_where=text("status IN ('new', 'provisioning')"),
        ),
        Index("ix_access_requests_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    company: Mapped[str] = mapped_column(String(200))
    sector: Mapped[str] = mapped_column(String(100))
    message: Mapped[str] = mapped_column(Text)
    locale: Mapped[str] = mapped_column(String(2))
    status: Mapped[AccessStatus] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    account_id: Mapped[str | None]
    decided_by: Mapped[str | None]
    provisioning_started_at: Mapped[UtcDateTime | None] = mapped_column(nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[CreatedAt]
    decided_at: Mapped[UtcDateTime | None]


class TenantMemberOp(Base):
    """Short lease preventing concurrent Keycloak mutations on one user without holding DB locks."""

    __tablename__ = "tenant_member_ops"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    expires_at: Mapped[UtcDateTime]
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AccessRequestWindow(Base):
    __tablename__ = "access_request_windows"
    __table_args__ = (Index("ix_access_request_windows_started", "started_at"),)

    network_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    started_at: Mapped[UtcDateTime] = mapped_column(primary_key=True)
    accepted: Mapped[int]


class Workflow(Base):
    __tablename__ = "workflows"
    __table_args__ = (Index("ix_workflows_account_updated", "account_id", "updated_at"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None]
    name: Mapped[str] = mapped_column(String(200))
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer)
    published_version: Mapped[int | None]
    archived_at: Mapped[UtcDateTime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class WorkflowVersion(Base):
    __tablename__ = "workflow_versions"

    workflow_id: Mapped[str] = mapped_column(
        ForeignKey("workflows.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    source_revision: Mapped[int]
    name: Mapped[str] = mapped_column(String(200))
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published_at: Mapped[UtcDateTime]


class Case(Base):
    """Domain-agnostic unit of work (documents, pure JSON payloads, or external refs)."""

    __tablename__ = "cases"
    __table_args__ = (
        Index("ix_cases_account_status", "account_id", "status"),
        Index("ix_cases_account_created_id", "account_id", "created_at", "id"),
        Index(
            "uq_cases_submission_key",
            "submission_key",
            unique=True,
            postgresql_where=text("submission_key IS NOT NULL"),
        ),
        Index("ix_cases_document_keys", "document_keys", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None]
    external_ref: Mapped[str | None] = mapped_column(index=True)
    submission_key: Mapped[str | None] = mapped_column(String(64))
    request_sha256: Mapped[str | None] = mapped_column(String(64))
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[CaseStatus] = mapped_column(default="open")
    # What its documents say (domain/case_contents.py), kept for the list and its search.
    # JSON, not JSONB: it keeps the order of the fields.
    extracted: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), deferred=True)
    headline: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    search_text: Mapped[str] = mapped_column(Text, default="", server_default="", deferred=True)
    document_keys: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}", deferred=True
    )
    created_by: Mapped[str] = mapped_column(default="")
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]

    artifacts: Mapped[list["Artifact"]] = relationship(
        back_populates="case",
        cascade="all, delete-orphan",
        order_by="Artifact.position",
    )


class DeletedCase(Base):
    """A case whose rows are gone and whose runs and files still have to go. Core's worker does that
    and then removes this row."""

    __tablename__ = "deleted_cases"

    case_id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None]
    file_prefixes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # Recorded files stored outside those prefixes: ``{"bucket": …, "key": …}``.
    other_files: Mapped[list[dict[str, str | None]]] = mapped_column(JSONB)
    hatchet_run_ids: Mapped[list[str]] = mapped_column(ARRAY(Text))
    deleted_at: Mapped[UtcDateTime]
    runs_stopped_at: Mapped[UtcDateTime | None]
    last_attempt_at: Mapped[UtcDateTime | None]


class Artifact(Base):
    """S3-backed immutable artifact attached to a case by any module."""

    __tablename__ = "artifacts"
    __table_args__ = (Index("ix_artifacts_sha256", "sha256"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True)
    module: Mapped[ModuleSource] = mapped_column(default="core")
    kind: Mapped[ArtifactKind] = mapped_column(default="source_document")
    storage_key: Mapped[str]
    bucket: Mapped[str | None]
    sha256: Mapped[str]
    mime_type: Mapped[str]
    byte_size: Mapped[int] = mapped_column(BigInteger, default=0)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_artifact_id: Mapped[str | None] = mapped_column(String(), nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    superseded_by: Mapped[str | None]
    created_at: Mapped[CreatedAt]

    case: Mapped[Case] = relationship(back_populates="artifacts")


class PipelineRun(Base):
    """Multi-module durable pipeline execution tracked by Hatchet."""

    __tablename__ = "pipeline_runs"
    __table_args__ = (
        Index(
            "uq_pipeline_runs_account_kind_idempotency",
            text("COALESCE(account_id, '')"),
            "kind",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_pipeline_runs_account_kind_created", "account_id", "kind", "created_at"),
        Index(
            "ix_pipeline_runs_hatchet_check",
            "hatchet_check_at",
            postgresql_where=text(
                "pending_cancellations IS NOT NULL OR (hatchet_run_id IS NOT NULL AND finished_at IS NULL)"
            ),
        ),
        Index(
            "ix_pipeline_runs_pending_dispatch",
            "dispatch_attempts",
            "created_at",
            postgresql_where=text(
                "hatchet_run_id IS NULL AND dispatch_input IS NOT NULL AND status = 'queued'"
            ),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[str | None]
    kind: Mapped[PipelineKind] = mapped_column(
        String(32), default="pipeline", server_default="pipeline"
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    status: Mapped[PipelineStatus] = mapped_column(default="queued")
    current_stage_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_stage_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stage_started_at: Mapped[UtcDateTime | None]
    hatchet_run_id: Mapped[str | None]
    pending_cancellations: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    hatchet_check_at: Mapped[UtcDateTime | None]
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[RunErrorCode | None] = mapped_column(String(32), nullable=True)
    latest_approval_id: Mapped[str | None] = mapped_column(nullable=True)
    dispatch_input: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    dispatch_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[CreatedAt]
    finished_at: Mapped[UtcDateTime | None]

    stage_results: Mapped[list["PipelineStageResult"]] = relationship(
        back_populates="pipeline_run",
        cascade="all, delete-orphan",
        order_by="PipelineStageResult.stage_index",
    )


class PipelineStageResult(Base):
    """Indexed, durable output of each completed stage in a ``PipelineRun``."""

    __tablename__ = "pipeline_stage_results"
    __table_args__ = (
        UniqueConstraint("pipeline_run_id", "stage_index"),
        Index(
            "ix_stage_results_account_kind_created",
            "account_id",
            "stage_kind",
            "created_at",
        ),
        Index("ix_stage_results_account_severity", "account_id", "severity"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    pipeline_run_id: Mapped[str] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="CASCADE"))
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[str | None]
    stage_index: Mapped[int] = mapped_column(Integer)
    stage_kind: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32), default="completed")
    analysis_id: Mapped[str | None] = mapped_column(index=True, nullable=True)
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    severity: Mapped[FraudSeverity | None] = mapped_column(String(16), nullable=True)
    requires_four_eyes: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    output: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Only the finalization child needs the extracted fields on redelivery.
    idp_handoff: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True, deferred_raiseload=True
    )
    created_at: Mapped[CreatedAt]

    pipeline_run: Mapped[PipelineRun] = relationship(back_populates="stage_results")


class CreditEntry(Base):
    """Append-only Core credit ledger. Stage IDs outlive retention of pipeline records."""

    __tablename__ = "credit_entries"
    __table_args__ = (
        CheckConstraint(
            "kind = 'grant' AND amount > 0 AND account_id IS NOT NULL"
            " AND request_key IS NOT NULL AND pipeline_id IS NULL AND stage_index IS NULL"
            " OR kind = 'extraction' AND amount < 0 AND request_key IS NULL"
            " AND pipeline_id IS NOT NULL AND stage_index IS NOT NULL AND stage_index >= 0",
            name="ck_credit_entries_source",
        ),
        UniqueConstraint(
            "account_id", "request_key", name="uq_credit_entries_account_id_request_key"
        ),
        UniqueConstraint(
            "pipeline_id", "stage_index", name="uq_credit_entries_pipeline_id_stage_index"
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str | None] = mapped_column(String(128), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[int] = mapped_column(BigInteger)
    pipeline_id: Mapped[str | None]
    stage_index: Mapped[int | None]
    request_key: Mapped[str | None] = mapped_column(String(128))
    note: Mapped[str] = mapped_column(Text, default="")
    actor_sub: Mapped[str]
    created_at: Mapped[CreatedAt]


class CreditReservation(Base):
    """An active per-stage hold. It is removed when the stage or pipeline settles."""

    __tablename__ = "credit_reservations"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_credit_reservations_amount_positive"),)

    pipeline_id: Mapped[str] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), primary_key=True
    )
    stage_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    started: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class ApprovalTask(Base):
    """Four-Eyes (Maker-Checker) approval checkpoint with DB-level actor separation."""

    __tablename__ = "approval_tasks"
    __table_args__ = (
        CheckConstraint(
            "checker_sub IS NULL OR maker_sub IS NULL OR checker_sub <> maker_sub",
            name="ck_approval_tasks_four_eyes_distinct_actors",
        ),
        Index("ix_approval_tasks_case_status", "case_id", "status"),
        Index("ix_approval_tasks_case_created_id", "case_id", "created_at", "id"),
        Index("ix_approval_tasks_status_created_id", "status", "created_at", "id"),
        Index(
            "ix_approval_tasks_decision_event_pending",
            "checker_decided_at",
            postgresql_where=text(
                "checker_decided_at IS NOT NULL AND decision_event_pushed_at IS NULL"
            ),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"))
    stage_name: Mapped[str]
    status: Mapped[ApprovalStatus] = mapped_column(default="waiting_maker")
    payload_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    payload_sha256: Mapped[str]
    maker_sub: Mapped[str | None]
    maker_note: Mapped[str] = mapped_column(Text, default="")
    maker_decided_at: Mapped[UtcDateTime | None]
    # The workflow's rules on the values the Maker submitted.
    rule_results: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    checker_sub: Mapped[str | None]
    checker_note: Mapped[str] = mapped_column(Text, default="")
    checker_decided_at: Mapped[UtcDateTime | None]
    # NULL from a Checker decision until its Hatchet event is pushed (the upkeep cron retries).
    decision_event_pushed_at: Mapped[UtcDateTime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]

    overrides: Mapped[list["FieldOverride"]] = relationship(
        order_by=lambda: (FieldOverride.created_at, FieldOverride.id)
    )


class FieldOverride(Base):
    """Immutable per-field edit record written during Maker review."""

    __tablename__ = "field_overrides"

    id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"))
    approval_task_id: Mapped[str] = mapped_column(
        ForeignKey("approval_tasks.id", ondelete="CASCADE"), index=True
    )
    field_path: Mapped[str]
    before_value: Mapped[Any] = mapped_column(JSONB(none_as_null=True), nullable=True)
    after_value: Mapped[Any] = mapped_column(JSONB(none_as_null=True), nullable=True)
    actor_sub: Mapped[str]
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[CreatedAt]


class Person(Base):
    """The name of someone who signed in: the audit trail and the approvals keep only their id."""

    __tablename__ = "people"

    # '' for a person without a company: Repody's own.
    account_id: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))


class AuditEvent(Base):
    """Append-only per-account SHA-256 hash-chained regulatory audit ledger."""

    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("chain_key", "chain_seq", name="uq_audit_events_chain_key_chain_seq"),
        Index("ix_audit_events_account_seq", "account_id", "seq"),
        Index(
            "ix_audit_events_detail_case_id",
            text("(detail ->> 'case_id')"),
            postgresql_where=text("detail ? 'case_id'"),
        ),
        Index(
            "ix_audit_events_admin_seq",
            "seq",
            postgresql_where=text(
                "action LIKE 'tenant.%' OR action LIKE 'access.%' OR action = 'credits.granted'"
            ),
        ),
    )

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=False), unique=True)
    chain_key: Mapped[str] = mapped_column(String(128))
    chain_seq: Mapped[int] = mapped_column(BigInteger)
    id: Mapped[str] = mapped_column(primary_key=True)
    actor_sub: Mapped[str]
    account_id: Mapped[str | None]
    module: Mapped[str]
    action: Mapped[str]
    resource_id: Mapped[str] = mapped_column(index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    prev_hash: Mapped[str]
    event_hash: Mapped[str]
    created_at: Mapped[CreatedAt]


class AuditCheckpoint(Base):
    """Periodic cryptographic checkpoint for external anchoring of per-account audit chains."""

    __tablename__ = "audit_checkpoints"
    __table_args__ = (
        UniqueConstraint("chain_key", "up_to_seq", name="uq_audit_checkpoints_chain_key_up_to_seq"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    chain_key: Mapped[str] = mapped_column(String(128))
    up_to_seq: Mapped[int] = mapped_column(BigInteger)
    tip_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[CreatedAt]
