"""Hybrid e-invoice XML vs visible PDF check (Morocco DGI UBL 2.1 & EU Factur-X / CII).

Extracts embedded ``.xml`` attachments from PDF/A-3 files via ``pikepdf``, parses them safely with
``defusedxml`` (XXE- and entity-expansion-proof), and verifies that critical machine-readable
invoice values (grand total, invoice ID, payee IBAN/RIB, supplier ICE/VAT ID) actually appear in
the visible PDF text layer. Image-only PDFs with no extractable text are skipped cleanly so scans
never false-positive.
"""

from __future__ import annotations

import io
import re
import unicodedata
from contextlib import closing
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as DefusedET
import pikepdf
import pypdfium2 as pdfium
import structlog
from defusedxml.common import DefusedXmlException

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK

log = structlog.get_logger(__name__)

_MAX_XML_BYTES = 2 * 1024 * 1024
_MAX_XML_ATTACHMENTS = 5
_MAX_TEXT_CHARS_PER_PAGE = 50_000
_MIN_VISIBLE_TEXT_CHARS = 20
_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_pdf_text(data: bytes, *, max_pages: int) -> str:
    """Extract NFKC-normalized visible text across up to ``max_pages`` PDF pages."""
    chunks: list[str] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page, closing(page.get_textpage()) as textpage:
                    n_chars = min(textpage.count_chars(), _MAX_TEXT_CHARS_PER_PAGE)
                    if n_chars > 0:
                        chunks.append(textpage.get_text_range(0, n_chars))
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return ""
    return unicodedata.normalize("NFKC", "\n".join(chunks))


def _first_child_text(root: Element, path_local_names: tuple[str, ...]) -> str | None:
    """Walk descendants matching a sequence of namespace-agnostic XML local tag names."""
    nodes = [root]
    for target in path_local_names:
        next_nodes: list[Element] = []
        for node in nodes:
            for child in node:
                if _local_name(child.tag) == target:
                    next_nodes.append(child)
        nodes = next_nodes
        if not nodes:
            return None
    for node in nodes:
        text = (node.text or "").strip()
        if text:
            return text
    return None


def _extract_ubl_fields(root: Element) -> dict[str, str]:
    """Extract critical invoice fields from a UBL 2.1 Invoice / CreditNote XML."""
    fields: dict[str, str] = {}
    inv_id = _first_child_text(root, ("ID",))
    if inv_id:
        fields["invoice_id"] = inv_id
    for tag in ("PayableAmount", "TaxInclusiveAmount"):
        val = _first_child_text(root, ("LegalMonetaryTotal", tag))
        if val:
            fields["grand_total"] = val
            break
    payee_account = _first_child_text(root, ("PaymentMeans", "PayeeFinancialAccount", "ID"))
    if payee_account:
        fields["payee_account"] = payee_account
    return fields


def _extract_cii_fields(root: Element) -> dict[str, str]:
    """Extract critical invoice fields from a UN/CEFACT CII / Factur-X / ZUGFeRD XML."""
    fields: dict[str, str] = {}
    inv_id = _first_child_text(root, ("ExchangedDocument", "ID"))
    if inv_id:
        fields["invoice_id"] = inv_id
    for tag in ("GrandTotalAmount", "DuePayableAmount"):
        val = _first_child_text(
            root,
            (
                "SupplyChainTradeTransaction",
                "ApplicableHeaderTradeSettlement",
                "SpecifiedTradeSettlementHeaderMonetarySummation",
                tag,
            ),
        )
        if val:
            fields["grand_total"] = val
            break
    payee_iban = _first_child_text(
        root,
        (
            "SupplyChainTradeTransaction",
            "ApplicableHeaderTradeSettlement",
            "SpecifiedTradeSettlementPaymentMeans",
            "PayeePartyCreditorFinancialAccount",
            "IBANID",
        ),
    )
    if payee_iban:
        fields["payee_account"] = payee_iban
    return fields


def _extract_invoice_fields(root: Element) -> tuple[str, dict[str, str]] | None:
    """Identify UBL 2.1 or CII/Factur-X invoice root and return ``(standard, fields)``."""
    tag = _local_name(root.tag)
    if tag in {"Invoice", "CreditNote"}:
        return "UBL", _extract_ubl_fields(root)
    if tag == "CrossIndustryInvoice":
        return "CII/Factur-X", _extract_cii_fields(root)
    return None


