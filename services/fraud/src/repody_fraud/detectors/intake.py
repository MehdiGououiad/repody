"""S0 intake hygiene: what a file is and whether the checks can safely read it.

Only the file types in the allow-list are read, by their first bytes (the declared MIME type is
the uploader's word). A file the checks can't read (another type, an encrypted PDF, over the page
or pixel cap) goes to review instead of failing the scan. JavaScript and attached files are
context: genuine Acrobat forms carry scripts, and e-invoices (Factur-X) carry an attached XML.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Literal

import pikepdf
from PIL import Image

from repody_common.contracts import FraudFinding, FraudSeverity

FileKind = Literal["pdf", "png", "jpeg", "tiff", "webp"]

MAX_PDF_PAGES = 200
MAX_IMAGE_PIXELS = 40_000_000
_MAX_WALK_NODES = 50_000
_MAX_WALK_DEPTH = 64

FILE_TYPE_NOT_ALLOWED = "FILE_TYPE_NOT_ALLOWED"
FILE_ENCRYPTED = "FILE_ENCRYPTED"
FILE_LIMIT_EXCEEDED = "FILE_LIMIT_EXCEEDED"
FILE_UNREADABLE = "FILE_UNREADABLE"
PDF_JAVASCRIPT = "PDF_JAVASCRIPT"
PDF_EMBEDDED_FILES = "PDF_EMBEDDED_FILES"

_IMAGE_MAGIC: tuple[tuple[bytes, FileKind], ...] = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
)


@dataclass(frozen=True, slots=True)
class Intake:
    """The file's type, the intake findings, and whether the other checks may read it."""

    kind: FileKind | None
    findings: list[FraudFinding] = field(default_factory=list)
    blocked: bool = False
    is_linearized: bool = False


def file_type(data: bytes) -> FileKind | None:
    """The allowed type the first bytes announce, or ``None``.

    A PDF must start with its header (whitespace aside), as the signature and edit-history
    checks require: a header further in would let those checks skip the file.
    """
    if data.lstrip().startswith(b"%PDF-"):
        return "pdf"
    for magic, kind in _IMAGE_MAGIC:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def file_finding(
    code: str,
    title: str,
    detail: str,
    *,
    severity: FraudSeverity = "medium",
    evidence: dict[str, Any] | None = None,
) -> FraudFinding:
    """A finding about the file itself rather than its content."""
    return FraudFinding(
        detector="intake",
        tier=1,
        code=code,
        severity=severity,
        signal_class="contextual",
        signal_family="intake",
        confidence=1.0,
        title=title,
        detail=detail,
        evidence_data={"kind": "intake", **(evidence or {})},
    )


def _dictionaries(pdf: pikepdf.Pdf) -> Iterator[pikepdf.Object]:
    """Bounded walk over indirect and nested direct dictionaries/streams."""
    visited = 0
    for root in pdf.objects:
        if visited >= _MAX_WALK_NODES:
            return
        stack: list[tuple[pikepdf.Object, int]] = [(root, 0)]
        while stack:
            if visited >= _MAX_WALK_NODES:
                return
            obj, depth = stack.pop()
            visited += 1
            if isinstance(obj, pikepdf.Array):
                children = list(obj)
            elif isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                yield obj
                children = [obj.get(key) for key in obj.keys()]  # noqa: SIM118 - a stream's keys
            else:
                continue
            if depth >= _MAX_WALK_DEPTH:
                continue
            next_depth = depth + 1
            stack.extend(
                (child, next_depth)
                for child in children
                if isinstance(child, (pikepdf.Array, pikepdf.Dictionary)) and not child.is_indirect
            )


def _active_content(pdf: pikepdf.Pdf) -> tuple[bool, bool]:
    """Whether the PDF has JavaScript actions, and whether it has attached files."""
    names = pdf.Root.get("/Names")
    javascript = isinstance(names, pikepdf.Dictionary) and "/JavaScript" in names
    attached = isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names
    for obj in _dictionaries(pdf):
        if javascript and attached:
            break
        javascript = javascript or "/JS" in obj or obj.get("/S") == pikepdf.Name.JavaScript
        attached = attached or "/EF" in obj or obj.get("/Type") == pikepdf.Name.EmbeddedFile
    return javascript, attached


