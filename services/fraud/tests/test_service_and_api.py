"""Integration-style API and service pipeline tests for ``repody_fraud``."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw
from tests.conftest import (
    InlineFraudJobs,
    make_clean_pdf,
    make_tampered_incremental_pdf,
    read_submitted_report,
)

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    FraudFinding,
    FraudPostVerifyInput,
    FraudPreCheckInput,
    IdpDocumentContext,
)
from repody_fraud.api.deps import get_jobs, get_service, get_storage, get_store
from repody_fraud.app.service import FraudService
from repody_fraud.main import create_app
from repody_fraud.settings import get_settings


async def test_standalone_upload_enforces_aggregate_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 1024)

    class NoAnalysisExpected:
        async def submit(self, **kwargs: object) -> None:
            raise AssertionError("Oversized uploads must not run an analysis")

    app.dependency_overrides[get_jobs] = NoAnalysisExpected
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/analyses",
            files=[
                ("files", (f"sample-{index}.pdf", b"x" * 700, "application/pdf"))
                for index in range(2)
            ],
        )
    assert response.status_code == 413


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
    # Draw original amount first, then paint an opaque white rectangle directly over it.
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
    # Slight edit in one corner changes SHA-256 while preserving perceptual hash.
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


class _RecordingExplainer:
    """Test double recording raw hotspot + same-row reference crops sent to Qwen3-VL."""

    def __init__(self) -> None:
        self.calls: list[tuple[bytes, bytes | None, list[str]]] = []

    async def explain_region(
        self,
        image_png: bytes,
        findings: list[FraudFinding],
        *,
        reference_crop_png: bytes | None = None,
    ) -> str | None:
        self.calls.append((image_png, reference_crop_png, [f.code for f in findings]))
        return "Hotspot crop shows altered ink stroke weight compared to adjacent reference."


async def test_standalone_rest_api_analyzes_pdf_json_and_serves_artifacts(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: fraud_store
    app.dependency_overrides[get_storage] = lambda: fraud_storage
    app.dependency_overrides[get_jobs] = lambda: InlineFraudJobs(
        get_service(fraud_store, fraud_storage)
    )

    tampered = make_tampered_incremental_pdf()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        live = await client.get("/v1/healthz/live")
        assert live.status_code == 200

        res = await client.post(
            "/v1/analyses",
            files=[("files", ("tampered.pdf", tampered, "application/pdf"))],
            data={"extracted_data": json.dumps({"iban": "DE00BADIBAN"})},
        )
        body = await read_submitted_report(client, res)
        assert body["risk_score"] >= 85
        assert body["severity"] == "critical"
        assert body["short_circuit_recommended"] is True
        assert body["requires_four_eyes"] is True
        assert body["decision_band"] == "short_circuit_reject"
        assert body["score_breakdown"] is not None
        assert body["score_breakdown"]["hard_floor_applied"] is True
        codes = {f["code"] for f in body["findings"]}
        assert "PDF_REVISION_VISUAL_CHANGE" in codes
        assert "INVALID_IBAN" in codes
        assert len(body["generated_artifacts"]) >= 1
        kinds = {a["kind"] for a in body["generated_artifacts"]}
        assert "page_preview" in kinds
        assert "pdf_revision_diff" in kinds

        art_id = body["generated_artifacts"][0]["artifact_id"]
        art_res = await client.get(f"/v1/analyses/{body['id']}/artifacts/{art_id}")
        assert art_res.status_code == 200
        assert art_res.content.startswith(b"\x89PNG")

        fetched = await client.get(f"/v1/analyses/{body['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["id"] == body["id"]
        assert fetched.json()["score_breakdown"]["final_score"] == body["risk_score"]


async def test_clean_pdf_and_canva_invoice_auto_pass_with_page_preview(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: fraud_store
    app.dependency_overrides[get_storage] = lambda: fraud_storage
    app.dependency_overrides[get_jobs] = lambda: InlineFraudJobs(
        get_service(fraud_store, fraud_storage)
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Clean generic PDF emits page_preview artifact and auto-passes.
        clean_res = await client.post(
            "/v1/analyses",
            files=[("files", ("clean.pdf", make_clean_pdf(), "application/pdf"))],
            data={"document_type": "generic"},
        )
        clean_body = await read_submitted_report(client, clean_res)
        assert clean_body["risk_score"] == 0
        assert clean_body["severity"] == "clean"
        assert clean_body["decision_band"] == "auto_pass"
        assert clean_body["requires_four_eyes"] is False
        assert clean_body["short_circuit_recommended"] is False
        assert clean_body["document_type"] == "generic"
        assert clean_body["score_breakdown"]["decision_band"] == "auto_pass"
        previews = [a for a in clean_body["generated_artifacts"] if a["kind"] == "page_preview"]
        assert len(previews) == 1
        preview_bytes = await client.get(
            f"/v1/analyses/{clean_body['id']}/artifacts/{previews[0]['artifact_id']}"
        )
        assert preview_bytes.status_code == 200
        assert preview_bytes.content.startswith(b"\x89PNG")

        # 2. Legitimate Canva SMB invoice stays contextual and auto-passes.
        canva_res = await client.post(
            "/v1/analyses",
            files=[("files", ("canva_invoice.pdf", _make_canva_invoice_pdf(), "application/pdf"))],
            data={
                "document_type": "invoice",
                "extracted_data": json.dumps(
                    {"subtotal": "100.00", "tax": "20.00", "total": "120.00"}
                ),
            },
        )
        canva_body = await read_submitted_report(client, canva_res)
        assert canva_body["document_type"] == "invoice"
        assert canva_body["decision_band"] == "auto_pass"
        assert canva_body["requires_four_eyes"] is False
        assert canva_body["risk_score"] <= 10


async def test_whiteout_pdf_and_bank_statement_running_balance_short_circuit(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: fraud_store
    app.dependency_overrides[get_storage] = lambda: fraud_storage
    app.dependency_overrides[get_jobs] = lambda: InlineFraudJobs(
        get_service(fraud_store, fraud_storage)
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Whiteout vector mask over PDF text triggers deterministic hard short-circuit.
        whiteout_res = await client.post(
            "/v1/analyses",
            files=[("files", ("whiteout.pdf", _make_whiteout_pdf(), "application/pdf"))],
            data={"document_type": "invoice"},
        )
        wo_body = await read_submitted_report(client, whiteout_res)
        assert wo_body["short_circuit_recommended"] is True
        assert wo_body["decision_band"] == "short_circuit_reject"
        assert wo_body["risk_score"] >= 85
        assert any(f["code"] == "PDF_WHITEOUT_MASK_OVER_TEXT" for f in wo_body["findings"])

        # 2. Bank statement running-balance tampering triggers hard short-circuit & persists breakdown.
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
        bank_res = await client.post(
            "/v1/analyses",
            data={
                "document_type": "bank_statement",
                "extracted_data": json.dumps(bank_payload),
            },
        )
        bank_body = await read_submitted_report(client, bank_res)
        assert bank_body["document_type"] == "bank_statement"
        assert bank_body["decision_band"] == "short_circuit_reject"
        assert bank_body["short_circuit_recommended"] is True
        assert bank_body["score_breakdown"]["hard_floor_applied"] is True
        assert (
            "BANK_RUNNING_BALANCE_IMPOSSIBLE" in bank_body["score_breakdown"]["hard_signal_codes"]
        )

        # Verify list endpoint returns document_type, policy_version, decision_band, score_breakdown.
        listed = (await client.get("/v1/analyses")).json()
        bank_summary = next(item for item in listed["items"] if item["id"] == bank_body["id"])
        assert bank_summary["document_type"] == "bank_statement"
        assert bank_summary["decision_band"] == "short_circuit_reject"
        assert bank_summary["score_breakdown"]["final_score"] == bank_body["risk_score"]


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


async def test_locale_drives_us_dates_and_vat_schedule_in_post_verify_and_standalone(
    fraud_service: FraudService,
    fraud_store: Any,
    fraud_storage: Any,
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

    app = create_app()
    app.dependency_overrides[get_store] = lambda: fraud_store
    app.dependency_overrides[get_storage] = lambda: fraud_storage
    app.dependency_overrides[get_jobs] = lambda: InlineFraudJobs(
        get_service(fraud_store, fraud_storage)
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        bad_locale = await client.post(
            "/v1/analyses",
            data={
                "document_type": "invoice",
                "locale": "not a locale!!!",
                "extracted_data": json.dumps(us_invoice["Invoice"]),
            },
        )
        assert bad_locale.status_code == 422

        accepted = await client.post(
            "/v1/analyses",
            data={
                "document_type": "invoice",
                "locale": "en-US",
                "extracted_data": json.dumps(us_invoice["Invoice"]),
            },
        )
        report = await read_submitted_report(client, accepted)
        assert report["decision_band"] == "auto_pass"
        assert report["score_breakdown"]["document_context"]["invoice"]["locale"] == "en-US"


async def test_pre_check_detects_template_reuse_and_chains_post_verify(
    fraud_service: Any,
    fraud_storage: Any,
) -> None:
    clean_pdf = make_clean_pdf("RECYCLED INVOICE")
    sha = hashlib.sha256(clean_pdf).hexdigest()
    await fraud_storage.put_bytes("cases/c1/doc.pdf", clean_pdf, "application/pdf")
    await fraud_storage.put_bytes("cases/c2/doc.pdf", clean_pdf, "application/pdf")

    art1 = ArtifactRef(
        artifact_id="art-c1",
        module="core",
        kind="source_document",
        storage_key="cases/c1/doc.pdf",
        sha256=sha,
        mime_type="application/pdf",
        byte_size=len(clean_pdf),
    )
    first = await fraud_service.run_pre_check(
        FraudPreCheckInput(case=CaseRef(case_id="case-1", artifacts=[art1]), artifacts=[art1])
    )
    assert first.risk_score == 0
    assert first.short_circuit_recommended is False
    assert any(a.kind == "page_preview" for a in first.generated_artifacts)

    # Submitting the exact same bytes on a different case marks match_type="exact_resubmission".
    art2 = art1.model_copy(update={"artifact_id": "art-c2", "storage_key": "cases/c2/doc.pdf"})
    second = await fraud_service.run_pre_check(
        FraudPreCheckInput(case=CaseRef(case_id="case-2", artifacts=[art2]), artifacts=[art2])
    )
    exact_hits = [f for f in second.findings if f.code == "TEMPLATE_REUSE_DETECTED"]
    assert exact_hits
    assert exact_hits[0].evidence_data is not None
    assert exact_hits[0].evidence_data["match_type"] == "exact_resubmission"
    assert exact_hits[0].signal_class == "contextual"

    # A byte change with a similar layout is contextual, including benign re-exports.
    altered_pdf = _make_altered_template_pdf()
    altered_sha = hashlib.sha256(altered_pdf).hexdigest()
    assert altered_sha != sha
    await fraud_storage.put_bytes("cases/c3/doc.pdf", altered_pdf, "application/pdf")
    art3 = ArtifactRef(
        artifact_id="art-c3",
        module="core",
        kind="source_document",
        storage_key="cases/c3/doc.pdf",
        sha256=altered_sha,
        mime_type="application/pdf",
        byte_size=len(altered_pdf),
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


async def test_cropped_explainer_receives_hotspot_and_reference_crops(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    explainer = _RecordingExplainer()
    service = FraudService(
        store=fraud_store,
        storage=fraud_storage,
        explainer=explainer,
        enable_ocr_diff=False,
    )
    resp = await service.run_standalone_analysis(
        files=[("tampered.pdf", make_tampered_incremental_pdf(), "application/pdf")],
        extracted_data=None,
        account_id="client-bank",
        document_type="invoice",
    )
    assert resp.explanation is not None
    assert "Hotspot crop" in resp.explanation
    assert len(explainer.calls) == 1
    hotspot_png, ref_png, codes = explainer.calls[0]
    assert hotspot_png.startswith(b"\x89PNG")
    assert ref_png is not None
    assert ref_png.startswith(b"\x89PNG")
    assert "PDF_REVISION_VISUAL_CHANGE" in codes


def test_fetch_models_cli_packages_and_verifies_manifest(tmp_path: Path) -> None:
    import importlib.util
    import sys

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "fetch_models.py"
    spec = importlib.util.spec_from_file_location("fetch_models_cli", script_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)

    (tmp_path / "catnet_v2.onnx").write_bytes(b"fake-catnet-onnx-payload")
    (tmp_path / "commfor_model_384.onnx").write_bytes(b"fake-commfor-onnx-payload")

    assert module.main(["catalog"]) == 0
    assert module.main(["package", "--models-dir", str(tmp_path)]) == 0
    manifest_file = tmp_path / "models.manifest.json"
    assert manifest_file.is_file()
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    model_ids = {m["model_id"] for m in data["models"]}
    assert model_ids == {"catnet-v2", "commfor-model-384"}
    assert module.main(["verify", "--manifest", str(manifest_file)]) == 0


def test_alembic_0003_chains_cleanly_from_0002() -> None:
    import importlib.util

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0003_fraud_scoring_and_evidence.py"
    )
    spec = importlib.util.spec_from_file_location("alembic_0003", mig_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0003"
    assert module.down_revision == "0002"
