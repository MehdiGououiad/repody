"""Unit tests for stateless IDP document extraction use case, error mapping, and Hatchet worker."""

import asyncio
import hashlib
import io
import os
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from hatchet_sdk import DesiredWorkerLabel, WorkerLabel
from hatchet_sdk.exceptions import NonRetryableError
from PIL import Image
from structlog.testing import capture_logs

from repody_common.contracts import (
    IDP_DOCUMENT_REFUSED_ERROR,
    IDP_EXTRACT_DOCUMENT_TASK,
    IDP_REPORT_WRITE_ERROR,
    ArtifactRef,
    CheckStatus,
    ExtractionMeta,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    ValueCheck,
)
from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.storage import ObjectNotFoundError, StorageUnavailableError
from repody_idp import worker
from repody_idp.app.extract_document import extract_source_document
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.settings import IdpWorkerSettings


class InMemoryReportStorage:
    def __init__(self, bucket: str = "audit-documents") -> None:
        self._bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.ensure_called = False

    @property
    def bucket(self) -> str:
        return self._bucket

    async def ensure_bucket(self) -> None:
        self.ensure_called = True

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> str:
        self.objects[key] = data
        return self._bucket

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        if key not in self.objects:
            raise ObjectNotFoundError("Missing object")
        data = self.objects[key]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Exceeds max_bytes")
        return data


def _png_bytes() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(out, format="PNG")
    return out.getvalue()


def _source(data: bytes, *, sha256: str | None = None) -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-src-1",
        module="core",
        kind="source_document",
        storage_key="cases/c1/doc.png",
        bucket="audit-documents",
        sha256=sha256 or hashlib.sha256(data).hexdigest(),
        mime_type="image/png",
        byte_size=len(data),
    )


@pytest.mark.parametrize("status", ["confirmed", "mismatch", "not_checked"])
async def test_extract_source_document_persists_immutable_report_and_respects_page_limit(
    monkeypatch: pytest.MonkeyPatch, status: CheckStatus
) -> None:
    storage = InMemoryReportStorage()
    raw = _png_bytes()
    src = _source(raw)
    storage.objects[src.storage_key] = raw
    seen_limits: list[int | None] = []
    seen_locales: list[str | None] = []

    async def fake_extract(
        _template: DocumentDef,
        _data: bytes,
        *,
        page_limit: int | None = None,
        locale: str | None = None,
    ) -> IdpDocumentExtraction:
        seen_limits.append(page_limit)
        seen_locales.append(locale)
        return IdpDocumentExtraction(
            fields={"total": 120.5},
            checks={"total": ValueCheck(status=status)},
            meta=ExtractionMeta(
                extraction_ms=12, fields_extracted=1, pages_rendered=1, pages_sent=1
            ),
        )

    monkeypatch.setattr("repody_idp.app.extract_document.extract", fake_extract)
    template = DocumentDef(id="inv", schema=[SchemaField(name="total", template_type="number")])
    payload = IdpExtractDocumentInput(
        account_id="acc-1", source=src, template=template, page_limit=5, locale="fr-MA"
    )

    out = await extract_source_document(payload, storage=storage)
    assert seen_limits == [5]
    assert seen_locales == ["fr-MA"]
    assert out.pages_processed == 1
    assert out.requires_review is (status != "confirmed")
    assert out.report.module == "idp"
    assert out.report.kind == "json_report"
    assert out.report.source_artifact_id == src.artifact_id
    stored = IdpDocumentExtraction.model_validate_json(storage.objects[out.report.storage_key])
    assert stored.fields == {"total": 120.5}
    assert stored.checks["total"].status == status


