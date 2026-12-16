"""Four-Eyes (Maker-Checker) approval schemas."""

import json
from datetime import datetime
from typing import Any

from pydantic import ConfigDict, Field, field_validator

from repody_common.contracts import FourEyesDecision
from repody_common.models import ApiModel
from repody_core.domain.lifecycle import REVIEW_EVIDENCE_FIELDS
from repody_core.domain.lifecycle import ApprovalState as ApprovalStatus
from repody_core.schemas.cases import MAX_INPUT_PAYLOAD_BYTES, BoundedJson
from repody_rules import RuleResult


class FieldOverrideInput(ApiModel):
    """Human field correction proposed during Maker review."""

    field_path: str = Field(min_length=1, max_length=256)
    after_value: BoundedJson
    reason: str = Field(min_length=1, max_length=2000)


class CreateApprovalRequest(ApiModel):
    """Open a Four-Eyes approval checkpoint for a case."""

    case_id: str = Field(min_length=1, max_length=128)
    stage_name: str = Field(min_length=1, max_length=128)
    payload_snapshot: dict[str, BoundedJson] = Field(default_factory=dict)

    @field_validator("payload_snapshot")
    @classmethod
    def _validate_payload_snapshot(cls, value: dict[str, BoundedJson]) -> dict[str, BoundedJson]:
        if not REVIEW_EVIDENCE_FIELDS.isdisjoint(value):
            raise ValueError("Only Core can attach review evidence references.")
        encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_INPUT_PAYLOAD_BYTES:
            raise ValueError(
                f"payload_snapshot exceeds the {MAX_INPUT_PAYLOAD_BYTES // 1024} KiB limit."
            )
        return value


class MakerSubmitRequest(ApiModel):
    """Maker review submission (with optional audited field overrides)."""

    overrides: list[FieldOverrideInput] = Field(default_factory=list, max_length=100)
    note: str = Field(default="", max_length=4000)


class ReviewPreview(ApiModel):
    """What submitting a review would say, without submitting it."""

    rule_results: list[RuleResult]


class CheckerDecisionRequest(ApiModel):
    """Independent Checker decision (must be a distinct actor from Maker)."""

    decision: FourEyesDecision
    note: str = Field(
        default="",
        max_length=4000,
        description="Required to reject, to return, and to approve while a rule does not pass.",
    )
    expected_updated_at: datetime | None = None


class FieldOverrideResponse(ApiModel):
    """Immutable record of a human field edit."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    case_id: str
    approval_task_id: str
    field_path: str
    before_value: Any
    after_value: Any
    actor_sub: str
    reason: str
    created_at: datetime


class ApprovalTaskResponse(ApiModel):
    """Persisted Four-Eyes approval task state."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    case_id: str
    stage_name: str
    status: ApprovalStatus
    payload_snapshot: dict[str, Any]
    payload_sha256: str
    maker_sub: str | None
    maker_note: str
    maker_decided_at: datetime | None
    checker_sub: str | None
    checker_note: str
    checker_decided_at: datetime | None
    created_at: datetime
    updated_at: datetime
    overrides: list[FieldOverrideResponse] = Field(default_factory=list)
    rule_results: list[RuleResult] | None = Field(
        default=None,
        description="The workflow's rules on the submitted values, corrections included. None "
        "until the Maker submits, and when the review has no extracted document.",
    )


class ApprovalListResponse(ApiModel):
    """Paginated list of Four-Eyes approval tasks ordered newest first."""

    items: list[ApprovalTaskResponse]
    total: int
