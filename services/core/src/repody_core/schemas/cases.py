"""Case and pipeline schemas (domain-agnostic: supports zero-document jobs)."""

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from repody_common.contracts import ArtifactKind, ModuleSource
from repody_core.schemas.approvals import ApprovalStatus

# A case payload is copied into each agent task; Hatchet messages stop at 4 MB.
MAX_INPUT_PAYLOAD_BYTES = 256 * 1024

CaseStatus = Literal[
    "open",
    "in_progress",
    "waiting_maker",
    "waiting_checker",
    "approved",
    "rejected",
    "failed",
]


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

    model_config = ConfigDict(from_attributes=True)

    id: str
    case_id: str
    position: int = 0
    created_at: datetime


class CreateCaseRequest(BaseModel):
    """Create a domain-agnostic case (artifacts, JSON input_payload, or both)."""

    account_id: str | None = Field(default=None, max_length=128)
    external_ref: str | None = Field(default=None, max_length=255)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ArtifactCreate] = Field(default_factory=list)

    @field_validator("input_payload")
    @classmethod
    def _payload_fits_in_a_task(cls, value: dict[str, Any]) -> dict[str, Any]:
        """The payload travels in every agent task's input, under Hatchet's 4 MB gRPC limit;
        documents and other large data go as artifacts."""
        size = len(json.dumps(value, separators=(",", ":"), default=str).encode())
        if size > MAX_INPUT_PAYLOAD_BYTES:
            raise ValueError(
                f"input_payload is {size} bytes; the limit is {MAX_INPUT_PAYLOAD_BYTES}. "
                "Upload large data as an artifact."
            )
        return value


class CaseResponse(BaseModel):
    """Case summary and current lifecycle state."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str | None
    external_ref: str | None
    input_payload: dict[str, Any]
    status: CaseStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    artifacts: list[ArtifactResponse] = Field(default_factory=list)


class FileReuse(BaseModel):
    """A case's source file that other cases of the same account also hold (same SHA-256)."""

    artifact_id: str
    filename: str
    other_case_ids: list[str]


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
