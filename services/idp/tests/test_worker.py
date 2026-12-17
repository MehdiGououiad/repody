"""Unit tests for stateless IDP document extraction use case, error mapping, and Hatchet worker."""

import hashlib
import io
import os
import subprocess
import sys
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from hatchet_sdk import DesiredWorkerLabel, WorkerLabel
from hatchet_sdk.exceptions import NonRetryableError, TaskRunError
from PIL import Image
from structlog.testing import capture_logs

from repody_common.contracts import (
    IDP_DOCUMENT_REFUSED_ERROR,
    IDP_EXTRACT_DOCUMENT_TASK,
    IDP_REPORT_WRITE_ERROR,
    ArtifactRef,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
)
from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.storage import ObjectNotFoundError, StorageUnavailableError
from repody_idp import worker
from repody_idp.app import extract_document as steps
from repody_idp.extraction import client as inference_client
from repody_idp.extraction import ocr
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.plan import Call, Plan
from repody_idp.extraction.printed import Line
from repody_idp.extraction.reader import Answer
from repody_idp.extraction.verify import PrintedText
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

    async def delete_older_than(self, prefix: str, age: timedelta) -> int:
        raise NotImplementedError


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


def _document(
    storage: InMemoryReportStorage, raw: bytes, template: DocumentDef | None = None
) -> IdpExtractDocumentInput:
    source = _source(raw)
    storage.objects[source.storage_key] = raw
    return IdpExtractDocumentInput(
        account_id="acc-1",
        source=source,
        template=template
        or DocumentDef(id="inv", schema=[SchemaField(name="total", template_type="number")]),
        locale="fr-MA",
    )


def _finish_input(document: IdpExtractDocumentInput, *, pages: int = 1) -> steps.FinishInput:
    call = Call(fields="all", start=0, stop=1)
    return steps.FinishInput(
        account_id=document.account_id,
        run_id="run-1",
        document=document,
        plan=Plan(
            mime="image/png",
            pages=pages,
            pages_sent=1,
            page_pixels=[3_000_000],
            text_pages=[],
            turns={},
            calls=[call],
        ),
        calls=[call],
        has_printed_text=True,
    )


def _leave(storage: InMemoryReportStorage, answer: Answer, *lines: Line) -> None:
    text = PrintedText(lines=list(lines), complete=True, ocr_pages={1})
    storage.objects["idp-work/run-1/all-0-1.json"] = answer.model_dump_json().encode()
    storage.objects["idp-work/run-1/printed-text.json"] = text.model_dump_json().encode()


async def test_each_step_finds_in_storage_what_the_others_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = InMemoryReportStorage()
    document = _document(storage, _png_bytes())
    ask = AsyncMock(return_value=inference_client.Reply('{"total": 120.5}', truncated=False))
    monkeypatch.setattr(inference_client, "chat", ask)
    box = (0.1, 0.2, 0.3, 0.4)
    monkeypatch.setattr(ocr, "read", lambda _, page: [Line("Total 120,50", page, "ocr", box)])

    plan = await steps.plan_document(document, storage=storage)
    planned = steps.PlannedInput(account_id="acc-1", run_id="run-1", document=document, plan=plan)
    (call,) = plan.calls
    read = await steps.read_part(steps.ReadInput(**dict(planned), call=call), storage=storage)
    assert read.cut_off is False
    assert (await steps.read_printed_text(planned, storage=storage)).complete
    out = await steps.finish_document(
        steps.FinishInput(**dict(planned), calls=[call], has_printed_text=True), storage=storage
    )

    assert ask.await_args is not None
    assert "fr-MA" in str(ask.await_args.args[0]["extra_body"])
    assert out.pages_processed == 1
    assert out.requires_review is False
    assert (out.report.module, out.report.kind) == ("idp", "json_report")
    assert out.report.source_artifact_id == document.source.artifact_id
    stored = IdpDocumentExtraction.model_validate_json(storage.objects[out.report.storage_key])
    assert stored.fields == {"total": 120.5}
    assert (stored.checks["total"].status, stored.checks["total"].box) == ("confirmed", box)


@pytest.mark.parametrize(
    "why", ["nothing", "a value is not printed", "pages were left out", "kind", "invoices"]
)
async def test_what_sends_a_report_to_review(why: str) -> None:
    storage = InMemoryReportStorage()
    document = _document(storage, _png_bytes())
    printed = "Total 99,10" if why == "a value is not printed" else "Total 120,50"
    answer = Answer(
        data={"total": 120.5},
        other_kind="payslip" if why == "kind" else None,
    )
    _leave(storage, answer, Line(printed, 1, "ocr"))
    step = _finish_input(document, pages=25 if why == "pages were left out" else 1)
    if why == "invoices":
        each = [Call(fields="page", start=at, stop=at + 1) for at in range(2)]
        for call in each:
            part = Answer(page=(f"a-{call.start}", True))
            storage.objects[f"idp-work/run-1/{call.key}.json"] = part.model_dump_json().encode()
        step = step.model_copy(update={"calls": [*step.calls, *each]})
    out = await steps.finish_document(step, storage=storage)
    assert out.requires_review is (why != "nothing")


