"""The recovery cron starts queued runs one by one; a run that can't start fails, not blocks."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import CaseRef
from repody_core import worker
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import FraudScanStage, PipelineTaskInput


class _Dispatcher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.started: list[str] = []

    async def dispatch_pipeline(self, item: PipelineTaskInput) -> str:
        if self.fail:
            raise ConnectionError("Hatchet is unreachable")
        self.started.append(item.pipeline_run_id or "")
        return f"hatchet-{item.pipeline_run_id}"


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
        await worker._redispatch(dispatcher, pipeline_id, payload)  # type: ignore[arg-type]


async def test_a_queued_run_is_started(core_store: SqlCoreStore, db_session: AsyncSession) -> None:
    await _queued(core_store, "pipe-ok")
    dispatcher = _Dispatcher()
    await _run_cron(dispatcher, core_store)
    assert dispatcher.started == ["pipe-ok"]
    db_session.expire_all()
    assert await _status(db_session, "pipe-ok") == ("queued", 0, "hatchet-pipe-ok")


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
