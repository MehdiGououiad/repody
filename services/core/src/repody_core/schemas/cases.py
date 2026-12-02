"""Case and pipeline schemas (domain-agnostic: supports zero-document jobs)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from repody_common.contracts import ArtifactKind, ModuleSource
from repody_core.schemas.approvals import ApprovalStatus

CaseStatus = Literal[
    "open",
    "in_progress",
    "waiting_maker",
    "waiting_checker",
    "approved",
    "rejected",
    "failed",
]

CaseStatusFilter = CaseStatus | Literal["pending_maker"]

PipelineStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "done",
    "rejected",
    "failed",
    "cancelled",
]


class ArtifactCreate(BaseModel):
    """Metadata for attaching an artifact reference to a case."""

    module: ModuleSource = "core"
    kind: ArtifactKind = "source_document"
    storage_key: str = Field(min_length=1)
    bucket: str | None = Field(default=None, min_length=1)
    sha256: str = Field(min_length=64, max_length=64)
    mime_type: str = Field(min_length=1)
    byte_size: int = Field(ge=0)
    source_artifact_id: str | None = None
    page: int | None = Field(default=None, ge=1)


class ArtifactResponse(ArtifactCreate):
    """Persisted artifact metadata."""

    id: str
    case_id: str
    position: int = 0
    created_at: datetime


class CreateCaseRequest(BaseModel):
    """Create a domain-agnostic case (artifacts, JSON input_payload, or both)."""

    account_id: str | None = None
    external_ref: str | None = None
    input_payload: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ArtifactCreate] = Field(default_factory=list)


class CaseResponse(BaseModel):
    """Case summary and current lifecycle state."""

    id: str
    account_id: str | None
    external_ref: str | None
    input_payload: dict[str, Any]
    status: CaseStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    artifacts: list[ArtifactResponse] = Field(default_factory=list)


class CaseSummaryOut(BaseModel):
    """Lightweight case list row including latest Four-Eyes approval state."""

    id: str
    account_id: str | None
    external_ref: str | None
    status: CaseStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    artifact_count: int = 0
    approval_id: str | None = None
    approval_status: ApprovalStatus | None = None


class CaseListResponse(BaseModel):
    """Paginated list of cases ordered newest first."""

    items: list[CaseSummaryOut]
    total: int
