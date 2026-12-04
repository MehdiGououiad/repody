"""Validate and evaluate the rules of a Core document stage."""

import hashlib
from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel

from repody_common.contracts import MAX_IDP_REPORT_BYTES, ArtifactRef, IdpDocumentExtraction
from repody_common.document_templates import DocumentDef
from repody_core.app.ports import CaseArtifactStorage
from repody_core.schemas.errors import CoreError
from repody_core.schemas.pipelines import IdpExtractionStage
from repody_core.schemas.workflows import WorkflowDefinition, WorkflowRuleCheck, WorkflowRuleChecks
from repody_rules import RULES_ENGINE_VERSION, Definition, Document, RuleResult, describe, evaluate
from repody_rules import validate_definition as validate_rule_definition
from repody_rules.model import DocumentDef as RuleDocumentDef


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
        ]
    )


def _validate(definition: Definition) -> None:
    issues = validate_rule_definition(definition)
    if issues:
        issue = issues[0]
        location = f"Rule {issue.rule_id}, {issue.path}" if issue.rule_id else issue.path
        raise CoreError(422, f"{location}. {issue.message}")


async def _read_report(storage: CaseArtifactStorage, ref: ArtifactRef) -> IdpDocumentExtraction:
    data = await storage.get(ref.storage_key, bucket=ref.bucket, max_bytes=MAX_IDP_REPORT_BYTES)
    if len(data) != ref.byte_size or hashlib.sha256(data).hexdigest() != ref.sha256:
        raise ValueError("The stored IDP report does not match its reference.")
    return IdpDocumentExtraction.model_validate_json(data)


def _outcome(results: list[RuleResult]) -> Literal["passed", "failed", "warning"]:
    if any(rule.status == "failed" and rule.action == "reject" for rule in results):
        return "failed"
    if any(
        rule.status in ("failed", "error") or (rule.status == "skipped" and rule.action == "reject")
        for rule in results
    ):
        return "warning"
    return "passed"


async def evaluate_document_rules(
    stage: IdpExtractionStage,
    reports: list[ArtifactRef],
    storage: CaseArtifactStorage,
    *,
    case_id: str,
) -> tuple[Literal["passed", "failed", "warning"], dict[str, int], ArtifactRef]:
    definition = _definition(stage)
    documents = []
    for entry, ref in zip(stage.documents, reports, strict=True):
        report = await _read_report(storage, ref)
        documents.append(
            Document(
                id=entry.artifact_id, document_type=entry.template.document_type, data=report.fields
            )
        )
    results = evaluate(definition, documents)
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
    return _outcome(results), dict(Counter(r.status for r in results)), ref