def _pdf_intake(data: bytes, *, max_pages: int, pdf: pikepdf.Pdf | None = None) -> Intake:
    if pdf is None:
        try:
            opened = pikepdf.open(io.BytesIO(data))
        except pikepdf.PasswordError:
            finding = file_finding(
                FILE_ENCRYPTED,
                "Password-protected PDF",
                "The PDF needs a password to open, so its signatures, edit history and metadata "
                "were not checked.",
                evidence={"user_password": True},
            )
            return Intake("pdf", [finding], blocked=True)
        except pikepdf.PdfError:
            return Intake("pdf")  # the page renderer decides whether it can be read
        cm: Any = opened
        active_pdf = opened
    else:
        cm = nullcontext(pdf)
        active_pdf = pdf

    findings: list[FraudFinding] = []
    is_linearized = False
    with cm:
        is_linearized = bool(active_pdf.is_linearized)
        if active_pdf.is_encrypted:
            findings.append(
                file_finding(
                    FILE_ENCRYPTED,
                    "Encrypted PDF",
                    "The PDF opens without a password but has restrictions. A person should "
                    "review it.",
                    evidence={"user_password": False},
                )
            )
        try:
            pages = len(active_pdf.pages)
            javascript, attached = _active_content(active_pdf)
        except (pikepdf.PdfError, ValueError, RuntimeError):
            return Intake("pdf", findings, is_linearized=is_linearized)
    if pages == 0:
        findings.append(
            file_finding(
                FILE_UNREADABLE,
                "PDF has no pages",
                "The PDF contains zero pages and cannot be inspected.",
                evidence={"total_pages": 0},
            )
        )
        return Intake("pdf", findings, blocked=True, is_linearized=is_linearized)
    if pages > max_pages:
        findings.append(
            file_finding(
                FILE_LIMIT_EXCEEDED,
                "Too many pages to inspect",
                f"The PDF has {pages} pages; files over {max_pages} pages are not inspected.",
                evidence={"total_pages": pages, "max_pages": max_pages},
            )
        )
        return Intake("pdf", findings, blocked=True, is_linearized=is_linearized)
    if javascript:
        findings.append(
            file_finding(
                PDF_JAVASCRIPT,
                "Contains JavaScript",
                "The PDF has JavaScript actions (common in fillable forms). They are never run.",
                severity="low",
            )
        )
    if attached:
        findings.append(
            file_finding(
                PDF_EMBEDDED_FILES,
                "Has attached files",
                "The PDF carries attached files (an e-invoice's XML, for example). They are not "
                "inspected.",
                severity="low",
            )
        )
    return Intake("pdf", findings, is_linearized=is_linearized)


def _image_intake(kind: FileKind, data: bytes, *, max_pixels: int) -> Intake:
    try:
        with Image.open(io.BytesIO(data)) as img:  # reads the header only
            width, height = img.size
    except Image.DecompressionBombError:
        width = height = -1
    except (OSError, ValueError, SyntaxError):
        return Intake(kind)  # the preview step reports an unreadable image
    if width < 0 or width * height > max_pixels:
        size = f"{width} x {height} pixels" if width >= 0 else "too many pixels"
        finding = file_finding(
            FILE_LIMIT_EXCEEDED,
            "Image too large to inspect",
            f"The image is {size}; images over {max_pixels // 1_000_000} MP are not inspected.",
            evidence={"width": width, "height": height, "max_pixels": max_pixels},
        )
        return Intake(kind, [finding], blocked=True)
    return Intake(kind)


def check_intake(
    data: bytes,
    *,
    max_pdf_pages: int = MAX_PDF_PAGES,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    pdf: pikepdf.Pdf | None = None,
) -> Intake:
    """Type, encryption, active content and size of one file, before the other checks."""
    kind = file_type(data)
    if kind is None:
        finding = file_finding(
            FILE_TYPE_NOT_ALLOWED,
            "File type not accepted",
            "The file is not a PDF, PNG, JPEG, TIFF or WebP, so it was not inspected.",
            evidence={"leading_bytes": data[:8].hex()},
        )
        return Intake(None, [finding], blocked=True)
    if kind == "pdf":
        return _pdf_intake(data, max_pages=max_pdf_pages, pdf=pdf)
    return _image_intake(kind, data, max_pixels=max_image_pixels)
