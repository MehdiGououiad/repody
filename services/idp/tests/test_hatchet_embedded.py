"""The durable extraction on a real Hatchet engine: what was paid for is never bought twice.

Runs on Linux (``REPODY_TEST_HATCHET_EMBEDDED=1``) against the ``hatchet-embedded`` engine and an
ephemeral database, like Core's test of the same name.
"""

import asyncio
import hashlib
import io
import os
import subprocess
import sys
from collections import Counter
from collections.abc import AsyncGenerator
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
from hatchet_sdk import ClientConfig, Hatchet, Standalone
from hatchet_sdk.config import EmbeddedHatchetConfig
from hatchet_sdk.exceptions import FailedTaskRunExceptionGroup, TaskRunError
from PIL import Image

from repody_common.cancellation import cancel_started_runs, dispatch_label
from repody_common.contracts import (
    IDP_DOCUMENT_REFUSED_ERROR,
    IDP_EXTRACT_DOCUMENT_TASK,
    ArtifactRef,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef, SchemaField

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("REPODY_TEST_HATCHET_EMBEDDED") != "1",
    reason="Runs on Linux with REPODY_TEST_HATCHET_EMBEDDED=1.",
)

# One port for each pytest-xdist worker (gw0, gw1...): engines that start together would all take
# Hatchet's default port.
API_PORT = 28300 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))

STATEMENT = DocumentDef(
    id="statement",
    schema=[
        SchemaField(name="bank", template_type="verbatim-string"),
        SchemaField(
            name="lines",
            template_type="object-array",
            children=[SchemaField(name="label", template_type="verbatim-string")],
        ),
    ],
)
# Nine pages: the table in parts of 4, 4 and 1 pages, and the other field on all nine.
ONCE = Counter({"model lines 4": 2, "model lines 1": 1, "model bank 9": 1}) + Counter(
    f"ocr {page}" for page in range(1, 10)
)

CUT_OFF = Counter({"model lines 4": 2, "model lines 2": 4, "model bank 8": 1}) + Counter(
    f"ocr {page}" for page in range(1, 9)
)


@pytest.fixture(scope="module")
async def hatchet() -> AsyncGenerator[Hatchet]:
    admin = os.environ.get(
        "REPODY_TEST_POSTGRES_URL", "postgresql://repody@localhost:5432/postgres"
    ).replace("+asyncpg", "")
    name = f"hatchet_idp_{uuid4().hex[:10]}"
    connection = await asyncpg.connect(admin)
    await connection.execute(f'CREATE DATABASE "{name}"')
    database = f"{admin.rsplit('/', 1)[0]}/{name}?sslmode=disable"
    try:
        client = Hatchet.from_embedded(
            ClientConfig(
                embedded=EmbeddedHatchetConfig(
                    database_url=database, api_port=API_PORT, ready_timeout=timedelta(seconds=90)
                )
            )
        )
        try:
            yield client
        finally:
            await client.aio_stop_embedded()
    finally:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.close()