@pytest.mark.parametrize("outcome", ["accepted", "missing", "mismatch", "outage"])
async def test_a_failed_write_is_believed_only_when_the_report_is_not_there(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    storage = InMemoryReportStorage(bucket="reports")
    document = _document(storage, _png_bytes())
    _leave(storage, Answer(data={"total": 120.5}))
    get_bytes = storage.get_bytes

    async def read(key: str, *, bucket: str | None = None, max_bytes: int | None = None) -> bytes:
        if outcome == "outage" and key.startswith("idp-reports/"):
            raise StorageUnavailableError
        return await get_bytes(key, bucket=bucket, max_bytes=max_bytes)

    async def uncertain_write(key: str, data: bytes, _content_type: str) -> str:
        if outcome != "missing":
            storage.objects[key] = data if outcome == "accepted" else b"!" + data[1:]
        raise TimeoutError("private storage details")

    monkeypatch.setattr(storage, "get_bytes", read)
    monkeypatch.setattr(storage, "put_bytes", uncertain_write)
    finish = steps.finish_document(_finish_input(document), storage=storage)
    if outcome == "accepted":
        output = await finish
        stored = storage.objects[output.report.storage_key]
        assert output.report.sha256 == hashlib.sha256(stored).hexdigest()
        return
    with pytest.raises(steps.UnconfirmedReportError) as caught:
        await finish
    assert "private" not in str(caught.value)


async def test_a_file_that_is_not_the_one_uploaded_is_refused() -> None:
    storage = InMemoryReportStorage()
    document = _document(storage, _png_bytes())
    storage.objects[document.source.storage_key] = b"another file"
    with pytest.raises(UnreadableDocumentError, match="SHA-256 mismatch"):
        await steps.plan_document(document, storage=storage)


async def test_an_unreadable_file_is_refused_before_the_model() -> None:
    storage = InMemoryReportStorage()
    document = _document(storage, b"not a document")
    with pytest.raises(UnreadableDocumentError, match="could not be opened"):
        await steps.plan_document(document, storage=storage)


@pytest.mark.parametrize(
    ("error", "raised", "reported"),
    [
        (UnreadableDocumentError("locked pdf"), worker.DocumentRefusedError, None),
        (ObjectNotFoundError("gone"), worker.DocumentRefusedError, None),
        (PermanentExtractionError("no text"), NonRetryableError, "extraction_failed_permanently"),
        (
            ModelRequestError("bad request", pages_sent=0, non_retryable=True),
            NonRetryableError,
            "model_request_refused",
        ),
        (ModelRequestError("upstream 503", pages_sent=1), ModelRequestError, None),
        (StorageUnavailableError(), StorageUnavailableError, None),
    ],
)
def test_only_a_failure_that_can_pass_is_tried_again(
    error: Exception, raised: type[Exception], reported: str | None
) -> None:
    """A permanent one that is not the client's file reaches Bugsink: it needs an error log."""
    with (
        capture_logs() as logs,
        pytest.raises(raised) as caught,
        worker._no_useless_retries(),
        worker._source_errors(),
    ):
        raise error
    assert type(caught.value) is raised
    assert [e["event"] for e in logs if e["log_level"] == "error"] == (
        [reported] if reported else []
    )


@pytest.mark.parametrize(
    ("failed_with", "reported_as"),
    [
        (worker.DocumentRefusedError, IDP_DOCUMENT_REFUSED_ERROR),
        (steps.UnconfirmedReportError, IDP_REPORT_WRITE_ERROR),
        (StorageUnavailableError, "StorageUnavailableError"),
        (ModelRequestError, "NonRetryableError"),
    ],
)
def test_core_gets_the_failure_of_a_step_under_the_name_it_knows(
    failed_with: type[Exception], reported_as: str
) -> None:
    error = worker._as_reported(TaskRunError("why", failed_with.__name__, "", None))
    assert type(error).__name__ == reported_as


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
    client.durable_task.side_effect = lambda **options: lambda _task: options["name"]
    obs_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    settings = IdpWorkerSettings(
        deployment_environment="staging",
        log_json=True,
        worker_concurrency=3,
        inference_concurrency=4,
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
    assert config["slots"] == 3 + 4  # model requests leave room for the other steps
    assert config["durable_slots"] == 100
    assert config["lifespan"] is worker.lifespan
    (document,) = [call.kwargs for call in client.durable_task.call_args_list]
    tasks = {call.kwargs["name"]: call.kwargs for call in client.task.call_args_list}
    assert set(config["workflows"]) == {IDP_EXTRACT_DOCUMENT_TASK, *tasks}
    assert document["name"] == IDP_EXTRACT_DOCUMENT_TASK
    assert document["concurrency"][0].max_runs == 2
    assert document["rate_limits"][0].limit == 10
    for task in (document, *tasks.values()):
        assert task["desired_worker_labels"] == [
            DesiredWorkerLabel(key="pool", value="idp", required=True)
        ]
    # A document and its parts in one group would wait for each other for ever.
    names = [
        strategy.name
        for task in (document, tasks["idp.read_part.v1"])
        for strategy in task["concurrency"]
    ]
    assert len(names) == len(set(names)) == 3
    assert [one.max_runs for one in tasks["idp.read_part.v1"]["concurrency"]] == [4, 4]
    client.worker.return_value.start.assert_called_once_with()


def test_no_document_processing_reports_to_microsoft() -> None:
    """ONNX Runtime reads the variable when it loads, and a library may load it on import."""
    code = (
        "import sys, os, repody_idp; assert 'onnxruntime' not in sys.modules;"
        "assert os.environ['ORT_DISABLE_TELEMETRY'] == '1'"
    )
    env = {key: value for key, value in os.environ.items() if key != "ORT_DISABLE_TELEMETRY"}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)  # noqa: S603 - fixed code


def test_a_model_call_must_fit_in_a_step() -> None:
    with pytest.raises(ValueError, match="IDP_RUN_TIMEOUT_MINUTES"):
        IdpWorkerSettings(run_timeout_minutes=5, inference_timeout_seconds=300)
