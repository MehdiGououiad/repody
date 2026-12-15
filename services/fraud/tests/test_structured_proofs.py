"""Tests for structured proofs: UBL/Factur-X XML, Moroccan/payment QR codes, ICAO MRZ, and C2PA."""

from __future__ import annotations

import io
import json
from typing import Any

import pikepdf
import pytest
import zxingcpp
from conftest import text_pdf
from PIL import Image

from repody_fraud.app.scoring import (
    CONTRADICTION_CODES,
    INTEGRITY_CODES,
    REVIEW_CODES,
    score_findings,
)
from repody_fraud.detectors import c2pa_check
from repody_fraud.detectors.barcodes import analyze_image_barcodes, analyze_pdf_barcodes
from repody_fraud.detectors.c2pa_check import analyze_c2pa
from repody_fraud.detectors.mrz import analyze_pdf_mrz, mrz_check_digit
from repody_fraud.detectors.pdf_xml import analyze_pdf_xml


def _pdf_with_xml_attachment(visible_lines: str, xml_name: str, xml_bytes: bytes) -> bytes:
    base = text_pdf(f"BT /F1 12 Tf 72 720 Td ({visible_lines}) Tj ET".encode())
    with pikepdf.open(io.BytesIO(base)) as pdf:
        spec = pikepdf.AttachedFileSpec(pdf, xml_bytes, mime_type="text/xml")
        pdf.attachments[xml_name] = spec
        out = io.BytesIO()
        pdf.save(out, deterministic_id=True)
        return out.getvalue()


def _qr_image(payload: str) -> Image.Image:
    bc = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
    qr = Image.fromarray(bc.to_image(scale=4)).convert("RGB")
    canvas = Image.new("RGB", (qr.width + 40, qr.height + 40), (255, 255, 255))
    canvas.paste(qr, (20, 20))
    return canvas


def _pdf_with_qr_and_text(qr_payload: str, visible_text: str) -> bytes:
    qr = _qr_image(qr_payload)
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
        )
    )
    img_stream = pdf.make_stream(qr.tobytes())
    img_stream.Type = pikepdf.Name.XObject
    img_stream.Subtype = pikepdf.Name.Image
    img_stream.Width = qr.width
    img_stream.Height = qr.height
    img_stream.ColorSpace = pikepdf.Name.DeviceRGB
    img_stream.BitsPerComponent = 8
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        XObject=pikepdf.Dictionary(Qr1=pdf.make_indirect(img_stream)),
    )
    page.Contents = pdf.make_stream(
        f"BT /F1 12 Tf 72 720 Td ({visible_text}) Tj ET\n"
        f"q 160 0 0 160 72 480 cm /Qr1 Do Q\n".encode()
    )
    out = io.BytesIO()
    pdf.save(out, deterministic_id=True)
    return out.getvalue()


# --- Embedded UBL 2.1 (Morocco DGI) & Factur-X / CII XML ---


def test_ubl_invoice_xml_matching_passes_and_altered_total_or_rib_is_caught() -> None:
    ubl = b"""<?xml version="1.0" encoding="UTF-8"?>
    <Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
             xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
             xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
      <cbc:ID>FAC-2026-0042</cbc:ID>
      <cac:PaymentMeans>
        <cac:PayeeFinancialAccount>
          <cbc:ID>007780000123456789012388</cbc:ID>
        </cac:PayeeFinancialAccount>
      </cac:PaymentMeans>
      <cac:LegalMonetaryTotal>
        <cbc:PayableAmount currencyID="MAD">1200.50</cbc:PayableAmount>
      </cac:LegalMonetaryTotal>
    </Invoice>"""

    matching = _pdf_with_xml_attachment(
        "Facture FAC-2026-0042 Total TTC 1 200,50 MAD RIB 007 780 0001234567890123 88",
        "invoice.xml",
        ubl,
    )
    assert analyze_pdf_xml(matching, max_pages=5) == []

    tampered_total = _pdf_with_xml_attachment(
        "Facture FAC-2026-0042 Total TTC 9 200,50 MAD RIB 007 780 0001234567890123 88",
        "invoice.xml",
        ubl,
    )
    findings = analyze_pdf_xml(tampered_total, max_pages=5)
    assert [f.code for f in findings] == ["PDF_XML_MISMATCH"]
    assert "PDF_XML_MISMATCH" in CONTRADICTION_CODES
    assert findings[0].evidence_data is not None
    assert findings[0].evidence_data["mismatches"][0]["field"] == "grand_total"

    # XXE / entity expansion XML is safely rejected without crashing.
    xxe = b"""<?xml version="1.0"?>
    <!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
    <Invoice><ID>&xxe;</ID></Invoice>"""
    xxe_pdf = _pdf_with_xml_attachment("Invoice FAC-1 Total 100.00", "factur-x.xml", xxe)
    assert analyze_pdf_xml(xxe_pdf, max_pages=5) == []


