"""Validate and evaluate the rules of a Core document stage."""

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from repody_common.contracts import MAX_IDP_REPORT_BYTES, ArtifactRef, IdpDocumentExtraction
from repody_common.document_templates import DocumentDef
from repody_core.app.ports import CaseArtifactStorage
from repody_core.domain.errors import CoreError
from repody_core.schemas.pipelines import IdpExtractionStage
from repody_core.schemas.workflows import WorkflowDefinition, WorkflowRuleCheck, WorkflowRuleChecks
from repody_rules import RULES_ENGINE_VERSION, Definition, Document, RuleResult, describe, evaluate
from repody_rules import validate_definition as validate_rule_definition
from repody_rules.model import DocumentDef as RuleDocumentDef
from repody_rules.schema import Schema, UnresolvedError, field_key

_ROW = re.compile(r"\[\d+\]")


class RuleReport(BaseModel):
    engine_version: str = RULES_ENGINE_VERSION
    results: list[RuleResult]


def _definition(stage: IdpExtractionStage) -> Definition:
    templates: dict[str, DocumentDef] = {}
    for entry in stage.documents:
        template = entry.template
        if templates.setdefault(template.id, template) != template:
            raise CoreError(422, "Use the same template definition for each repeated template ID.")
    return _rule_definition(
        WorkflowDefinition(
            documents=list(templates.values()),
            rules=stage.rules,
            locale=stage.locale,
            timezone=stage.timezone,
        )
    )


def _rule_definition(workflow: WorkflowDefinition) -> Definition:
    return Definition(
        documents=[RuleDocumentDef.model_validate(t.model_dump()) for t in workflow.documents],
        rules=workflow.rules,
        locale=workflow.locale,
        timezone=workflow.timezone,
    )


def validate_documents_stage(stage: IdpExtractionStage) -> None:
    _validate(_definition(stage))


def validate_workflow(workflow: WorkflowDefinition) -> None:
    _validate(_rule_definition(workflow))


def describe_workflow_rules(workflow: WorkflowDefinition) -> WorkflowRuleChecks:
    definition = _rule_definition(workflow)
    issues_by_rule: dict[str, list[str]] = defaultdict(list)
    for issue in validate_rule_definition(definition):
        issues_by_rule[issue.rule_id].append(issue.message)
    return WorkflowRuleChecks(
        rules=[
            WorkflowRuleCheck(
                rule_id=rule.id,
                issues=issues_by_rule[rule.id],
                checks=[describe(condition) for condition in rule.conditions],
            )
            for rule in definition.rules
        ],
        definition_issues=issues_by_rule[""],
    )


def _validate(definition: Definition) -> None:
    issues = validate_rule_definition(definition)
    if issues:
        issue = issues[0]
        location = f"Rule {issue.rule_id}, {issue.path}" if issue.rule_id else issue.path
        raise CoreError(422, f"{location}. {issue.message}")


async def read_extraction_report(
    storage: CaseArtifactStorage, ref: ArtifactRef
) -> IdpDocumentExtraction:
    data = await storage.get(ref.storage_key, bucket=ref.bucket, max_bytes=MAX_IDP_REPORT_BYTES)
    if len(data) != ref.byte_size or hashlib.sha256(data).hexdigest() != ref.sha256:
        raise ValueError("The stored IDP report does not match its reference.")
    return IdpDocumentExtraction.model_validate_json(data)


def _outcome(
    results: list[RuleResult], doubtful_rules: set[str]
) -> Literal["passed", "failed", "warning"]:
    """Only a rule that could be checked passes, and only one that failed on values the extraction
    confirmed rejects. Anything else is for a person."""
    if any(
        rule.status == "failed" and rule.action == "reject" and rule.rule_id not in doubtful_rules
        for rule in results
    ):
        return "failed"
    if any(rule.status != "passed" for rule in results):
        return "warning"
    return "passed"


def _doubtful_rules(
    definition: Definition, results: list[RuleResult], unconfirmed: Iterable[tuple[str, str]]
) -> set[str]:
    """The rules that read a value the extraction could not confirm.

    ``unconfirmed``: document types with a value's key (``total``, ``lines[0].price``). A rule on a
    table's rows names only the table, so any doubtful cell of it counts.
    """
    doubtful = {(field_key(kind), _ROW.sub("", key)) for kind, key in unconfirmed}
    if not doubtful:
        return set()
    schema = Schema.of(definition)
    allowed = {rule.id: schema.allowed(rule) for rule in definition.rules}

    def reads_doubt(rule_id: str, name: str) -> bool:
        try:
            leaf = schema.resolve(name, allowed[rule_id])
        except UnresolvedError:
            return False
        path = ".".join(leaf.path)
        return any(
            kind == leaf.document_type and (key == path or key.startswith(f"{path}."))
            for kind, key in doubtful
        )

    return {
        result.rule_id
        for result in results
        if any(reads_doubt(result.rule_id, name) for name in result.fields)
    }


def check_rules(
    stage: IdpExtractionStage, documents: list[Document], *, received_at: datetime
) -> list[RuleResult]:
    return evaluate(_definition(stage), documents, received_at=received_at)


async def evaluate_document_rules(
    stage: IdpExtractionStage,
    documents: list[Document],
    storage: CaseArtifactStorage,
    *,
    case_id: str,
    received_at: datetime,
    unconfirmed: Iterable[tuple[str, str]] = (),
) -> tuple[Literal["passed", "failed", "warning"], dict[str, int], ArtifactRef]:
    definition = _definition(stage)
    results = check_rules(stage, documents, received_at=received_at)
    encoded = RuleReport(results=results).model_dump_json().encode()
    digest = hashlib.sha256(encoded).hexdigest()
    artifact_id = hashlib.sha256(f"{case_id}:{digest}".encode()).hexdigest()
    key = f"cases/{case_id}/rules/{digest}.json"
    bucket = await storage.put(key, encoded, "application/json")
    ref = ArtifactRef(
        artifact_id=f"rules-{artifact_id}",
        module="core",
        kind="json_report",
        storage_key=key,
        sha256=digest,
        mime_type="application/json",
        byte_size=len(encoded),
        bucket=bucket,
    )
    return (
        _outcome(results, _doubtful_rules(definition, results, unconfirmed)),
        dict(Counter(r.status for r in results)),
        ref,
    )
