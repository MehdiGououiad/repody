"""S0 intake: allowed types pass quietly; other types, encryption and oversized files go to review."""

import io
import os

import pikepdf
import pytest
from conftest import InMemoryStorage, png_bytes, source, text_pdf
from PIL import Image

from repody_common.contracts import FraudInspectFileInput
from repody_fraud.app.scoring import REVIEW_CODES
from repody_fraud.app.service import FraudService
from repody_fraud.detectors.document import PageLimitExceededError, load_document
from repody_fraud.detectors.intake import check_intake


def _image(fmt: str, size: tuple[int, int] = (64, 32), mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, format=fmt)
    return out.getvalue()


def _resave(data: bytes, **save: object) -> bytes:
    pdf = pikepdf.open(io.BytesIO(data))
    out = io.BytesIO()
    pdf.save(out, static_id=True, **save)  # pyright: ignore[reportArgumentType]
    return out.getvalue()


def _encrypted(user: str) -> bytes:
    return _resave(text_pdf(), encryption=pikepdf.Encryption(owner="owner", user=user, R=6))


def _with_javascript() -> bytes:
    pdf = pikepdf.open(io.BytesIO(text_pdf()))
    pdf.Root.OpenAction = pikepdf.Dictionary(
        S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert('hi');")
    )
    out = io.BytesIO()
    pdf.save(out, static_id=True)
    return out.getvalue()


def _with_attachment() -> bytes:
    pdf = pikepdf.open(io.BytesIO(text_pdf()))
    pdf.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(pdf, b"<Invoice/>")
    out = io.BytesIO()
    pdf.save(out, static_id=True)
    return out.getvalue()


def _pages(count: int) -> bytes:
    pdf = pikepdf.Pdf.new()
    for _ in range(count):
        pdf.add_blank_page(page_size=(595, 842))
    out = io.BytesIO()
    pdf.save(out, static_id=True)
    return out.getvalue()


async def _scan(service: FraudService, storage: InMemoryStorage, data: bytes, mime: str):
    ref = source(data, mime=mime)
    storage.objects[ref.storage_key] = data
    return await service.inspect(FraudInspectFileInput(account_id="acct-1", source=ref))


# Genuine files: nothing.


@pytest.mark.parametrize(
    "data",
    [text_pdf(), png_bytes(), _image("JPEG"), _image("TIFF"), _image("WEBP")],
    ids=["pdf", "png", "jpeg", "tiff", "webp"],
)
def test_allowed_types_pass_quietly(data: bytes) -> None:
    intake = check_intake(data)
    assert intake.kind is not None
    assert (intake.findings, intake.blocked) == ([], False)


async def test_a_genuine_jpeg_gets_its_preview(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await _scan(service, storage, _image("JPEG"), "image/jpeg")
    assert [f.code for f in out.findings] == ["INCOMPLETE_PAGE_COVERAGE"]
    assert len(out.previews) == 1


# Files the checks can't read: review, never a failed task.


@pytest.mark.parametrize(
    "data",
    [b"", b"PK\x03\x04 a zip", b"<html>invoice</html>", b"junk %PDF-1.7 header too late"],
    ids=["empty", "zip", "html", "late-pdf-header"],
)
async def test_another_file_type_goes_to_review(
    data: bytes, service: FraudService, storage: InMemoryStorage
) -> None:
    out = await _scan(service, storage, data, "application/pdf")
    assert [f.code for f in out.findings] == ["FILE_TYPE_NOT_ALLOWED"]
    assert out.requires_review is True
    assert out.incomplete_page_coverage is True
    assert out.previews == []


async def test_a_password_protected_pdf_goes_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await _scan(service, storage, _encrypted(user="secret"), "application/pdf")
    assert [f.code for f in out.findings] == ["FILE_ENCRYPTED"]
    assert out.requires_review is True
    assert out.previews == []


async def test_a_permissions_only_encrypted_pdf_is_checked_and_reviewed(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await _scan(service, storage, _encrypted(user=""), "application/pdf")
    assert [f.code for f in out.findings] == ["FILE_ENCRYPTED"]
    assert out.requires_review is True
    assert len(out.previews) == 1


async def test_an_unreadable_pdf_goes_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await _scan(service, storage, b"%PDF-1.7\n" + os.urandom(512), "application/pdf")
    assert "FILE_UNREADABLE" in {f.code for f in out.findings}
    assert out.requires_review is True


# Active content: context only.


async def test_javascript_is_context_only(service: FraudService, storage: InMemoryStorage) -> None:
    out = await _scan(service, storage, _with_javascript(), "application/pdf")
    assert [(f.code, f.severity) for f in out.findings] == [("PDF_JAVASCRIPT", "low")]
    assert "PDF_JAVASCRIPT" not in REVIEW_CODES
    assert out.requires_review is False


def test_an_attached_file_is_context_only() -> None:
    intake = check_intake(_with_attachment())
    assert [f.code for f in intake.findings] == ["PDF_EMBEDDED_FILES"]
    assert not intake.blocked
    assert "PDF_EMBEDDED_FILES" not in REVIEW_CODES


# Limits.


def test_a_pdf_over_the_page_cap_is_not_inspected() -> None:
    intake = check_intake(_pages(201))
    assert [f.code for f in intake.findings] == ["FILE_LIMIT_EXCEEDED"]
    assert intake.blocked
    assert check_intake(_pages(3), max_pdf_pages=2).blocked
    assert not check_intake(_pages(200)).blocked


def test_load_document_enforces_page_cap_independently() -> None:
    data = _pages(5)
    ref = source(data)
    with pytest.raises(PageLimitExceededError):
        load_document(ref, data, max_pages=2, max_total_pages=3)


async def test_a_decompression_bomb_goes_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    bomb = _image("PNG", size=(12_000, 12_000), mode="1")  # 144 MP in a few kilobytes
    assert len(bomb) < 100_000
    out = await _scan(service, storage, bomb, "image/png")
    assert [f.code for f in out.findings] == ["FILE_LIMIT_EXCEEDED"]
    assert out.requires_review is True
    assert out.previews == []
    assert check_intake(_image("PNG", size=(100, 100)), max_image_pixels=9_999).blocked
