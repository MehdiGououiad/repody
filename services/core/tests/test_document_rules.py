"""Core evaluates the case's stored IDP reports with the shared rule engine."""

import hashlib
from datetime import UTC, datetime
from typing import Literal

import pytest

from repody_common.contracts import ArtifactRef, ExtractionMeta, IdpDocumentExtraction, ValueCheck
from repody_core.app.document_rules import (
    RuleReport,
    evaluate_document_rules,
    read_extraction_report,
    validate_documents_stage,
)
from repody_core.app.ports import CaseArtifactStorage
from repody_core.domain.errors import CoreError
from repody_core.schemas.pipelines import IdpDocumentsStage
from repody_rules import RULES_ENGINE_VERSION, Document

RECEIVED_AT = datetime(2026, 3, 30, tzinfo=UTC)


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
    ("action", "total", "check", "outcome", "rule_status"),
    [
        ("reject", 120, "confirmed", "passed", "passed"),
        ("reject", 20, "confirmed", "failed", "failed"),
        # Audit 2026-12-15: a doubtful value rejected a case, and a missing one passed a flag rule.
        ("reject", 20, "mismatch", "warning", "failed"),
        ("reject", 20, "not_checked", "warning", "failed"),
        ("flag", 20, "confirmed", "warning", "failed"),
        ("reject", None, None, "warning", "skipped"),
        ("flag", None, None, "warning", "skipped"),
    ],
)
async def test_document_rule_report_preserves_result_and_disposition(
    core_storage: CaseArtifactStorage,
    action: Literal["flag", "reject"],
    total: int | None,
    check: Literal["confirmed", "mismatch", "not_checked"] | None,
    outcome: str,
    rule_status: str,
) -> None:
    checks = {"Total": ValueCheck(status=check)} if check else {}
    extraction = IdpDocumentExtraction(
        fields={"Total": total}, checks=checks, meta=ExtractionMeta()
    )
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
        received_at=RECEIVED_AT,
        unconfirmed=[("Invoice", key) for key in verified.unconfirmed],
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


@pytest.mark.parametrize(
    ("unconfirmed", "outcome"),
    [
        ([("Invoice", "lines[1].price")], "warning"),  # a cell of the table the rule adds up
        ([("Invoice", "seller.name")], "failed"),  # a value the rule does not read
        ([("Receipt", "lines[1].price")], "failed"),  # the same name in another document
        ([], "failed"),
    ],
)
async def test_only_a_doubtful_value_the_rule_reads_holds_back_a_rejection(
    core_storage: CaseArtifactStorage, unconfirmed: list[tuple[str, str]], outcome: str
) -> None:
    lines = {
        "name": "lines",
        "templateType": "object-array",
        "children": [{"name": "price", "templateType": "number"}],
    }
    seller = {"name": "seller", "templateType": "object", "children": [{"name": "name"}]}
    total = {"kind": "agg", "fn": "sum", "table": "Invoice.lines", "column": "price"}
    stage = IdpDocumentsStage.model_validate(
        {
            "documents": [
                {
                    "artifact_id": name,
                    "template": {"id": name, "documentType": name, "schema": [lines, seller]},
                }
                for name in ("Invoice", "Receipt")
            ],
            "rules": [
                {
                    "id": "sum",
                    "severity": "reject",
                    "conditions": [
                        {
                            "left": total,
                            "operator": ">=",
                            "right": {"kind": "literal", "value": "100"},
                        }
                    ],
                }
            ],
        }
    )
    data = {"lines": [{"price": 10}, {"price": 20}], "seller": {"name": "A"}}
    documents = [
        Document(id=name, document_type=name, data=data) for name in ("Invoice", "Receipt")
    ]
    actual, _, _ = await evaluate_document_rules(
        stage,
        documents,
        core_storage,
        case_id="case",
        received_at=RECEIVED_AT,
        unconfirmed=unconfirmed,
    )
    assert actual == outcome
