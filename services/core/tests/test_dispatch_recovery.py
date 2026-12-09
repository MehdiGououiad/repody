"""The recovery cron starts queued runs one by one; a run that can't start fails, not blocks."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

from hatchet_sdk import Context
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import CaseRef
from repody_core import worker
from repody_core.app.pipelines import acknowledge_dispatch
from repody_core.infra import db
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import (
    FraudScanStage,
    PipelineStageRecord,
    PipelineStatusUpdate,
    PipelineTaskInput,
)

TASK_CONTEXT = MagicMock(spec=Context)  # the tasks under test never read it


class _Dispatcher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.started: list[str] = []
        self.cancelled: list[str] = []

    async def dispatch_pipeline(self, task_input: PipelineTaskInput) -> str:
        if self.fail:
            raise ConnectionError("Hatchet is unreachable")
        self.started.append(task_input.pipeline_run_id)
        return f"hatchet-{task_input.pipeline_run_id}"

    async def cancel_pipeline(self, hatchet_run_id: str) -> None:
        self.cancelled.append(hatchet_run_id)


async def _queued(store: SqlCoreStore, pipeline_id: str) -> None:
    case = await store.create_case(
        case_id=f"case-{pipeline_id}", actor_sub="maker", request=CreateCaseRequest()
    )
    stage = FraudScanStage()
    await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case.id,
        stages=[stage.model_dump(mode="json")],
        actor_sub="maker",
        account_id=None,
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=pipeline_id, case=CaseRef(case_id=case.id), stages=[stage]
        ),
    )


async def _status(session: AsyncSession, pipeline_id: str) -> tuple[Any, ...]:
    row = await session.execute(
        text("SELECT status, dispatch_attempts, hatchet_run_id FROM pipeline_runs WHERE id = :id"),
        {"id": pipeline_id},
    )
    return tuple(row.one())


async def _run_cron(dispatcher: _Dispatcher, store: SqlCoreStore) -> None:
    for pipeline_id, payload in await store.pending_pipeline_dispatches(20):
        await worker._redispatch(dispatcher, pipeline_id, payload)


async def test_a_queued_run_is_started(core_store: SqlCoreStore, db_session: AsyncSession) -> None:
    await _queued(core_store, "pipe-ok")
    dispatcher = _Dispatcher()
    await _run_cron(dispatcher, core_store)
    assert dispatcher.started == ["pipe-ok"]
    db_session.expire_all()
    assert await _status(db_session, "pipe-ok") == ("queued", 0, "hatchet-pipe-ok")


async def test_a_late_dispatch_is_cancelled_and_cannot_start(core_store: SqlCoreStore) -> None:
    await _queued(core_store, "pipe-cancelled")
    await core_store.cancel_pipeline_run("pipe-cancelled", account=None, actor_sub="maker")

    dispatcher = _Dispatcher()
    run = await acknowledge_dispatch(core_store, dispatcher, "pipe-cancelled", "hatchet-late")
    assert run.status == "cancelled"
    assert run.hatchet_run_id is None
    assert dispatcher.cancelled == ["hatchet-late"]
    assert await core_store.record_dispatch_failure(run.id, max_attempts=1) == 0
    receipt = await worker.record_pipeline_status(
        PipelineStatusUpdate(pipeline_id=run.id, account_id=None, status="running"), TASK_CONTEXT
    )
    assert not receipt.accepted


async def test_another_dispatch_does_not_replace_the_first(core_store: SqlCoreStore) -> None:
    await _queued(core_store, "pipe-repeat")
    dispatcher = _Dispatcher()
    await acknowledge_dispatch(core_store, dispatcher, "pipe-repeat", "hatchet-first")
    run = await acknowledge_dispatch(core_store, dispatcher, "pipe-repeat", "hatchet-repeat")
    assert run.hatchet_run_id == "hatchet-first"
    assert dispatcher.cancelled == ["hatchet-repeat"]


async def test_worker_claims_pipeline_before_dispatch_acknowledgement(
    core_store: SqlCoreStore,
) -> None:
    await _queued(core_store, "pipe-claim")
    update = PipelineStatusUpdate(
        pipeline_id="pipe-claim",
        account_id=None,
        status="running",
        hatchet_run_id="hatchet-owner",
    )
    assert (await worker.record_pipeline_status(update, TASK_CONTEXT)).accepted
    duplicate = update.model_copy(update={"hatchet_run_id": "hatchet-duplicate"})
    assert not (await worker.record_pipeline_status(duplicate, TASK_CONTEXT)).accepted
    run = await core_store.get_pipeline_run("pipe-claim", account=None)
    assert run is not None
    assert run.hatchet_run_id == "hatchet-owner"


async def test_concurrent_stage_writes_return_one_immutable_receipt(
    core_store: SqlCoreStore,
) -> None:
    await _queued(core_store, "pipe-receipt")

    async def write_stage(value: int) -> dict[str, Any]:
        async with db.system_session() as session:
            record = PipelineStageRecord(
                pipeline_id="pipe-receipt",
                case_id="case-pipe-receipt",
                account_id=None,
                stage_index=0,
                stage_kind="idp_documents",
                output={"pages_processed": value},
            )
            result = await SqlCoreStore(session).record_stage_result(record)
            return result.model_dump()

    first, second = await asyncio.gather(write_stage(1), write_stage(2))
    assert first == second
    await core_store.set_pipeline_status("pipe-receipt", "done")
    assert await write_stage(3) == first


async def test_an_invalid_input_fails_its_run_and_the_next_one_still_starts(
    core_store: SqlCoreStore, db_session: AsyncSession
) -> None:
    await _queued(core_store, "pipe-bad")
    await _queued(core_store, "pipe-next")
    await db_session.execute(
        text("""UPDATE pipeline_runs SET dispatch_input = '{"case": 1}' WHERE id = 'pipe-bad'""")
    )
    await db_session.commit()
    dispatcher = _Dispatcher()
    await _run_cron(dispatcher, core_store)
    assert dispatcher.started == ["pipe-next"]
    db_session.expire_all()
    assert (await _status(db_session, "pipe-bad"))[0] == "failed"


async def test_a_run_hatchet_keeps_refusing_fails_after_the_last_attempt(
    core_store: SqlCoreStore, db_session: AsyncSession
) -> None:
    await _queued(core_store, "pipe-down")
    dispatcher = _Dispatcher(fail=True)
    for _ in range(worker.MAX_DISPATCH_ATTEMPTS - 1):
        await _run_cron(dispatcher, core_store)
    db_session.expire_all()
    assert await _status(db_session, "pipe-down") == (
        "queued",
        worker.MAX_DISPATCH_ATTEMPTS - 1,
        None,
    )
    await _run_cron(dispatcher, core_store)
    db_session.expire_all()
    assert (await _status(db_session, "pipe-down"))[0] == "failed"
    assert await core_store.pending_pipeline_dispatches(20) == []
