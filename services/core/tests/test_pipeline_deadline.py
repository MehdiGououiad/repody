"""A pipeline run has one deadline: no agent stage starts after it."""

from datetime import UTC, datetime, timedelta

import pytest

from repody_common.contracts import ArtifactRef, FraudInspectFileInput, FraudInspectFileOutput
from repody_core.worker import DeadlineInvoker, PipelineDeadlineExceededError

_START = datetime(2026, 12, 4, tzinfo=UTC)
_SOURCE = ArtifactRef(
    artifact_id="art-1",
    module="core",
    kind="source_document",
    storage_key="cases/c1/doc.pdf",
    sha256="a" * 64,
    mime_type="application/pdf",
    byte_size=128,
)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    async def aio_now(self) -> datetime:
        return self.now


class _Agents:
    def __init__(self) -> None:
        self.calls = 0

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str | None
    ) -> list[FraudInspectFileOutput]:
        self.calls += 1
        return [
            FraudInspectFileOutput(
                source_artifact_id=item.source.artifact_id,
                file_sha256=item.source.sha256,
                policy_version="test",
            )
            for item in files
        ]


async def test_a_stage_runs_before_the_deadline_and_is_refused_after() -> None:
    clock, agents = _Clock(_START), _Agents()
    invoker = DeadlineInvoker(agents, clock, _START + timedelta(hours=1))  # type: ignore[arg-type]
    batch = [FraudInspectFileInput(source=_SOURCE)]

    await invoker.inspect_files(batch, stage_id="pipe:0")
    clock.now = _START + timedelta(hours=1)
    with pytest.raises(PipelineDeadlineExceededError):
        await invoker.inspect_files(batch, stage_id="pipe:1")
    assert agents.calls == 1
