"""Case and pipeline schemas (domain-agnostic: supports zero-document jobs)."""

import json
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, ConfigDict, Field, JsonValue, TypeAdapter, field_validator

from repody_common.contracts import ArtifactKind, ModuleSource
from repody_common.models import ApiModel
from repody_core.domain.case_contents import HeadlineValue
from repody_core.domain.lifecycle import ApprovalState
from repody_core.domain.review_reasons import ReviewReason

# A case payload is copied into each agent task; Hatchet messages stop at 4 MB.
MAX_INPUT_PAYLOAD_BYTES = 256 * 1024

# Any JSON value, and an error for one nested too deeply to handle.
BoundedJson = Annotated[Any, AfterValidator(TypeAdapter(JsonValue).validate_python)]

CaseStatus = Literal[
    "open",
    "in_progress",
    "waiting_maker",
    "waiting_checker",
    "approved",
    "rejected",
    "failed",
    "completed",  # its pipeline finished with no review to decide
]

# Nothing is left to do on them.
RESOLVED_STATUSES: tuple[CaseStatus, ...] = ("approved", "rejected", "completed", "failed")


PipelineStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "done",
    "rejected",
    "failed",
    "cancelled",
]


# Why a run failed, for the apps to explain: its documents cannot be read, a service it needs did
# not answer, it passed its deadline, or anything else.
RunErrorCode = Literal["document_refused", "service_unavailable", "timed_out", "failed"]


class ArtifactCreate(ApiModel):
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
    page_count: int | None = Field(default=None, ge=1)


class ArtifactResponse(ArtifactCreate):
    """Persisted artifact metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    case_id: str
    position: int = 0
    superseded_by: str | None = Field(
        default=None, description="The document that replaced this one. Runs leave this one out."
    )
    created_at: datetime

    @property
    def is_current_source(self) -> bool:
        """Whether a run started now reads this document."""
        return self.kind == "source_document" and self.superseded_by is None


class CaseMetadata(ApiModel):
    """Caller-supplied fields shared by standalone cases and new pipeline runs."""

    external_ref: str | None = Field(default=None, max_length=255)
    input_payload: dict[str, BoundedJson] = Field(default_factory=dict)

    @field_validator("input_payload")
    @classmethod
    def _payload_fits_in_a_task(cls, value: dict[str, BoundedJson]) -> dict[str, BoundedJson]:
        """The payload travels in every agent task's input, under Hatchet's 4 MB gRPC limit;
        documents and other large data go as artifacts."""
        size = len(json.dumps(value, separators=(",", ":"), default=str).encode())
        if size > MAX_INPUT_PAYLOAD_BYTES:
            raise ValueError(
                f"input_payload is {size} bytes; the limit is {MAX_INPUT_PAYLOAD_BYTES}. "
                "Upload large data as an artifact."
            )
        return value


class CreateCaseRequest(CaseMetadata):
    """Create a domain-agnostic case (artifacts, JSON input_payload, or both)."""

    account_id: str | None = Field(default=None, max_length=128)
    artifacts: list[ArtifactCreate] = Field(default_factory=list)


class CaseResponse(ApiModel):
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
    waiting_for: list[ReviewReason] = Field(
        default_factory=list,
        description="Why its run waits for a person, the most serious first.",
    )


class CaseSummaryOut(ApiModel):
    """Lightweight case list row including latest Four-Eyes approval state."""

    id: str
    account_id: str | None
    external_ref: str | None
    status: CaseStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    headline: list[HeadlineValue] = Field(
        default_factory=list, description="The first values read from its documents."
    )
    artifact_count: int = 0
    approval_id: str | None = None
    approval_status: ApprovalState | None = None
    waiting_for: list[ReviewReason] = Field(
        default_factory=list,
        description="Why a ``waiting_maker`` case needs a person, the most serious first.",
    )


class SimilarCase(ApiModel):
    """Another case that holds the same document."""

    id: str
    external_ref: str | None
    created_at: datetime
    same_file: bool = Field(
        description="It has the same file. If not, another file was read with the same values."
    )


class CaseValues(ApiModel):
    """What an export says of a case."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str | None
    external_ref: str | None
    status: CaseStatus
    created_at: datetime
    extracted: dict[str, Any] | None


class CaseListResponse(ApiModel):
    """Paginated list of cases ordered newest first."""

    items: list[CaseSummaryOut]
    total: int