def test_cii_facturx_xml_mismatch_is_caught() -> None:
    cii = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rsm:CrossIndustryInvoice
        xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
        xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100">
      <rsm:ExchangedDocument><ram:ID>INV-99</ram:ID></rsm:ExchangedDocument>
      <rsm:SupplyChainTradeTransaction>
        <ram:ApplicableHeaderTradeSettlement>
          <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
            <ram:GrandTotalAmount>450.00</ram:GrandTotalAmount>
          </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
        </ram:ApplicableHeaderTradeSettlement>
      </rsm:SupplyChainTradeTransaction>
    </rsm:CrossIndustryInvoice>"""
    tampered = _pdf_with_xml_attachment(
        "Invoice INV-99 Grand Total 950.00 EUR", "factur-x.xml", cii
    )
    findings = analyze_pdf_xml(tampered, max_pages=5)
    assert [f.code for f in findings] == ["PDF_XML_MISMATCH"]


# --- Moroccan Official Portal QRs & Payment QRs (zxing-cpp) ---


def test_moroccan_official_qr_passes_while_spoofed_domain_and_ice_mismatch_are_caught() -> None:
    # Genuine official DGI URL with matching ICE passes cleanly.
    genuine_pdf = _pdf_with_qr_and_text(
        "https://attestation.tax.gov.ma/verify?ice=001526789000018",
        "Attestation Fiscale DGI ICE 001526789000018",
    )
    assert analyze_pdf_barcodes(genuine_pdf, max_pages=5) == []

    # Spoofed lookalike domain pretending to be DGI / CNSS is caught on PDFs and images.
    spoofed_pdf = _pdf_with_qr_and_text(
        "https://dgi-attestation-ma.com/verify?ref=123",
        "Attestation Fiscale DGI Reference 123",
    )
    spoof_findings = analyze_pdf_barcodes(spoofed_pdf, max_pages=5)
    assert [f.code for f in spoof_findings] == ["BARCODE_SPOOFED_OFFICIAL_DOMAIN"]
    assert spoof_findings[0].bbox is not None
    assert "BARCODE_SPOOFED_OFFICIAL_DOMAIN" in REVIEW_CODES

    buf = io.BytesIO()
    _qr_image("https://cnss-verify-portal.net/attestation/42").save(buf, format="PNG")
    img_findings = analyze_image_barcodes(buf.getvalue())
    assert [f.code for f in img_findings] == ["BARCODE_SPOOFED_OFFICIAL_DOMAIN"]

    # Official URL whose embedded ICE contradicts the visible PDF text is caught.
    mismatched_ice = _pdf_with_qr_and_text(
        "https://attestation.tax.gov.ma/verify?ice=001526789000018",
        "Attestation Fiscale DGI ICE 009999999000011",
    )
    mismatch_findings = analyze_pdf_barcodes(mismatched_ice, max_pages=5)
    assert [f.code for f in mismatch_findings] == ["BARCODE_DATA_MISMATCH"]
    assert "BARCODE_DATA_MISMATCH" in REVIEW_CODES


def test_sepa_payment_qr_iban_mismatch_is_caught() -> None:
    epc = "\n".join(
        [
            "BCD",
            "002",
            "1",
            "SCT",
            "BNPAFRPP",
            "ACME SARL",
            "FR7630006000011234567890189",
            "EUR1200.00",
            "",
            "INV-42",
        ]
    )
    swapped_iban_pdf = _pdf_with_qr_and_text(
        epc,
        "Facture INV-42 IBAN FR7611112222333344445555666 Total 1200.00 EUR",
    )
    findings = analyze_pdf_barcodes(swapped_iban_pdf, max_pages=5)
    assert [f.code for f in findings] == ["BARCODE_DATA_MISMATCH"]


# --- Pure-Python ICAO Doc 9303 MRZ (Moroccan CNIE TD1 & Passport TD3) ---


def _build_valid_td1() -> tuple[str, str, str]:
    doc_num = "AB123456<"
    doc_cd = str(mrz_check_digit(doc_num))
    line1 = f"I<MAR{doc_num}{doc_cd}<<<<<<<<<<<<<<<"
    dob = "900512"
    dob_cd = str(mrz_check_digit(dob))
    exp = "300512"
    exp_cd = str(mrz_check_digit(exp))
    opt2 = "<<<<<<<<<<<"
    composite = line1[5:30] + dob + dob_cd + exp + exp_cd + opt2
    comp_cd = str(mrz_check_digit(composite))
    line2 = f"{dob}{dob_cd}M{exp}{exp_cd}MAR{opt2}{comp_cd}"
    line3 = "BENALI<<MEHDI<<<<<<<<<<<<<<<<<"
    return line1, line2, line3


def test_moroccan_cnie_td1_mrz_passes_when_valid_and_flags_tampered_digit() -> None:
    l1, l2, l3 = _build_valid_td1()
    valid_pdf = text_pdf(
        f"BT /F1 10 Tf 50 720 Td ({l1}) Tj 0 -14 Td ({l2}) Tj 0 -14 Td ({l3}) Tj ET".encode()
    )
    assert analyze_pdf_mrz(valid_pdf, max_pages=5) == []

    # Alter birth year 90 -> 85 without recomputing check digits.
    bad_l2 = "85" + l2[2:]
    tampered_pdf = text_pdf(
        f"BT /F1 10 Tf 50 720 Td ({l1}) Tj 0 -14 Td ({bad_l2}) Tj 0 -14 Td ({l3}) Tj ET".encode()
    )
    findings = analyze_pdf_mrz(tampered_pdf, max_pages=5)
    assert [f.code for f in findings] == ["MRZ_CHECKSUM_INVALID"]
    assert "MRZ_CHECKSUM_INVALID" in REVIEW_CODES


# --- Offline C2PA Content Credentials (c2pa-python 0.39+) ---


def test_c2pa_missing_manifest_is_neutral_and_integrity_or_ai_manifest_is_classified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Plain JPEG and PDF without C2PA manifests return zero findings.
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (240, 240, 240)).save(buf, format="JPEG")
    assert analyze_c2pa(buf.getvalue()) == []
    assert analyze_c2pa(text_pdf()) == []

    class _FakeReader:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def __enter__(self) -> _FakeReader:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def json(self) -> str:
            return json.dumps(self._payload)

    # Tampered asset hash -> hard C2PA_INTEGRITY_INVALID.
    invalid_store = {
        "validation_state": "Invalid",
        "validation_status": [{"code": "assertion.dataHash.mismatch"}],
    }
    monkeypatch.setattr(c2pa_check.c2pa, "Reader", lambda *_a, **_kw: _FakeReader(invalid_store))
    bad_findings = analyze_c2pa(buf.getvalue())
    assert [f.code for f in bad_findings] == ["C2PA_INTEGRITY_INVALID"]
    assert "C2PA_INTEGRITY_INVALID" in INTEGRITY_CODES

    # A valid AI disclosure goes to review.
    ai_store = {
        "validation_state": "Valid",
        "active_manifest": "urn:uuid:test",
        "manifests": {
            "urn:uuid:test": {
                "claim_generator": "ExampleAI/1.0",
                "assertions": [
                    {
                        "label": "c2pa.actions",
                        "data": {
                            "actions": [
                                {
                                    "action": "c2pa.created",
                                    "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia",
                                }
                            ]
                        },
                    }
                ],
            }
        },
    }
    monkeypatch.setattr(c2pa_check.c2pa, "Reader", lambda *_a, **_kw: _FakeReader(ai_store))
    ai_findings = analyze_c2pa(buf.getvalue())
    assert [f.code for f in ai_findings] == ["C2PA_AI_GENERATED_DISCLOSED"]
    assert score_findings(ai_findings) == (60, "high", ["C2PA_AI_GENERATED_DISCLOSED"])

    # Edited with AI in part: a lower severity, still a review.
    action = ai_store["manifests"]["urn:uuid:test"]["assertions"][0]["data"]["actions"][0]
    action["digitalSourceType"] = action["digitalSourceType"].replace(
        "trainedAlgorithmicMedia", "compositeWithTrainedAlgorithmicMedia"
    )
    assert score_findings(analyze_c2pa(buf.getvalue())) == (
        30,
        "medium",
        ["C2PA_AI_GENERATED_DISCLOSED"],
    )


def test_an_ai_image_saved_again_by_an_editor_still_goes_to_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_type = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
    created = {"label": "c2pa.actions", "data": {"actions": [{"digitalSourceType": source_type}]}}
    store = {
        "validation_state": "Valid",
        "active_manifest": "edited",
        "manifests": {
            "edited": {"claim_generator": "Editor/1.0", "assertions": []},
            "original": {"claim_generator": "Generator/1.0", "assertions": [created]},
        },
    }
    assert [(f.severity, f.evidence_data) for f in c2pa_check._classify_c2pa_store(store)] == [
        ("high", {"kind": "c2pa_ai_disclosed", "claim_generator": "Generator/1.0"})
    ]
