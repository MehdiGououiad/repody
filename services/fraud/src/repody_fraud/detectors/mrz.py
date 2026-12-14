"""Pure-Python ICAO Doc 9303 MRZ check-digit verification (Moroccan CNIE TD1 & Passport TD3).

Verifies mathematical 7-3-1 check digits on Machine Readable Zone blocks extracted from PDF text
layers (no external GPL/AGPL MRZ libraries). Only emits ``MRZ_CHECKSUM_INVALID`` when an explicit
TD1 (3x30) or TD3 (2x44) MRZ structure is present and at least one check digit fails.
"""

from __future__ import annotations

import re
import unicodedata
from contextlib import closing
from typing import Any

import pypdfium2 as pdfium

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK

_WEIGHTS = (7, 3, 1)
_TD1_LINE1_RE = re.compile(r"^[IAC][A-Z0-9<][A-Z<]{3}[A-Z0-9<]{25}$", re.ASCII)
_TD1_LINE2_RE = re.compile(r"^[\d<]{6}\d[MFX<][\d<]{6}\d[A-Z<]{3}[A-Z0-9<]{11}\d$", re.ASCII)
_TD1_LINE3_RE = re.compile(r"^[A-Z<]{30}$", re.ASCII)
_TD3_LINE1_RE = re.compile(r"^P[A-Z0-9<][A-Z<]{3}[A-Z<]{39}$", re.ASCII)
_TD3_LINE2_RE = re.compile(
    r"^[A-Z0-9<]{9}\d[A-Z<]{3}[\d<]{6}\d[MFX<][\d<]{6}\d[A-Z0-9<]{14}[\d<]\d$", re.ASCII
)
_MAX_TEXT_CHARS_PER_PAGE = 50_000


def mrz_check_digit(field: str) -> int:
    """Compute the ICAO Doc 9303 weighted (7, 3, 1) modulo-10 check digit."""
    total = 0
    for idx, ch in enumerate(field):
        if "0" <= ch <= "9":
            val = ord(ch) - ord("0")
        elif "A" <= ch <= "Z":
            val = ord(ch) - ord("A") + 10
        else:
            val = 0
        total += val * _WEIGHTS[idx % 3]
    return total % 10


def validate_td1_mrz(line1: str, line2: str, line3: str) -> list[str]:
    """Return names of failing ICAO TD1 (3x30, e.g. Moroccan CNIE) check digits."""
    if not (
        _TD1_LINE1_RE.match(line1) and _TD1_LINE2_RE.match(line2) and _TD1_LINE3_RE.match(line3)
    ):
        return []
    failures: list[str] = []
    if str(mrz_check_digit(line1[5:14])) != line1[14]:
        failures.append("document_number")
    if str(mrz_check_digit(line2[0:6])) != line2[6]:
        failures.append("birth_date")
    if str(mrz_check_digit(line2[8:14])) != line2[14]:
        failures.append("expiry_date")
    composite = line1[5:30] + line2[0:7] + line2[8:15] + line2[18:29]
    if str(mrz_check_digit(composite)) != line2[29]:
        failures.append("composite")
    return failures


def validate_td3_mrz(line1: str, line2: str) -> list[str]:
    """Return names of failing ICAO TD3 (2x44, e.g. Moroccan biometric passport) check digits."""
    if not (_TD3_LINE1_RE.match(line1) and _TD3_LINE2_RE.match(line2)):
        return []
    failures: list[str] = []
    if str(mrz_check_digit(line2[0:9])) != line2[9]:
        failures.append("passport_number")
    if str(mrz_check_digit(line2[13:19])) != line2[19]:
        failures.append("birth_date")
    if str(mrz_check_digit(line2[21:27])) != line2[27]:
        failures.append("expiry_date")
    if line2[42] != "<" and str(mrz_check_digit(line2[28:42])) != line2[42]:
        failures.append("personal_number")
    composite = line2[0:10] + line2[13:20] + line2[21:43]
    if str(mrz_check_digit(composite)) != line2[43]:
        failures.append("composite")
    return failures


def _mrz_lines_from_text(text: str) -> list[str]:
    cleaned = unicodedata.normalize("NFKC", text)
    return [
        re.sub(r"\s+", "", line).upper()
        for line in cleaned.splitlines()
        if "<<" in line or "<" in line
    ]


def _scan_page_mrz(text: str, page_number: int) -> list[FraudFinding]:
    lines = _mrz_lines_from_text(text)
    findings: list[FraudFinding] = []
    for idx in range(len(lines)):
        if (
            idx + 2 < len(lines)
            and len(lines[idx]) == 30
            and len(lines[idx + 1]) == 30
            and len(lines[idx + 2]) == 30
        ):
            failed = validate_td1_mrz(lines[idx], lines[idx + 1], lines[idx + 2])
            if failed:
                findings.append(_mrz_finding("TD1", page_number, failed))
        if idx + 1 < len(lines) and len(lines[idx]) == 44 and len(lines[idx + 1]) == 44:
            failed = validate_td3_mrz(lines[idx], lines[idx + 1])
            if failed:
                findings.append(_mrz_finding("TD3", page_number, failed))
    return findings


def _mrz_finding(mrz_format: str, page_number: int, failed_fields: list[str]) -> FraudFinding:
    data: dict[str, Any] = {
        "kind": "mrz_checksum_invalid",
        "format": mrz_format,
        "failed_fields": failed_fields,
    }
    return FraudFinding(
        detector="mrz",
        code="MRZ_CHECKSUM_INVALID",
        severity="high",
        signal_class="hard",
        signal_family="mrz",
        confidence=0.97,
        title=f"ICAO {mrz_format} MRZ check digit failed",
        detail=(
            f"Page {page_number}: Machine Readable Zone ({mrz_format}) failed mathematical check "
            f"digit(s) for {', '.join(failed_fields)}."
        ),
        page=page_number,
        evidence_data=data,
    )


def analyze_pdf_mrz(data: bytes, *, max_pages: int) -> list[FraudFinding]:
    """Verify ICAO Doc 9303 MRZ check digits when an MRZ block appears in PDF text."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    findings: list[FraudFinding] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page, closing(page.get_textpage()) as textpage:
                    n_chars = min(textpage.count_chars(), _MAX_TEXT_CHARS_PER_PAGE)
                    if n_chars <= 0:
                        continue
                    text = textpage.get_text_range(0, n_chars)
                    if "<" not in text:
                        continue
                    findings.extend(_scan_page_mrz(text, index + 1))
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return []
    return findings
