"""Saved document workflow drafts and immutable published definitions."""

from datetime import datetime
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from repody_common.document_templates import DocumentDef
from repody_common.models import ApiModel
from repody_rules import Rule

WorkflowName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class WorkflowDefinition(ApiModel):
    documents: list[DocumentDef] = Field(default_factory=list, max_length=20)
    rules: list[Rule] = Field(default_factory=list, max_length=200)
    locale: str | None = Field(default=None, max_length=35)
    timezone: str | None = Field(default=None, max_length=64)
    always_approve: bool = Field(
        default=False,
        description="Two people approve every case. Otherwise a case is reviewed only when something in it needs a person, and a clean one finishes on its own.",
    )

    @model_validator(mode="after")
    def unique_templates(self) -> Self:
        if len({document.id for document in self.documents}) != len(self.documents):
            raise ValueError("Each document template needs its own ID.")
        return self


class WorkflowDraft(ApiModel):
    name: WorkflowName
    definition: WorkflowDefinition = Field(default_factory=WorkflowDefinition)


class WorkflowRuleCheck(ApiModel):
    rule_id: str = Field(serialization_alias="ruleId")
    issues: list[str]
    checks: list[str]


class WorkflowRuleChecks(ApiModel):
    rules: list[WorkflowRuleCheck]
    definition_issues: list[str] = Field(
        default_factory=list, serialization_alias="definitionIssues"
    )


class DuplicateWorkflowRequest(ApiModel):
    name: WorkflowName


class UpdateWorkflowDraft(WorkflowDraft):
    expected_revision: int = Field(ge=1)


class PublishWorkflowRequest(ApiModel):
    expected_revision: int = Field(ge=1)


class WorkflowSummary(ApiModel):
    id: str
    account_id: str | None = None
    name: str
    revision: int
    published_version: int | None
    unpublished_changes: bool = Field(
        default=False, description="The draft was saved again after its last publication."
    )
    updated_at: datetime


class WorkflowResponse(WorkflowSummary):
    definition: WorkflowDefinition


class WorkflowVersionSummary(ApiModel):
    workflow_id: str
    account_id: str | None
    version: int
    source_revision: int
    name: str
    published_at: datetime


class WorkflowVersionResponse(WorkflowVersionSummary):
    definition: WorkflowDefinition