class Worker:
    def __init__(self, hatchet: Hatchet, folder: Path) -> None:
        self._env = {
            **os.environ,
            "HATCHET_CLIENT_TOKEN": hatchet.config.token,
            "HATCHET_CLIENT_HOST_PORT": hatchet.config.host_port,
            "HATCHET_CLIENT_TLS_STRATEGY": "none",
            "IDP_TEST_FOLDER": str(folder),
            "IDP_INFERENCE_CONCURRENCY": "4",
        }
        self._log = folder / "worker.log"

    async def start(self) -> None:
        """Until it waits for tasks: its tasks are then registered with Hatchet."""
        self._process = await asyncio.to_thread(self._open)
        async with asyncio.timeout(60):
            while "waiting for tasks" not in self._log.read_text():  # noqa: ASYNC110
                await asyncio.sleep(0.2)

    def _open(self) -> subprocess.Popen[bytes]:
        self._log.write_text("")
        return subprocess.Popen(
            [sys.executable, "-m", "tests.embedded_worker"],
            env=self._env,
            stdout=self._log.open("a"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def kill(self) -> None:
        """Like a machine that goes away: no goodbye to Hatchet."""
        os.killpg(self._process.pid, 9)  # type: ignore[attr-defined]
        self._process.wait()


def _calls(folder: Path) -> Counter[str]:
    log = folder / "calls.log"
    return Counter(log.read_text().split("\n")[:-1]) if log.exists() else Counter()


def _document(folder: Path, data: bytes, trouble: str = "") -> IdpExtractDocumentInput:
    (folder / "trouble").write_text(trouble)
    (folder / "source").write_bytes(data)
    return IdpExtractDocumentInput(
        account_id="acc-1",
        template=STATEMENT,
        source=ArtifactRef(
            artifact_id=f"art-{uuid4().hex}",
            module="core",
            kind="source_document",
            storage_key="source",
            bucket="audit-documents",
            sha256=hashlib.sha256(data).hexdigest(),
            mime_type="application/pdf",
            byte_size=len(data),
        ),
    )


def _pdf(pages: int) -> bytes:
    images = [Image.new("RGB", (300, 400), "white") for _ in range(pages)]
    out = io.BytesIO()
    images[0].save(out, format="PDF", save_all=True, append_images=images[1:])
    return out.getvalue()


def _stub(hatchet: Hatchet) -> Standalone[IdpExtractDocumentInput, IdpExtractDocumentOutput]:
    return hatchet.stubs.task(
        name=IDP_EXTRACT_DOCUMENT_TASK,
        input_validator=IdpExtractDocumentInput,
        output_validator=IdpExtractDocumentOutput,
    )


async def _extract(hatchet: Hatchet, document: IdpExtractDocumentInput) -> IdpExtractDocumentOutput:
    return await _stub(hatchet).aio_run(document)


def _rows(folder: Path, output: IdpExtractDocumentOutput) -> object:
    report = (folder / output.report.storage_key).read_text()
    return IdpDocumentExtraction.model_validate_json(report).fields["lines"]


async def test_only_the_part_that_failed_is_read_again(hatchet: Hatchet, tmp_path: Path) -> None:
    document = _document(tmp_path, _pdf(9), "fails")
    worker = Worker(hatchet, tmp_path)
    await worker.start()
    try:
        output = await asyncio.wait_for(_extract(hatchet, document), timeout=120)
    finally:
        worker.kill()
    assert _rows(tmp_path, output) == [{"label": "CB"}] * 9
    assert output.pages_processed == 9
    assert _calls(tmp_path) == ONCE + Counter({"model lines 1": 1})


@pytest.mark.parametrize(
    ("trouble", "pages", "once", "lost"),
    [
        ("stalls", 9, ONCE, "model lines 1"),
        # Two parts of 4 pages are cut off and read again in halves: a second round to replay.
        ("cut off", 8, CUT_OFF, "model lines 2"),
    ],
)
async def test_a_worker_that_dies_loses_only_the_part_it_was_reading(
    hatchet: Hatchet, tmp_path: Path, trouble: str, pages: int, once: Counter[str], lost: str
) -> None:
    document = _document(tmp_path, _pdf(pages), trouble)
    worker = Worker(hatchet, tmp_path)
    await worker.start()
    try:
        run = asyncio.create_task(_extract(hatchet, document))
        async with asyncio.timeout(60):
            while _calls(tmp_path) != once:  # noqa: ASYNC110 - written by another process
                await asyncio.sleep(0.2)
        await asyncio.sleep(2)  # the parts that were read are stored
        worker.kill()
        await worker.start()
        output = await asyncio.wait_for(run, timeout=240)
    finally:
        worker.kill()
    assert _rows(tmp_path, output) == [{"label": "CB"}] * pages
    assert _calls(tmp_path) == once + Counter({lost: 1})


async def test_a_refused_document_keeps_the_type_core_does_not_charge_for(
    hatchet: Hatchet, tmp_path: Path
) -> None:
    document = _document(tmp_path, b"not a document")
    worker = Worker(hatchet, tmp_path)
    await worker.start()
    try:
        with pytest.raises((TaskRunError, FailedTaskRunExceptionGroup)) as caught:
            await asyncio.wait_for(_extract(hatchet, document), timeout=120)
    finally:
        worker.kill()
    error = caught.value
    errors = error.exceptions if isinstance(error, FailedTaskRunExceptionGroup) else [error]
    assert {one.exc_type for one in errors} == {IDP_DOCUMENT_REFUSED_ERROR}
    assert "could not be opened" in errors[0].exc
    assert not _calls(tmp_path)


async def test_cancelling_a_run_stops_the_reading_it_started(
    hatchet: Hatchet, tmp_path: Path
) -> None:
    # Audit 2026-12-15: after a case was cancelled, its four documents were read to the end.
    document = _document(tmp_path, _pdf(9), "stalls")
    worker = Worker(hatchet, tmp_path)
    await worker.start()
    try:
        run = await _stub(hatchet).aio_run(
            document, wait_for_result=False, additional_metadata=dispatch_label()
        )
        async with asyncio.timeout(60):
            while _calls(tmp_path) != ONCE:  # noqa: ASYNC110 - written by another process
                await asyncio.sleep(0.2)
        await hatchet.runs.aio_cancel(run.workflow_run_id)
        await cancel_started_runs(hatchet.runs, run.workflow_run_id)
        async with asyncio.timeout(60):
            while await _unfinished(hatchet):  # noqa: ASYNC110 - asked of the engine
                await asyncio.sleep(0.5)
    finally:
        worker.kill()
    assert _calls(tmp_path) == ONCE


async def _unfinished(hatchet: Hatchet) -> list[str]:
    runs = await hatchet.runs.aio_list(only_tasks=True, include_payloads=False)
    return [run.display_name for run in runs if run.status in ("QUEUED", "RUNNING")]
