"""Service-level pipeline and forensic contract tests for the ``repody_fraud`` worker."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from PIL import Image, ImageDraw
from tests.conftest import make_clean_pdf, make_tampered_incremental_pdf

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    FraudPostVerifyInput,
    FraudPreCheckInput,
    FraudScanInput,
    IdpDocumentContext,
)
from repody_fraud.app.service import FraudService


async def _put_pdf_artifact(
    fraud_storage: Any, *, key: str, data: bytes, artifact_id: str = "art-src-1"
) -> ArtifactRef:
    await fraud_storage.put_bytes(key, data, "application/pdf")
    return ArtifactRef(
        artifact_id=artifact_id,
        module="core",
        kind="source_document",
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type="application/pdf",
        byte_size=len(data),
    )


def _make_canva_invoice_pdf() -> bytes:
    """Create a clean single-revision native-vector invoice PDF produced by Canva."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pikepdf.Dictionary(
        Type=pikepdf.Name.Font,
        Subtype=pikepdf.Name.Type1,
        BaseFont=pikepdf.Name("/Helvetica"),
    )
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    content = (
        b"q 0.12 0.23 0.54 rg 0 740 595 102 re f Q\n"
        b"BT /F1 18 Tf 1 1 1 rg 48 780 Td (ATELIER STUDIO - INVOICE 2026-042) Tj ET\n"
        b"BT /F1 12 Tf 0.06 0.09 0.16 rg 48 660 Td (Design Consulting Services) Tj ET\n"
        b"BT /F1 12 Tf 0.06 0.09 0.16 rg 48 630 Td (Subtotal: 100.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 0.06 0.09 0.16 rg 48 605 Td (VAT 20%: 20.00 EUR) Tj ET\n"
        b"BT /F1 14 Tf 0.06 0.09 0.16 rg 48 570 Td (Total Due: 120.00 EUR) Tj ET\n"
    )
    page.Contents = pikepdf.Stream(pdf, content)
    pdf.docinfo["/Producer"] = "Canva"
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdf:Producer"] = "Canva"
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _make_whiteout_pdf() -> bytes:
    """Create a PDF with native text covered in Z-order by an opaque white filled rectangle."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    font = pikepdf.Dictionary(
        Type=pikepdf.Name.Font,
        Subtype=pikepdf.Name.Type1,
        BaseFont=pikepdf.Name("/Helvetica"),
    )
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    content = (
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total Due: 1250.00 EUR) Tj ET\n"
        b"q 1 1 1 rg 68 692 220 26 re f Q\n"
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total Due: 9250.00 EUR) Tj ET\n"
    )
    page.Contents = pikepdf.Stream(pdf, content)
    pdf.docinfo["/Producer"] = "RepodyERP 2.0"
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _make_altered_template_pdf() -> bytes:
    """Create a visually near-identical PDF with different SHA-256 bytes (altered template)."""
    img = Image.new("RGB", (600, 300), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(24, 24), (576, 276)], outline=(30, 41, 59), width=3)
    draw.text((48, 80), "RECYCLED INVOICE", fill=(15, 23, 42))
    draw.point((550, 250), fill=(247, 249, 251))

    pdf = pikepdf.Pdf.new()
    width, height = img.size
    page = pdf.add_blank_page(page_size=(width, height))
    img_stream = pikepdf.Stream(
        pdf,
        img.convert("RGB").tobytes(),
        Type=pikepdf.Name("/XObject"),
        Subtype=pikepdf.Name("/Image"),
        Width=width,
        Height=height,
        ColorSpace=pikepdf.Name("/DeviceRGB"),
        BitsPerComponent=8,
    )
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=img_stream))
    page.Contents = pikepdf.Stream(pdf, f"q {width} 0 0 {height} 0 0 cm /Im0 Do Q".encode("ascii"))
    pdf.docinfo["/Producer"] = "RepodyERP 2.0"
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdf:Producer"] = "RepodyERP 2.0"
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


async def test_run_scan_analyzes_pdf_json_and_persists_evidence_artifacts(
    fraud_service: FraudService,
    fraud_storage: Any,
) -> None:
    tampered = make_tampered_incremental_pdf()
    art = await _put_pdf_artifact(fraud_storage, key="cases/c-tamp/tampered.pdf", data=tampered)
    out = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-tampered", artifacts=[art]),
            artifacts=[art],
            extracted_data={"iban": "DE00BADIBAN"},
            stage_id="pipe-tamp:0",
        )
    )
    assert out.risk_score >= 85
    assert out.severity == "critical"
    assert out.short_circuit_recommended is True
    assert out.requires_four_eyes is True
    assert out.decision_band == "short_circuit_reject"
    assert out.score_breakdown is not None
    assert out.score_breakdown["hard_floor_applied"] is True
    codes = {f.code for f in out.findings}
    assert "PDF_REVISION_VISUAL_CHANGE" in codes
    assert "INVALID_IBAN" in codes
    kinds = {a.kind for a in out.generated_artifacts}
    assert "page_preview" in kinds
    assert "pdf_revision_diff" in kinds
    preview = next(a for a in out.generated_artifacts if a.kind == "page_preview")
    preview_bytes = await fraud_storage.get_bytes(preview.storage_key)
    assert preview_bytes.startswith(b"\x89PNG")


async def test_clean_pdf_and_canva_invoice_auto_pass_with_page_preview(
    fraud_service: FraudService,
    fraud_storage: Any,
) -> None:
    clean_art = await _put_pdf_artifact(
        fraud_storage, key="cases/c-clean/clean.pdf", data=make_clean_pdf(), artifact_id="art-clean"
    )
    clean_out = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-clean", artifacts=[clean_art]),
            artifacts=[clean_art],
            document_type="generic",
        )
    )
    assert clean_out.risk_score == 0
    assert clean_out.severity == "clean"
    assert clean_out.decision_band == "auto_pass"
    assert clean_out.requires_four_eyes is False
    assert clean_out.short_circuit_recommended is False
    assert clean_out.document_type == "generic"
    assert len([a for a in clean_out.generated_artifacts if a.kind == "page_preview"]) == 1

    canva_art = await _put_pdf_artifact(
        fraud_storage,
        key="cases/c-canva/canva.pdf",
        data=_make_canva_invoice_pdf(),
        artifact_id="art-canva",
    )
    canva_out = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-canva", artifacts=[canva_art]),
            artifacts=[canva_art],
            document_type="invoice",
            extracted_data={"subtotal": "100.00", "tax": "20.00", "total": "120.00"},
        )
    )
    assert canva_out.document_type == "invoice"
    assert canva_out.decision_band == "auto_pass"
    assert canva_out.requires_four_eyes is False
    assert canva_out.risk_score <= 10


async def test_whiteout_pdf_and_bank_statement_running_balance_short_circuit(
    fraud_service: FraudService,
    fraud_storage: Any,
) -> None:
    wo_art = await _put_pdf_artifact(
        fraud_storage,
        key="cases/c-wo/whiteout.pdf",
        data=_make_whiteout_pdf(),
        artifact_id="art-wo",
    )
    wo_out = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-wo", artifacts=[wo_art]),
            artifacts=[wo_art],
            document_type="invoice",
        )
    )
    # A whiteout mask alone goes to a reviewer: genuine table fills can look like one.
    assert wo_out.short_circuit_recommended is False
    assert wo_out.decision_band == "four_eyes_review"
    assert any(f.code == "PDF_WHITEOUT_MASK_OVER_TEXT" for f in wo_out.findings)

    bank_payload = {
        "opening_balance": "1000.00",
        "closing_balance": "5000.00",
        "transactions": [
            {
                "date": "2026-10-01",
                "description": "Salary",
                "amount": "500.00",
                "balance": "1500.00",
            },
            {
                "date": "2026-10-05",
                "description": "Rent",
                "amount": "-200.00",
                "balance": "5000.00",
            },
        ],
    }
    bank_out = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-bank"),
            document_type="bank_statement",
            extracted_data=bank_payload,
        )
    )
    assert bank_out.document_type == "bank_statement"
    assert bank_out.decision_band == "short_circuit_reject"
    assert bank_out.short_circuit_recommended is True
    assert bank_out.score_breakdown is not None
    assert bank_out.score_breakdown["hard_floor_applied"] is True
    assert "BANK_RUNNING_BALANCE_IMPOSSIBLE" in bank_out.score_breakdown["hard_signal_codes"]


@pytest.mark.parametrize(
    ("explicit", "types", "expected"),
    [
        ("generic", {"document": "Facture"}, "invoice"),
        ("generic", {"document": "Invoice", "second": "Bank Statement"}, "generic"),
        ("generic", {"document": "unknown"}, "generic"),
        ("bank_statement", {"document": "Invoice"}, "bank_statement"),
        ("generic", {}, "generic"),
    ],
)
async def test_post_verify_selects_policy_from_document_context(
    fraud_service: FraudService,
    explicit: str,
    types: dict[str, str],
    expected: str,
) -> None:
    documents = types or {"document": ""}
    result = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-context"),
            artifacts=[],
            document_type=explicit,
            extracted_data={key: {"total": 100} for key in documents},
            document_context={
                key: IdpDocumentContext(document_type=doc_type, locale="fr-FR")
                for key, doc_type in types.items()
            },
        )
    )
    report = await fraud_service.get_analysis(result.analysis_id, account_id=None)
    assert report.document_type == expected
    assert report.score_breakdown is not None
    assert set(report.score_breakdown.document_context.keys()) == set(types.keys())


async def test_post_verify_downgrades_hard_semantic_signal_on_unconfirmed_field(
    fraud_service: FraudService,
) -> None:
    statement = {
        "Statement": {
            "opening_balance": "1000.00",
            "closing_balance": "7500.00",
            "transactions": [
                {
                    "date": "2026-10-01",
                    "description": "Deposit",
                    "amount": "500.00",
                    "balance": "7500.00",
                }
            ],
        }
    }

    confirmed = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-confirmed"),
            artifacts=[],
            extracted_data=statement,
            document_context={
                "Statement": IdpDocumentContext(
                    document_type="Bank Statement",
                    locale="en-GB",
                    second_read="agreed",
                    unconfirmed_fields=[],
                )
            },
        )
    )
    confirmed_report = await fraud_service.get_analysis(confirmed.analysis_id, account_id=None)
    assert confirmed_report.decision_band == "short_circuit_reject"
    assert confirmed_report.short_circuit_recommended is True

    disagreed = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-disagreed"),
            artifacts=[],
            extracted_data=statement,
            document_context={
                "Statement": IdpDocumentContext(
                    document_type="Bank Statement",
                    locale="en-GB",
                    second_read="disagreed",
                    unconfirmed_fields=["closing_balance"],
                )
            },
        )
    )
    disagreed_report = await fraud_service.get_analysis(disagreed.analysis_id, account_id=None)
    assert disagreed_report.decision_band == "four_eyes_review"
    assert disagreed_report.short_circuit_recommended is False
    assert disagreed_report.requires_four_eyes is True
    assert disagreed_report.score_breakdown is not None
    assert disagreed_report.score_breakdown.document_context["Statement"].second_read == "disagreed"
    assert any(
        f.code == "BANK_RUNNING_BALANCE_IMPOSSIBLE"
        and f.signal_class == "corroborating"
        and (f.evidence_data or {}).get("extraction_unconfirmed") is True
        for f in disagreed_report.findings
    )

    failed_second_read = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-failed-second-read"),
            artifacts=[],
            extracted_data=statement,
            document_context={
                "Statement": IdpDocumentContext(
                    document_type="Bank Statement",
                    locale="en-GB",
                    second_read="failed",
                    unconfirmed_fields=[],
                )
            },
        )
    )
    failed_report = await fraud_service.get_analysis(
        failed_second_read.analysis_id, account_id=None
    )
    assert failed_report.decision_band == "four_eyes_review"
    assert failed_report.short_circuit_recommended is False


async def test_locale_drives_us_dates_and_vat_schedule_in_post_verify_and_scan(
    fraud_service: FraudService,
) -> None:
    us_invoice = {
        "Invoice": {
            "invoice_date": "03/05/2026",
            "due_date": "03/15/2026",
            "subtotal": "100.00",
            "tax": "10.00",
            "total": "110.00",
        }
    }

    without_locale = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-us-no-locale"),
            artifacts=[],
            extracted_data=us_invoice,
            document_context={"Invoice": IdpDocumentContext(document_type="Invoice")},
        )
    )
    assert any(f.code == "DATE_CHRONOLOGY_ERROR" for f in without_locale.findings)

    with_us_locale = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-us-locale"),
            artifacts=[],
            extracted_data=us_invoice,
            document_context={
                "Invoice": IdpDocumentContext(document_type="Invoice", locale="en-US")
            },
        )
    )
    assert not any(f.code == "DATE_CHRONOLOGY_ERROR" for f in with_us_locale.findings)

    fr_vat = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-fr-vat"),
            artifacts=[],
            extracted_data={
                "Facture": {
                    "subtotal": "100.00",
                    "vat_rate": "15%",
                    "tax": "15.00",
                    "total": "115.00",
                }
            },
            document_context={
                "Facture": IdpDocumentContext(document_type="Facture", locale="fr-FR")
            },
        )
    )
    assert any(
        f.code == "VAT_RATE_NON_STATUTORY" and (f.evidence_data or {}).get("country") == "FR"
        for f in fr_vat.findings
    )

    scan_us = await fraud_service.run_scan(
        FraudScanInput(
            case=CaseRef(case_id="case-scan-us"),
            document_type="invoice",
            locale="en-US",
            extracted_data=us_invoice["Invoice"],
        )
    )
    assert scan_us.decision_band == "auto_pass"
    assert scan_us.score_breakdown is not None
    assert scan_us.score_breakdown["document_context"]["invoice"]["locale"] == "en-US"


async def test_pre_check_detects_template_reuse_and_chains_post_verify(
    fraud_service: Any,
    fraud_storage: Any,
) -> None:
    clean_pdf = make_clean_pdf("RECYCLED INVOICE")
    sha = hashlib.sha256(clean_pdf).hexdigest()
    art1 = await _put_pdf_artifact(
        fraud_storage, key="cases/c1/doc.pdf", data=clean_pdf, artifact_id="art-c1"
    )
    await fraud_storage.put_bytes("cases/c2/doc.pdf", clean_pdf, "application/pdf")

    first = await fraud_service.run_pre_check(
        FraudPreCheckInput(case=CaseRef(case_id="case-1", artifacts=[art1]), artifacts=[art1])
    )
    assert first.risk_score == 0
    assert first.short_circuit_recommended is False
    assert any(a.kind == "page_preview" for a in first.generated_artifacts)

    art2 = art1.model_copy(update={"artifact_id": "art-c2", "storage_key": "cases/c2/doc.pdf"})
    second = await fraud_service.run_pre_check(
        FraudPreCheckInput(case=CaseRef(case_id="case-2", artifacts=[art2]), artifacts=[art2])
    )
    exact_hits = [f for f in second.findings if f.code == "TEMPLATE_REUSE_DETECTED"]
    assert exact_hits
    assert exact_hits[0].evidence_data is not None
    assert exact_hits[0].evidence_data["match_type"] == "exact_resubmission"
    assert exact_hits[0].signal_class == "contextual"

    altered_pdf = _make_altered_template_pdf()
    altered_sha = hashlib.sha256(altered_pdf).hexdigest()
    assert altered_sha != sha
    art3 = await _put_pdf_artifact(
        fraud_storage, key="cases/c3/doc.pdf", data=altered_pdf, artifact_id="art-c3"
    )
    third = await fraud_service.run_pre_check(
        FraudPreCheckInput(case=CaseRef(case_id="case-3", artifacts=[art3]), artifacts=[art3])
    )
    altered_hits = [f for f in third.findings if f.code == "TEMPLATE_REUSE_DETECTED"]
    assert altered_hits
    assert altered_hits[0].evidence_data is not None
    assert altered_hits[0].evidence_data["match_type"] == "similar_template"
    assert altered_hits[0].signal_class == "contextual"
    assert third.risk_score <= 10

    post = await fraud_service.run_post_verify(
        FraudPostVerifyInput(
            case=CaseRef(case_id="case-1", artifacts=[art1]),
            artifacts=[art1],
            extracted_data={"subtotal": "100.00", "tax": "20.00", "total": "150.00"},
            pre_check_analysis_id=first.analysis_id,
        )
    )
    assert post.requires_four_eyes is True
    assert any(f.code == "MATH_TOTAL_MISMATCH" for f in post.findings)


def test_alembic_0007_chains_cleanly_from_0006() -> None:
    import importlib.util

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0007_drop_standalone_jobs.py"
    )
    spec = importlib.util.spec_from_file_location("alembic_0007", mig_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0007"
    assert module.down_revision == "0006"
