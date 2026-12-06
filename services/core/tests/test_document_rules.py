"""Core evaluates the case's stored IDP reports with the shared rule engine."""

import hashlib
from typing import Literal

import pytest

from repody_common.contracts import ArtifactRef, ExtractionMeta, IdpDocumentExtraction
from repody_core.app.document_rules import (
    RuleReport,
    evaluate_document_rules,
    read_extraction_report,
    validate_documents_stage,
)
from repody_core.app.ports import CaseArtifactStorage
from repody_core.schemas.errors import CoreError
from repody_core.schemas.pipelines import IdpDocumentsStage
from repody_rules import RULES_ENGINE_VERSION, Document


def stage_with_rule(*, action: str = "reject", field: str = "Total") -> IdpDocumentsStage:
    return IdpDocumentsStage.model_validate(
        {
            "documents": [
                {
                    "artifact_id": "source",
                    "template": {
                        "id": "invoice",
                        "documentType": "Invoice",
                        "schema": [{"name": "Total", "templateType": "number"}],
                    },
                }
            ],
            "rules": [
                {
                    "id": "min-total",
                    "severity": action,
                    "conditions": [
                        {
                            "left": {"kind": "field", "field": field},
                            "operator": ">=",
                            "right": {"kind": "literal", "value": "100"},
                        }
                    ],
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("action", "total", "outcome", "rule_status"),
    [
        ("reject", 120, "passed", "passed"),
        ("reject", 20, "failed", "failed"),
        ("flag", 20, "warning", "failed"),
        ("reject", None, "warning", "skipped"),
    ],
)
async def test_document_rule_report_preserves_result_and_disposition(
    core_storage: CaseArtifactStorage,
    action: Literal["flag", "reject"],
    total: int | None,
    outcome: str,
    rule_status: str,
) -> None:
    extraction = IdpDocumentExtraction(fields={"Total": total}, meta=ExtractionMeta())
    encoded = extraction.model_dump_json().encode()
    key = "idp-reports/source/extraction.json"
    bucket = await core_storage.put(key, encoded, "application/json")
    source_report = ArtifactRef(
        artifact_id="extraction-report",
        module="idp",
        kind="json_report",
        sha256=hashlib.sha256(encoded).hexdigest(),
        mime_type="application/json",
        byte_size=len(encoded),
        storage_key=key,
        bucket=bucket,
        source_artifact_id="source",
    )
    stage = stage_with_rule(action=action)
    validate_documents_stage(stage)
    verified = await read_extraction_report(core_storage, source_report)
    actual, counts, ref = await evaluate_document_rules(
        stage,
        [Document(id="source", document_type="Invoice", data=verified.fields)],
        core_storage,
        case_id="case",
    )
    assert (actual, counts) == (outcome, {rule_status: 1})
    report = RuleReport.model_validate_json(
        await core_storage.get(ref.storage_key, bucket=ref.bucket)
    )
    assert report.engine_version == RULES_ENGINE_VERSION
    assert [(r.rule_id, r.status) for r in report.results] == [("min-total", rule_status)]
    assert ref.module == "core"


def test_reject_rule_with_unknown_field_before_spawning_a_worker() -> None:
    with pytest.raises(CoreError, match="Missing"):
        validate_documents_stage(stage_with_rule(field="Missing"))