@pytest.mark.parametrize(
    "outcome", ["accepted", "missing", "mismatch", "oversized", "outage", "cancelled"]
)
async def test_report_write_failure_never_restarts_paid_inference(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    storage = InMemoryReportStorage(bucket="reports")
    raw = _png_bytes()
    payload = IdpExtractDocumentInput(
        source=_source(raw), template=DocumentDef(id="md", markdown_extraction=True)
    )
    storage.objects[payload.source.storage_key] = raw
    infer = AsyncMock(
        return_value=IdpDocumentExtraction(
            fields={}, meta=ExtractionMeta(pages_sent=1, pages_rendered=1)
        )
    )
    monkeypatch.setattr("repody_idp.app.extract_document.extract", infer)
    monkeypatch.setattr(worker, "get_s3_storage", lambda: storage)
    read = AsyncMock(wraps=storage.get_bytes)
    monkeypatch.setattr(storage, "get_bytes", read)

    async def uncertain_write(key: str, data: bytes, content_type: str) -> str:
        if outcome == "cancelled":
            raise asyncio.CancelledError
        if outcome == "outage":
            read.side_effect = StorageUnavailableError()
        if outcome == "accepted":
            storage.objects[key] = data
        if outcome == "mismatch":
            storage.objects[key] = b"!" + data[1:]
        if outcome == "oversized":
            storage.objects[key] = data + b"!"
        raise TimeoutError("private storage details")

    write = AsyncMock(side_effect=uncertain_write)
    monkeypatch.setattr(storage, "put_bytes", write)
    if outcome == "accepted":
        result = await worker._run_extraction(payload)
        assert result.pages_processed == 1
        assert result.report.bucket == storage.bucket
        assert (
            result.report.sha256
            == hashlib.sha256(storage.objects[result.report.storage_key]).hexdigest()
        )
    elif outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await worker._run_extraction(payload)
    else:
        with pytest.raises(worker.ReportWriteError) as caught:
            await worker._run_extraction(payload)
        assert isinstance(caught.value, NonRetryableError)
        assert type(caught.value).__name__ == IDP_REPORT_WRITE_ERROR
        assert "private" not in str(caught.value)
    infer.assert_awaited_once()
    write.assert_awaited_once()
    assert read.await_count == (1 if outcome == "cancelled" else 2)
    if outcome != "cancelled":
        assert write.await_args is not None
        key, data, _ = write.await_args.args
        read.assert_awaited_with(key, bucket=storage.bucket, max_bytes=len(data))


async def test_extract_source_document_sends_to_review_when_pages_were_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = InMemoryReportStorage()
    raw = _png_bytes()
    src = _source(raw)
    storage.objects[src.storage_key] = raw

    async def fake_extract(
        _template: DocumentDef,
        _data: bytes,
        *,
        page_limit: int | None = None,
        locale: str | None = None,
    ) -> IdpDocumentExtraction:
        return IdpDocumentExtraction(
            fields={"total": 120.5},
            meta=ExtractionMeta(fields_extracted=1, pages_rendered=25, pages_sent=20),
        )

    monkeypatch.setattr("repody_idp.app.extract_document.extract", fake_extract)
    template = DocumentDef(id="inv", schema=[SchemaField(name="total", template_type="number")])
    out = await extract_source_document(
        IdpExtractDocumentInput(account_id="acc-1", source=src, template=template, page_limit=20),
        storage=storage,
    )
    assert out.pages_processed == 20
    assert out.requires_review is True


async def test_extract_source_document_rejects_digest_mismatch() -> None:
    storage = InMemoryReportStorage()
    raw = _png_bytes()
    src = _source(raw, sha256="0" * 64)
    storage.objects[src.storage_key] = raw
    template = DocumentDef(id="md", markdown_extraction=True)

    with pytest.raises(PermanentExtractionError, match="SHA-256 mismatch"):
        await extract_source_document(
            IdpExtractDocumentInput(source=src, template=template), storage=storage
        )


async def test_worker_maps_permanent_errors_to_non_retryable_and_keeps_5xx_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _png_bytes()
    payload = IdpExtractDocumentInput(
        source=_source(raw), template=DocumentDef(id="md", markdown_extraction=True)
    )
    storage = InMemoryReportStorage()
    monkeypatch.setattr(worker, "get_s3_storage", lambda: storage)

    # Missing S3 object -> NonRetryableError; the client's file, so nothing reported to Bugsink
    with capture_logs() as logs, pytest.raises(NonRetryableError):
        await worker._run_extraction(payload)
    assert not [e for e in logs if e["log_level"] == "error"]

    # PermanentExtractionError -> NonRetryableError, reported (Hatchet logs it at info only)
    monkeypatch.setattr(
        worker,
        "extract_source_document",
        AsyncMock(side_effect=PermanentExtractionError("locked pdf")),
    )
    with capture_logs() as logs, pytest.raises(NonRetryableError, match="locked pdf"):
        await worker._run_extraction(payload)
    assert [e["event"] for e in logs if e["log_level"] == "error"] == [
        "extraction_failed_permanently"
    ]

    # 4xx ModelRequestError -> NonRetryableError, reported
    monkeypatch.setattr(
        worker,
        "extract_source_document",
        AsyncMock(side_effect=ModelRequestError("bad request", pages_sent=0, non_retryable=True)),
    )
    with capture_logs() as logs, pytest.raises(NonRetryableError, match="bad request"):
        await worker._run_extraction(payload)
    assert [e["event"] for e in logs if e["log_level"] == "error"] == ["model_request_refused"]

    # 5xx/timeout ModelRequestError -> retryable (propagates ModelRequestError)
    monkeypatch.setattr(
        worker,
        "extract_source_document",
        AsyncMock(side_effect=ModelRequestError("upstream 503", pages_sent=1, non_retryable=False)),
    )
    with pytest.raises(ModelRequestError, match="upstream 503"):
        await worker._run_extraction(payload)


async def test_lifespan_ensures_bucket_and_closes_inference_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = InMemoryReportStorage()
    close_mock = AsyncMock()
    monkeypatch.setattr(worker, "get_s3_storage", lambda: storage)
    monkeypatch.setattr(worker.inference_client, "close", close_mock)

    gen = worker.lifespan()
    await anext(gen)
    assert storage.ensure_called is True
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    close_mock.assert_awaited_once()


def test_worker_registers_the_idp_task_with_observability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Mock()
    client.task.side_effect = lambda **options: lambda _task: options["name"]
    obs_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    settings = IdpWorkerSettings(
        deployment_environment="staging",
        log_json=True,
        worker_concurrency=3,
        runs_in_progress_per_client=2,
        runs_per_minute_per_client=10,
    )
    monkeypatch.setattr(worker, "Hatchet", lambda: client)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(
        worker, "setup_observability", lambda *args, **kwargs: obs_calls.append((args, kwargs))
    )

    worker.main()

    assert len(obs_calls) == 1
    assert obs_calls[0][0] == ("staging",)
    assert obs_calls[0][1]["log_json"] is True
    config = client.worker.call_args.kwargs
    assert config["labels"] == [WorkerLabel(key="pool", value="idp")]
    assert config["slots"] == 3
    assert config["lifespan"] is worker.lifespan
    assert set(config["workflows"]) == {IDP_EXTRACT_DOCUMENT_TASK}
    task_options = {call.kwargs["name"]: call.kwargs for call in client.task.call_args_list}
    expected_labels = [DesiredWorkerLabel(key="pool", value="idp", required=True)]
    assert task_options[IDP_EXTRACT_DOCUMENT_TASK]["desired_worker_labels"] == expected_labels
    assert task_options[IDP_EXTRACT_DOCUMENT_TASK]["concurrency"][0].max_runs == 2
    assert task_options[IDP_EXTRACT_DOCUMENT_TASK]["rate_limits"][0].limit == 10
    client.worker.return_value.start.assert_called_once_with()


async def test_a_refused_document_fails_with_the_type_core_does_not_charge_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _png_bytes()
    payload = IdpExtractDocumentInput(
        source=_source(raw), template=DocumentDef(id="md", markdown_extraction=True)
    )
    monkeypatch.setattr(worker, "get_s3_storage", InMemoryReportStorage)
    assert worker.DocumentRefusedError.__name__ == IDP_DOCUMENT_REFUSED_ERROR

    # A missing source object: refused before any page was read.
    with pytest.raises(worker.DocumentRefusedError):
        await worker._run_extraction(payload)

    monkeypatch.setattr(
        worker,
        "extract_source_document",
        AsyncMock(side_effect=UnreadableDocumentError("The PDF requires a password to open.")),
    )
    with pytest.raises(worker.DocumentRefusedError, match="password"):
        await worker._run_extraction(payload)

    # A failure after the model was called is not a refusal: it may be charged.
    monkeypatch.setattr(
        worker,
        "extract_source_document",
        AsyncMock(side_effect=PermanentExtractionError("The model returned no Markdown.")),
    )
    with pytest.raises(NonRetryableError) as caught:
        await worker._run_extraction(payload)
    assert not isinstance(caught.value, worker.DocumentRefusedError)


async def test_an_unreadable_file_is_refused_before_the_model() -> None:
    storage = InMemoryReportStorage()
    raw = b"not a document"
    src = _source(raw)
    storage.objects[src.storage_key] = raw
    with pytest.raises(UnreadableDocumentError, match="could not be opened"):
        await extract_source_document(
            IdpExtractDocumentInput(
                source=src, template=DocumentDef(id="md", markdown_extraction=True)
            ),
            storage=storage,
        )


def test_no_document_processing_reports_to_microsoft() -> None:
    """ONNX Runtime reads the variable when it loads, and a library may load it on import."""
    code = (
        "import sys, os, repody_idp; assert 'onnxruntime' not in sys.modules;"
        "assert os.environ['ORT_DISABLE_TELEMETRY'] == '1'"
    )
    env = {key: value for key, value in os.environ.items() if key != "ORT_DISABLE_TELEMETRY"}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)  # noqa: S603 - fixed code


def test_a_call_and_its_check_must_fit_in_a_run() -> None:
    with pytest.raises(ValueError, match="IDP_RUN_TIMEOUT_MINUTES"):
        IdpWorkerSettings(run_timeout_minutes=5, inference_timeout_seconds=300)
