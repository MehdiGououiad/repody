"""Unit tests for cross-service contracts and Four-Eyes enforcement."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    FourEyesApprovalEvent,
    FraudFinding,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpCappedExtractDocumentInput,
    IdpExtractDocumentInput,
)
from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.ids import new_id


def test_case_ref_supports_zero_document_payloads() -> None:
    case = CaseRef(
        case_id=new_id("case"),
        account_id="client-bank-a",
        input_payload={"portal_url": "https://core.internal", "transfer_ref": "TX-99"},
    )
    assert case.case_id.startswith("case-")
    assert case.artifacts == []
    assert case.input_payload["transfer_ref"] == "TX-99"


def test_document_extraction_bounds_its_hatchet_input() -> None:
    source = ArtifactRef(
        artifact_id=new_id("art"),
        module="core",
        kind="source_document",
        storage_key="cases/1/source.pdf",
        sha256="a" * 64,
        mime_type="application/pdf",
        byte_size=128,
    )
    template = DocumentDef(id="invoice", schema=[SchemaField(name="Total")])
    task = IdpExtractDocumentInput(source=source, template=template)
    assert IdpExtractDocumentInput.model_validate_json(task.model_dump_json()) == task

    with pytest.raises(ValidationError, match="page_limit"):
        IdpCappedExtractDocumentInput.model_validate_json(task.model_dump_json())
    capped = IdpCappedExtractDocumentInput(source=source, template=template, page_limit=2)
    assert IdpCappedExtractDocumentInput.model_validate_json(capped.model_dump_json()) == capped

    large_template = DocumentDef(
        id="invoice",
        schema=[
            SchemaField(name=f"Field {index}", description="x" * 20_000) for index in range(14)
        ],
    )
    with pytest.raises(ValidationError, match="256 KiB"):
        IdpExtractDocumentInput(source=source, template=large_template)


@pytest.mark.parametrize("decision", ["approved", "rejected", "returned_to_maker"])
def test_four_eyes_approval_rejects_same_maker_and_checker(decision: str) -> None:
    digest = "a" * 64
    now = datetime(2026, 11, 27, 15, 0, tzinfo=UTC)
    with pytest.raises(ValidationError, match="Four-eyes violation"):
        FourEyesApprovalEvent(
            approval_id=new_id("apr"),
            case_id=new_id("case"),
            payload_sha256=digest,
            maker_sub="user-1",
            checker_sub="user-1",
            decision=decision,  # type: ignore[arg-type]
            decided_at=now,
        )

    valid = FourEyesApprovalEvent(
        approval_id=new_id("apr"),
        case_id=new_id("case"),
        payload_sha256=digest,
        maker_sub="user-1",
        checker_sub="user-2",
        decision=decision,  # type: ignore[arg-type]
        note="Verified against source scan.",
        decided_at=now,
    )
    assert valid.checker_sub != valid.maker_sub


def test_fraud_inspect_file_contract_round_trip() -> None:
    source = ArtifactRef(
        artifact_id=new_id("art"),
        module="core",
        kind="source_document",
        storage_key="cases/1/source.pdf",
        sha256="a" * 64,
        mime_type="application/pdf",
        byte_size=4096,
    )
    preview = ArtifactRef(
        artifact_id=new_id("art"),
        module="fraud",
        kind="page_preview",
        storage_key="fraud/acct/aaaa/page-1.webp",
        sha256="b" * 64,
        mime_type="image/webp",
        byte_size=1024,
        bucket="repody-artifacts",
        source_artifact_id=source.artifact_id,
        page=1,
    )
    inp = FraudInspectFileInput(account_id="client-a", source=source, document_type="invoice")
    assert FraudInspectFileInput.model_validate_json(inp.model_dump_json()) == inp
    with pytest.raises(ValidationError, match="source document"):
        FraudInspectFileInput(source=preview)

    out = FraudInspectFileOutput(
        source_artifact_id=source.artifact_id,
        file_sha256=source.sha256,
        policy_version="2026.12-lean-v1",
        document_type="invoice",
        page_count=1,
        requires_review=True,
        review_codes=["PDF_TEXT_COVERED"],
        risk_score=100,
        severity="high",
        previews=[preview],
    )
    restored = FraudInspectFileOutput.model_validate_json(out.model_dump_json())
    assert restored == out


def test_fraud_finding_defaults_and_rich_fields() -> None:
    legacy_finding = FraudFinding(
        detector="pdf_structure",
        tier=1,
        code="PDF_SUSPICIOUS_PRODUCER",
        severity="medium",
        title="Suspicious producer",
        detail="Produced by Canva.",
    )
    assert legacy_finding.signal_class == "corroborating"
    assert legacy_finding.signal_family == "general"
    assert legacy_finding.confidence == 0.8
    assert legacy_finding.field_path is None
    assert legacy_finding.evidence_data is None

    rich_finding = FraudFinding(
        detector="pdf_visual",
        tier=1,
        code="PDF_TEXT_COVERED",
        severity="high",
        title="Opaque shape covers earlier text",
        detail="An opaque filled path overlaps text drawn earlier on page 1.",
        page=1,
        bbox=(0.1, 0.2, 0.4, 0.25),
        signal_class="hard",
        signal_family="pdf_visual",
        confidence=0.95,
        field_path="total_amount",
        evidence_data={"kind": "covered_text", "covered_count": 1},
    )
    assert FraudFinding.model_validate_json(rich_finding.model_dump_json()) == rich_finding
