"""Offline 2D barcode forensics via ``zxing-cpp`` (Moroccan portals, payment QRs, references).

100% offline — never fetches any URL embedded inside a barcode or QR code.
- ``BARCODE_SPOOFED_OFFICIAL_DOMAIN``: a QR/barcode URL impersonates an official Moroccan
  verification portal (DGI, CNSS, OMPIC, Wraqi, Mahakim, Barid eSign) on a non-official domain.
- ``BARCODE_DATA_MISMATCH``: structured payment QR (SEPA EPC, Swiss QR-Bill) or embedded ICE/IF
  query parameter contradicts the visible PDF text layer.
"""

from __future__ import annotations

import io
import math
import re
import unicodedata
from contextlib import closing
from typing import Any
from urllib.parse import parse_qs, urlparse

import pypdfium2 as pdfium
import zxingcpp
from PIL import Image, ImageOps

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK, BBox

_BARCODE_FORMATS = zxingcpp.BarcodeFormats(
    [
        zxingcpp.BarcodeFormat.QRCode,
        zxingcpp.BarcodeFormat.DataMatrix,
        zxingcpp.BarcodeFormat.PDF417,
    ]
)
_MAX_BARCODE_PAGES = 5
_BARCODE_DPI = 150
_BARCODE_MAX_PIXELS = 2_500_000
_MAX_TEXT_CHARS_PER_PAGE = 50_000
_MIN_VISIBLE_TEXT_CHARS = 20
_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")

# Official Moroccan verification portals: (keyword markers in hostname, allowed domain suffixes).
_MOROCCAN_PORTAL_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("tax-gov", "taxgov", "dgi-", "dgi.", "simpl-tax", "attestation-fiscale"),
        ("tax.gov.ma",),
    ),
    (("cnss", "macnss", "damancom"), ("cnss.ma", "macnss.ma", "damancom.ma")),
    (("ompic", "directinfo"), ("ompic.ma", "directinfo.ma")),
    (("wraqi",), ("wraqi.ma",)),
    (("mahakim",), ("mahakim.ma",)),
    (("baridesign",), ("baridesign.ma", "barid.ma")),
    (("identitenumerique",), ("identitenumerique.ma", "dgsn.gov.ma")),
)


