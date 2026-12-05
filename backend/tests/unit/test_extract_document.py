"""End-to-end resource admission for the per-document extraction use case."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from repody_common.contracts import ArtifactRef, ExtractionMeta, IdpExtractDocumentInput
from repody_common.document_templates import DocumentDef

from repody.app import extract_document
from repody.extraction import pipeline


async def test_capped_pdf_is_rejected_before_inference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "_pages_to_send", lambda *_: 3)
    ask = AsyncMock()
    monkeypatch.setattr(pipeline, "_render_and_ask", ask)

    with pytest.raises(pipeline.PageLimitError, match="2-page extraction limit"):
        await pipeline.extract(
            DocumentDef(id="transcript", markdown_extraction=True),
            b"%PDF",
            "application/pdf",
            page_limit=2,
        )

    ask.assert_not_awaited()


async def test_source_download_waits_for_a_document_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = asyncio.Semaphore(1)
    read = AsyncMock(return_value=b"pdf")
    store = Mock()
    store.put_file = AsyncMock()
    monkeypatch.setattr(extract_document, "document_slots", lambda: slot)
    monkeypatch.setattr(extract_document, "read_verified_source", read)
    monkeypatch.setattr(extract_document, "get_store", lambda: store)
    monkeypatch.setattr(extract_document, "extract", AsyncMock(return_value=([], ExtractionMeta())))
    payload = IdpExtractDocumentInput(
        source=ArtifactRef(
            artifact_id="source-1",
            module="core",
            kind="source_document",
            storage_key="cases/case-1/0/document.pdf",
            sha256="a" * 64,
            mime_type="application/pdf",
            byte_size=3,
        ),
        template=DocumentDef(id="transcript", markdown_extraction=True),
    )
    async with slot:
        task = asyncio.create_task(extract_document.extract_source_document(payload))
        await asyncio.sleep(0)
        waited_for_slot = read.await_count == 0

    receipt = await asyncio.wait_for(task, 2)
    assert waited_for_slot
    read.assert_awaited_once()
    store.put_file.assert_awaited_once()
    assert receipt.report.source_artifact_id == "source-1"
