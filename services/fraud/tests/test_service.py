"""Fraud single-file use cases: nothing is rejected automatically; edits go to review."""

import hashlib
from unittest.mock import AsyncMock

import pytest
from conftest import InMemoryStorage, png_bytes, source, subset_pdf, tampered_pdf, text_pdf

from repody_common.contracts import FraudEvidence, FraudFinding, FraudInspectFileInput
from repody_fraud.app.service import FraudService
from repody_fraud.schemas.analyses import FileInspection, GeneratedEvidence


def _input(
    storage: InMemoryStorage,
    data: bytes,
    *,
    mime: str = "application/pdf",
    account_id: str | None = "acct-1",
    document_type: str = "generic",
) -> FraudInspectFileInput:
    ref = source(data, mime=mime)
    storage.objects[ref.storage_key] = data
    return FraudInspectFileInput(
        account_id=account_id,
        source=ref,
        document_type=document_type,
    )


async def test_large_evidence_is_content_addressed_only_for_capable_callers(
    service: FraudService, storage: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _input(storage, b"synthetic")
    finding = FraudFinding(
        source_artifact_id=payload.source.artifact_id,
        detector="pdf",
        code="test",
        severity="low",
        title="Test",
        detail="x" * 16000,
    )
    monkeypatch.setattr(
        service,
        "_inspect",
        AsyncMock(return_value=FileInspection(page_count=1, findings=[finding])),
    )
    inline = await service.inspect(payload)
    assert inline.findings == [finding]
    assert inline.evidence_ref is None
    payload.accept_evidence_ref = True
    compact = await service.inspect(payload)
    ref = compact.evidence_ref
    assert ref is not None
    assert not compact.findings
    assert compact.risk_score == inline.risk_score
    data = storage.objects[ref.storage_key(payload.source.artifact_id)]
    assert hashlib.sha256(data).hexdigest() == ref.sha256
    assert FraudEvidence.model_validate_json(data).findings == [finding]
    assert ref.storage_key("other") not in storage.objects
    assert await service.inspect(payload) == compact


async def test_a_genuine_pdf_passes_with_its_webp_preview(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.inspect(_input(storage, text_pdf()))
    assert out.findings == []
    assert out.requires_review is False
    assert out.incomplete_page_coverage is False
    assert out.page_count == 1
    assert [a.kind for a in out.previews] == ["page_preview"]
    assert out.previews[0].mime_type == "image/webp"


async def test_a_font_embedded_twice_is_shown_without_routing_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.inspect(_input(storage, subset_pdf("GHIJKL")))
    assert [f.code for f in out.findings] == ["PDF_FONT_SUBSETS_MIXED"]
    assert out.requires_review is False
    assert out.review_codes == []


async def test_an_edited_pdf_goes_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.inspect(_input(storage, tampered_pdf(), document_type="invoice"))
    assert out.requires_review is True
    assert out.document_type == "invoice"
    assert {f.source_artifact_id for f in out.findings} == {"art-src"}
    assert "PDF_REVISION_AMOUNT_ALTERED" in out.review_codes


async def test_an_image_is_marked_not_inspected_without_routing_to_review(
    service: FraudService, storage: InMemoryStorage
) -> None:
    out = await service.inspect(_input(storage, png_bytes(), mime="image/png"))
    assert [f.code for f in out.findings] == ["IMAGE_METADATA_ONLY"]
    assert out.incomplete_page_coverage is True
    assert out.requires_review is False
    assert len(out.previews) == 1
    assert out.previews[0].mime_type == "image/webp"


async def test_a_repeated_inspection_gives_identical_output_and_preview_keys(
    service: FraudService, storage: InMemoryStorage
) -> None:
    inp = _input(storage, text_pdf())
    first = await service.inspect(inp)
    keys = set(storage.objects)
    again = await service.inspect(inp)
    assert again == first
    assert set(storage.objects) == keys


async def test_changed_render_preserves_both_versions_of_the_same_page(
    service: FraudService, storage: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _input(storage, text_pdf())
    versions = [b"first render", b"newer render"]
    inspections = [
        FileInspection(
            page_count=1,
            findings=[],
            previews=[
                GeneratedEvidence(
                    kind="page_preview", mime_type="image/webp", data=data, file_name="page.webp"
                )
            ],
        )
        for data in versions
    ]
    monkeypatch.setattr(service, "_inspect", AsyncMock(side_effect=inspections))
    first = (await service.inspect(payload)).previews[0]
    second = (await service.inspect(payload)).previews[0]
    assert first.artifact_id != second.artifact_id
    for ref, data in zip((first, second), versions, strict=True):
        assert storage.objects[ref.storage_key] == data
        assert ref.sha256 == hashlib.sha256(data).hexdigest()


async def test_previews_are_stored_under_the_document_they_show(
    service: FraudService, storage: InMemoryStorage
) -> None:
    data = text_pdf()
    first, second = _input(storage, data), _input(storage, data)
    second.source = second.source.model_copy(update={"artifact_id": "art-other"})
    mine, other = await service.inspect(first), await service.inspect(second)
    for payload, output in ((first, mine), (second, other)):
        [preview] = output.previews
        assert preview.storage_key.startswith(f"fraud/{payload.source.artifact_id}/")
    assert mine.previews[0].artifact_id != other.previews[0].artifact_id