def _host_matches_suffix(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith(f".{suffix}")


def _check_spoofed_moroccan_domain(url_text: str) -> tuple[str, tuple[str, ...]] | None:
    """Return ``(hostname, expected_domains)`` if a URL impersonates an official Moroccan portal."""
    parsed = urlparse(url_text.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower().rstrip(".")
    for keywords, allowed_domains in _MOROCCAN_PORTAL_RULES:
        if any(kw in host for kw in keywords):
            if any(_host_matches_suffix(host, domain) for domain in allowed_domains):
                return None
            return host, allowed_domains
    return None


def _parse_payment_qr(payload: str) -> list[tuple[str, str]]:
    """Extract ``(field_name, value)`` pairs from SEPA EPC QR or Swiss QR-Bill payloads."""
    lines = [line.strip() for line in payload.replace("\r\n", "\n").split("\n")]
    if len(lines) >= 10 and lines[0] == "BCD" and lines[1] in {"001", "002"}:
        pairs: list[tuple[str, str]] = []
        if lines[6]:
            pairs.append(("iban", lines[6]))
        if lines[7].startswith("EUR") and len(lines[7]) > 3:
            pairs.append(("amount", lines[7][3:]))
        return pairs
    if len(lines) >= 20 and lines[0] == "SPC" and lines[1] == "0200":
        pairs = []
        if lines[3]:
            pairs.append(("iban", lines[3]))
        if lines[18]:
            pairs.append(("amount", lines[18]))
        return pairs
    return []


def _parse_official_url_identifiers(url_text: str) -> list[tuple[str, str]]:
    """Extract explicit 15-digit ICE query parameter from an official verification URL."""
    parsed = urlparse(url_text.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return []
    params = parse_qs(parsed.query)
    pairs: list[tuple[str, str]] = []
    for key, values in params.items():
        if key.lower() == "ice" and values:
            digits = "".join(ch for ch in values[0] if ch.isdigit())
            if len(digits) == 15:
                pairs.append(("ice", digits))
    return pairs


def _barcode_bbox(position: Any, width: int, height: int) -> BBox | None:
    if width <= 0 or height <= 0:
        return None
    xs = [
        position.top_left.x,
        position.top_right.x,
        position.bottom_right.x,
        position.bottom_left.x,
    ]
    ys = [
        position.top_left.y,
        position.top_right.y,
        position.bottom_right.y,
        position.bottom_left.y,
    ]
    return (
        round(max(0.0, min(1.0, min(xs) / width)), 4),
        round(max(0.0, min(1.0, min(ys) / height)), 4),
        round(max(0.0, min(1.0, max(xs) / width)), 4),
        round(max(0.0, min(1.0, max(ys) / height)), 4),
    )


def _decode_image_barcodes(img: Image.Image) -> list[tuple[str, str, BBox | None]]:
    """Decode QR/DataMatrix/PDF417 barcodes from one PIL image."""
    results = zxingcpp.read_barcodes(
        img,
        formats=_BARCODE_FORMATS,
        try_rotate=True,
        try_downscale=True,
    )
    decoded: list[tuple[str, str, BBox | None]] = []
    for item in results:
        text = (item.text or "").strip()
        if text:
            decoded.append(
                (item.format.name, text, _barcode_bbox(item.position, img.width, img.height))
            )
    return decoded


def _check_barcode_text_mismatches(
    *,
    page_num: int,
    fmt: str,
    text: str,
    bbox: BBox | None,
    visible_alnum: str,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    for field_name, value in (*_parse_payment_qr(text), *_parse_official_url_identifiers(text)):
        needle = "".join(_ALNUM_RE.findall(unicodedata.normalize("NFKC", value))).lower()
        if len(needle) < 4 or needle in visible_alnum:
            continue
        findings.append(
            FraudFinding(
                detector="barcodes",
                code="BARCODE_DATA_MISMATCH",
                severity="high",
                signal_class="hard",
                signal_family="barcodes",
                confidence=0.94,
                title="QR/barcode data contradicts visible document text",
                detail=(
                    f"Page {page_num}: {fmt} encodes {field_name}={value!r}, "
                    "which does not appear in the visible document text."
                ),
                page=page_num,
                bbox=bbox,
                evidence_data={
                    "kind": "barcode_data_mismatch",
                    "format": fmt,
                    "field": field_name,
                    "barcode_value": value,
                },
            )
        )
    return findings


def _inspect_decoded_barcodes(
    decoded: list[tuple[int, str, str, BBox | None]],
    visible_text: str,
) -> list[FraudFinding]:
    """Check decoded barcodes for spoofed Moroccan portal domains and text contradictions."""
    findings: list[FraudFinding] = []
    has_text = len(visible_text.strip()) >= _MIN_VISIBLE_TEXT_CHARS
    visible_alnum = "".join(_ALNUM_RE.findall(visible_text)).lower() if has_text else ""

    for page_num, fmt, text, bbox in decoded:
        spoof = _check_spoofed_moroccan_domain(text)
        if spoof is not None:
            host, expected = spoof
            findings.append(
                FraudFinding(
                    detector="barcodes",
                    code="BARCODE_SPOOFED_OFFICIAL_DOMAIN",
                    severity="critical",
                    signal_class="hard",
                    signal_family="barcodes",
                    confidence=0.96,
                    title="QR/barcode points to a spoofed official portal domain",
                    detail=(
                        f"Page {page_num}: {fmt} links to {host!r}, which resembles an official "
                        f"Moroccan verification portal but is not under {', '.join(expected)}."
                    ),
                    page=page_num,
                    bbox=bbox,
                    evidence_data={
                        "kind": "barcode_spoofed_domain",
                        "format": fmt,
                        "host": host,
                        "expected_domains": list(expected),
                    },
                )
            )
            continue

        if has_text:
            findings.extend(
                _check_barcode_text_mismatches(
                    page_num=page_num,
                    fmt=fmt,
                    text=text,
                    bbox=bbox,
                    visible_alnum=visible_alnum,
                )
            )
    return findings


def analyze_pdf_barcodes(data: bytes, *, max_pages: int) -> list[FraudFinding]:
    """Decode and verify 2D barcodes on rendered PDF pages against visible text and portal rules."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    decoded: list[tuple[int, str, str, BBox | None]] = []
    text_chunks: list[str] = []
    pages_to_scan = min(max_pages, _MAX_BARCODE_PAGES)
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), pages_to_scan)):
                with closing(doc[index]) as page:
                    with closing(page.get_textpage()) as textpage:
                        n_chars = min(textpage.count_chars(), _MAX_TEXT_CHARS_PER_PAGE)
                        if n_chars > 0:
                            text_chunks.append(textpage.get_text_range(0, n_chars))
                    width, height = page.get_size()
                    if not (
                        math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0
                    ):
                        continue
                    scale = min(
                        _BARCODE_DPI / 72.0, math.sqrt(_BARCODE_MAX_PIXELS / width / height)
                    )
                    with (
                        closing(page.render(scale=scale)) as bitmap,  # pyright: ignore[reportArgumentType]
                        bitmap.to_pil().convert("RGB") as img,
                    ):
                        for fmt, text, bbox in _decode_image_barcodes(img):
                            decoded.append((index + 1, fmt, text, bbox))
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return []
    if not decoded:
        return []
    visible_text = unicodedata.normalize("NFKC", "\n".join(text_chunks))
    return _inspect_decoded_barcodes(decoded, visible_text)


def analyze_image_barcodes(data: bytes) -> list[FraudFinding]:
    """Decode and verify 2D barcodes on uploaded images (spoofed official portal checks)."""
    try:
        with Image.open(io.BytesIO(data)) as raw_img:
            upright = ImageOps.exif_transpose(raw_img)
            w, h = upright.size
            if w <= 0 or h <= 0:
                return []
            if w * h > _BARCODE_MAX_PIXELS:
                ratio = math.sqrt(_BARCODE_MAX_PIXELS / (w * h))
                target = (max(1, int(w * ratio)), max(1, int(h * ratio)))
                img = upright.convert("RGB").resize(target, Image.Resampling.BILINEAR)
            else:
                img = upright.convert("RGB")
            with img:
                decoded = [(1, fmt, text, bbox) for fmt, text, bbox in _decode_image_barcodes(img)]
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return []
    if not decoded:
        return []
    return _inspect_decoded_barcodes(decoded, visible_text="")
