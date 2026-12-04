"""A workflow: documents to extract (NuExtract schema) and rules to check."""

from datetime import datetime
from typing import Literal

from pydantic import Field
from repody_common.document_templates import DocumentDef as DocumentDef
from repody_common.document_templates import IclExample as IclExample
from repody_common.document_templates import SchemaField as SchemaField

from repody.schemas.common import CamelModel, Id, Name, Text
from repody.schemas.rule import Rule

# The workflow lifecycle (repody.app.lifecycle). Archived workflows are never returned, so the
# API's status is draft or active; deploying makes a workflow active.
WorkflowState = Literal["draft", "active", "archived"]
WorkflowStatus = Literal["draft", "active"]

# A definition goes into every model request: bounded so one workflow cannot fill the model's
# context (or the API's memory) on every page it reads.
MAX_DOCUMENTS = 20
MAX_RULES = 200


class WorkflowDefinition(CamelModel):
    """What a run executes; stored as JSON on the workflow and copied onto each run."""

    documents: list[DocumentDef] = Field(default_factory=list, max_length=MAX_DOCUMENTS)
    rules: list[Rule] = Field(default_factory=list, max_length=MAX_RULES)


class CreateWorkflow(CamelModel):
    name: Name = "Untitled workflow"
    description: Text = ""
    owner: Name = ""


class WorkflowIn(CreateWorkflow, WorkflowDefinition):
    """What the builder saves. The status is not part of it: only deploying changes it."""


class WorkflowOut(WorkflowIn):
    id: str
    status: WorkflowStatus = Field(description="active once deployed (it has an API key).")
    deployed_at: datetime | None = None
    api_key: str | None = Field(default=None, description="Plaintext key, returned once on deploy.")
    api_key_hint: str | None = None
    total_runs: int = 0
    success_rate: float = 0.0
    last_run: datetime | None = None
    read_only: bool = Field(
        default=False, description="Shared (no account): duplicate it to edit or run it."
    )


class WorkflowList(CamelModel):
    workflows: list[WorkflowOut]


class BulkDelete(CamelModel):
    ids: list[Id] = Field(min_length=1, max_length=500)


class RuleCheck(CamelModel):
    rule_id: str
    issues: list[str]
    checks: list[str] = Field(description="Readable form of each condition, in order.")


class RuleChecks(CamelModel):
    rules: list[RuleCheck]
