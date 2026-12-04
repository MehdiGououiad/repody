"""The three file checks: genuine documents stay quiet, edits and broken signatures are found."""

import io
from pathlib import Path

import pikepdf
import pytest
from conftest import append_text, sign, signing_cert, tampered_pdf, text_pdf

from repody_fraud.app.scoring import REVIEW_CODES, score_findings
from repody_fraud.detectors import pdf_signatures
from repody_fraud.detectors.document import extract_pdf_revision_ends
from repody_fraud.detectors.pdf_metadata import analyze_pdf_metadata
from repody_fraud.detectors.pdf_revisions import analyze_pdf_revisions
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures


def _all_checks(data: bytes) -> list[str]:
    ends = extract_pdf_revision_ends(data)
    findings = [
        *analyze_pdf_signatures(data),
        *analyze_pdf_revisions(data, ends, max_pages=10),
        *analyze_pdf_metadata(data),
    ]
    return [f.code for f in findings]


# Genuine documents: nothing, or context only.


def test_a_plain_pdf_has_no_findings() -> None:
    assert _all_checks(text_pdf()) == []


def test_a_linearized_pdf_is_one_version() -> None:
    data = text_pdf(linearize=True)
    assert data.count(b"%%EOF") == 2
    assert len(extract_pdf_revision_ends(data)) == 1
    assert _all_checks(data) == []


def test_docinfo_without_timezone_and_xmp_with_one_is_not_a_finding() -> None:
    data = text_pdf(
        producer="iText 7.2.5 (AGPL-version)",
        docinfo={"/CreationDate": "D:20261201093000", "/ModDate": "D:20261201093000"},
        xmp={"xmp:CreateDate": "2026-12-01T09:30:00+01:00"},
    )
    assert _all_checks(data) == []


def test_a_signed_pdf_needs_no_review(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    codes = _all_checks(sign(text_pdf(), cert, key))
    assert not REVIEW_CODES & set(codes)
    assert "PDF_INCREMENTAL_UPDATES" in codes  # the signature's own save, shown as context


def test_an_editor_producer_is_context_only() -> None:
    findings = analyze_pdf_metadata(text_pdf(producer="iLovePDF"))
    assert [(f.code, f.signal_class) for f in findings] == [("PDF_EDITOR_PRODUCER", "contextual")]


def test_a_huge_xmp_packet_is_not_read() -> None:
    pdf = pikepdf.open(io.BytesIO(text_pdf()))
    pdf.Root.Metadata = pdf.make_stream(b"<x:xmpmeta>" + b" " * 2_000_000 + b"</x:xmpmeta>")
    out = io.BytesIO()
    pdf.save(out)
    assert analyze_pdf_metadata(out.getvalue()) == []


# Tampering: review.


def test_a_total_changed_in_a_later_save_needs_review() -> None:
    data = tampered_pdf()
    findings = analyze_pdf_revisions(data, extract_pdf_revision_ends(data), max_pages=10)
    assert [f.code for f in findings] == ["PDF_REVISION_AMOUNT_ALTERED"]
    assert findings[0].code in REVIEW_CODES
    assert findings[0].evidence_data is not None
    diffs = findings[0].evidence_data["text_diffs"]
    assert any("9999.00" in d["after"] for d in diffs)


def test_text_added_without_amounts_is_a_text_change() -> None:
    data = append_text(text_pdf(), b"BT /F1 12 Tf 72 600 Td (PAID) Tj ET")
    codes = [
        f.code for f in analyze_pdf_revisions(data, extract_pdf_revision_ends(data), max_pages=10)
    ]
    assert codes == ["PDF_REVISION_TEXT_ALTERED"]


def test_signatures_trusted_untrusted_and_broken(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    signed = sign(text_pdf(), cert, key)
    assert [f.code for f in analyze_pdf_signatures(signed)] == ["PDF_SIG_UNTRUSTED_CA"]
    assert analyze_pdf_signatures(signed, trust_store_pem_path=str(cert)) == []
    broken = signed.replace(b"120.00", b"920.00", 1)
    assert "PDF_SIG_INVALID" in {f.code for f in analyze_pdf_signatures(broken)}


def test_unavailable_signature_verification_requires_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = signing_cert(tmp_path)
    signed = sign(text_pdf(), cert, key)

    def unavailable(*_args: object, **_kwargs: object) -> None:
        raise ValueError("Verification unavailable")

    monkeypatch.setattr(pdf_signatures, "validate_pdf_signature", unavailable)
    findings = analyze_pdf_signatures(signed)
    assert [f.code for f in findings] == ["PDF_SIG_UNVERIFIED"]
    assert score_findings(findings, document_type="generic")[2] is True


def test_an_edit_after_signing_needs_review(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    edited = append_text(sign(text_pdf(), cert, key), b"BT /F1 12 Tf 160 720 Td (9999.00) Tj ET")
    codes = set(_all_checks(edited))
    assert codes & REVIEW_CODES


@pytest.mark.parametrize("marker", [b"%%EOF", b"%%EOF\n%%EOF"])
def test_eof_inside_a_stream_is_not_a_revision(marker: bytes) -> None:
    data = text_pdf(b"BT /F1 12 Tf 72 720 Td (" + marker.replace(b"\n", b" ") + b") Tj ET")
    assert len(extract_pdf_revision_ends(data)) == 1