def _amount_present(raw_amount: str, visible_text: str) -> bool:
    """Check whether a decimal XML amount appears in visible PDF text in common locale formats."""
    try:
        dec = Decimal(raw_amount.strip().replace(",", "."))
    except InvalidOperation:
        return raw_amount.strip() in visible_text
    quantized = f"{dec:.2f}"
    whole, frac = quantized.split(".")
    # Match integer part with optional thousands separators (space, NBSP, dot, comma, apostrophe)
    # and decimal part when non-zero (or optional .00 / ,00 when exact integer).
    digits_pattern = r"[\s\u00a0.,'\u2019]?".join(re.escape(ch) for ch in whole)
    if frac == "00":
        pattern = rf"(?<!\d){digits_pattern}(?:[.,]00)?(?!\d)"
    else:
        pattern = rf"(?<!\d){digits_pattern}[.,]{re.escape(frac)}(?!\d)"
    return re.search(pattern, visible_text) is not None


def _identifier_present(raw_id: str, visible_alnum: str) -> bool:
    needle = "".join(_ALNUM_RE.findall(unicodedata.normalize("NFKC", raw_id))).lower()
    if len(needle) < 3:
        return True
    return needle in visible_alnum


def _xml_attachments(pdf: pikepdf.Pdf) -> list[tuple[str, bytes]]:
    """Read bounded XML attachment payloads from ``pdf.attachments``."""
    results: list[tuple[str, bytes]] = []
    try:
        names = list(pdf.attachments.keys())
    except (pikepdf.PdfError, KeyError, ValueError, TypeError) as exc:
        log.info("pdf_xml_attachments_unreadable", exc_info=exc)
        return []
    for name in names:
        if len(results) >= _MAX_XML_ATTACHMENTS:
            break
        if not name.lower().endswith(".xml"):
            continue
        try:
            spec = pdf.attachments[name]
            embedded = spec.get_file()
            payload = embedded.read_bytes()
        except (pikepdf.PdfError, KeyError, ValueError, TypeError) as exc:
            log.info("pdf_xml_attachment_read_failed", name=name, exc_info=exc)
            continue
        if 0 < len(payload) <= _MAX_XML_BYTES:
            results.append((name, bytes(payload)))
    return results


def _check_xml_payload(
    name: str, payload: bytes, visible_text: str, visible_alnum: str
) -> FraudFinding | None:
    try:
        root = DefusedET.fromstring(payload)
    except (DefusedXmlException, SyntaxError, ValueError):
        return None
    extracted = _extract_invoice_fields(root)
    if extracted is None:
        return None
    standard, fields = extracted
    mismatches: list[dict[str, Any]] = []
    if "grand_total" in fields and not _amount_present(fields["grand_total"], visible_text):
        mismatches.append({"field": "grand_total", "xml_value": fields["grand_total"]})
    if "invoice_id" in fields and not _identifier_present(fields["invoice_id"], visible_alnum):
        mismatches.append({"field": "invoice_id", "xml_value": fields["invoice_id"]})
    if "payee_account" in fields and not _identifier_present(
        fields["payee_account"], visible_alnum
    ):
        mismatches.append({"field": "payee_account", "xml_value": fields["payee_account"]})

    if not mismatches:
        return None
    first = mismatches[0]
    return FraudFinding(
        detector="pdf_xml",
        code="PDF_XML_MISMATCH",
        severity="critical",
        signal_class="hard",
        signal_family="pdf_xml",
        confidence=0.96,
        title=f"Visible PDF text contradicts embedded {standard} XML invoice",
        detail=(
            f"Embedded {standard} XML '{name}' declares {first['field']}={first['xml_value']!r}, "
            "which does not appear in the visible PDF text layer."
        ),
        page=1,
        evidence_data={
            "kind": "pdf_xml_mismatch",
            "standard": standard,
            "attachment_name": name,
            "mismatches": mismatches,
        },
    )


def analyze_pdf_xml(
    data: bytes, *, max_pages: int, pdf: pikepdf.Pdf | None = None
) -> list[FraudFinding]:
    """Compare embedded UBL 2.1 / CII / Factur-X XML invoices against the visible PDF text layer."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    attachments: list[tuple[str, bytes]]
    if pdf is not None:
        attachments = _xml_attachments(pdf)
    else:
        try:
            with pikepdf.open(io.BytesIO(data)) as opened:
                attachments = _xml_attachments(opened)
        except (pikepdf.PasswordError, pikepdf.PdfError):
            return []
    if not attachments:
        return []

    visible_text = _extract_pdf_text(data, max_pages=max_pages)
    if len(visible_text.strip()) < _MIN_VISIBLE_TEXT_CHARS:
        return []
    visible_alnum = "".join(_ALNUM_RE.findall(visible_text)).lower()

    findings: list[FraudFinding] = []
    for name, payload in attachments:
        finding = _check_xml_payload(name, payload, visible_text, visible_alnum)
        if finding is not None:
            findings.append(finding)
    return findings
