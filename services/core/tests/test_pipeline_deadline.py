"""A pipeline run has one deadline: no agent stage starts after it."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from repody_common.contracts import CaseRef, FraudScanInput, FraudScanOutput
from repody_core.worker import DeadlineInvoker, PipelineDeadlineExceededError

_START = datetime(2026, 12, 4, tzinfo=UTC)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    async def aio_now(self) -> datetime:
        return self.now


class _Agents:
    def __init__(self) -> None:
        self.calls = 0

    async def run_fraud_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        self.calls += 1
        return FraudScanOutput(analysis_id="frd-1", risk_score=0, severity="clean")


async def test_a_stage_runs_before_the_deadline_and_is_refused_after() -> None:
    clock, agents = _Clock(_START), _Agents()
    invoker = DeadlineInvoker(agents, clock, _START + timedelta(hours=1))  # type: ignore[arg-type]
    scan: Any = FraudScanInput(case=CaseRef(case_id="c1"), artifacts=[])

    await invoker.run_fraud_scan(scan)
    clock.now = _START + timedelta(hours=1)
    with pytest.raises(PipelineDeadlineExceededError):
        await invoker.run_fraud_scan(scan)
    assert agents.calls == 1
