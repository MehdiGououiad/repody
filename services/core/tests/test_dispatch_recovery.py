"""Dispatch recovery, cancellation redelivery and reconciliation of acknowledged runs."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from hatchet_sdk import Context
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import CaseRef
from repody_core import worker
from repody_core.app.pipelines import acknowledge_dispatch, cancel_pipeline
from repody_core.infra import db
from repody_core.infra.repos.pipelines import RunCheck
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import (
    FraudScanStage,
    PipelineApprovalRequest,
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


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    client = MagicMock()
    client.runs = AsyncMock()
    client.runs.aio_get.return_value.run = MagicMock(
        additional_metadata={"repody_dispatch": "label"}, created_at="2026-12-15T10:00:00Z"
    )
    monkeypatch.setattr(worker, "hatchet", lambda: client)
    return client.runs


async def _make_due(session: AsyncSession) -> None:
    await session.execute(text("UPDATE pipeline_runs SET hatchet_check_at = NULL"))
    await session.commit()


@pytest.mark.parametrize("cancel", [True, False])
async def test_unavailable_status_only_retries_explicit_cancellations(
    engine: AsyncMock, cancel: bool
) -> None:
    engine.aio_get_status.side_effect = ConnectionError()
    check = RunCheck("p", None, "target", cancel)
    with pytest.raises(ConnectionError):
        await worker._reconcile_run(check)
    if cancel:
        engine.aio_cancel.assert_awaited_once_with("target")
    else:
        engine.aio_cancel.assert_not_awaited()


async def test_cancel_is_retried_until_terminal_even_after_a_lost_reply(
    core_store: SqlCoreStore, db_session: AsyncSession, engine: AsyncMock
) -> None:
    await _queued(core_store, "p")
    dispatcher = AsyncMock()
    dispatcher.cancel_pipeline.side_effect = ConnectionError()
    await acknowledge_dispatch(core_store, dispatcher, "p", "owner")
    await cancel_pipeline(
        core_store, dispatcher, pipeline_id="p", account_id=None, actor_sub="maker"
    )
    dispatcher.cancel_pipeline.assert_awaited_once_with("owner")
    engine.aio_get_status.side_effect = ["RUNNING", "QUEUED", "CANCELLED"]
    engine.aio_cancel.side_effect = [TimeoutError(), None]
    for _ in range(3):
        await worker.reconcile_runs(None, TASK_CONTEXT)
        await _make_due(db_session)
    assert engine.aio_cancel.await_count == 2
    # Once the run is over, whatever it started is cancelled too.
    [cancelled] = engine.aio_bulk_cancel.await_args_list
    assert cancelled.args[0].filters.additional_metadata == {"repody_dispatch": "label"}
    assert await core_store.pipelines.claim_run_checks(10) == []
    assert await _status(db_session, "p") == ("cancelled", 0, "owner")


async def test_duplicate_and_late_targets_are_independent_of_the_owner(
    core_store: SqlCoreStore, db_session: AsyncSession
) -> None:
    await _queued(core_store, "p")
    dispatcher = _Dispatcher()
    for target in ("owner", "duplicate", "duplicate"):
        await acknowledge_dispatch(core_store, dispatcher, "p", target)
    repo = core_store.pipelines
    assert await repo.claim_run_checks(1) == [
        RunCheck("p", None, "duplicate", True),
        RunCheck("p", None, "owner", False),
    ]
    assert await repo.claim_run_checks(1) == []
    await core_store.cancel_pipeline_run("p", account=None, actor_sub="maker")
    await acknowledge_dispatch(core_store, dispatcher, "p", "late")
    await repo.confirm_cancellation("p", "duplicate")
    assert await repo.claim_run_checks(1) == [RunCheck("p", None, "owner", True)]
    await _make_due(db_session)
    assert await repo.claim_run_checks(1) == [RunCheck("p", None, "late", True)]


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("QUEUED", "running"),
        ("RUNNING", "running"),
        ("FAILED", "failed"),
        ("CANCELLED", "cancelled"),
        ("COMPLETED", "failed"),
    ],
)
async def test_reconciliation_never_invents_a_success(
    core_store: SqlCoreStore,
    db_session: AsyncSession,
    engine: AsyncMock,
    remote: str,
    expected: str,
) -> None:
    await _queued(core_store, "p")
    await core_store.set_pipeline_status("p", "running", hatchet_run_id="owner")
    await _make_due(db_session)
    engine.aio_get_status.return_value = remote
    await worker.reconcile_runs(None, TASK_CONTEXT)
    engine.aio_get_status.assert_awaited_once_with("owner")
    engine.aio_cancel.assert_not_awaited()
    assert await _status(db_session, "p") == (expected, 0, "owner")


async def test_failed_owner_closes_a_parked_review_once(
    core_store: SqlCoreStore, db_session: AsyncSession, engine: AsyncMock
) -> None:
    await _queued(core_store, "parked")
    await core_store.set_pipeline_status("parked", "running", hatchet_run_id="owner")
    request = PipelineApprovalRequest(
        approval_id="parked:review:0",
        case_id="case-parked",
        account_id=None,
        stage_name="four_eyes",
        initial_payload={"amount": 7},
    )
    assert (await worker.read_pipeline_approval(request, TASK_CONTEXT)).linked
    engine.aio_get_status.return_value = "FAILED"
    for _ in range(2):
        await _make_due(db_session)
        await worker.reconcile_runs(None, TASK_CONTEXT)
    engine.aio_get_status.assert_awaited_once_with("owner")
    assert await _status(db_session, "parked") == ("failed", 0, "owner")
    approval = await core_store.get_approval(request.approval_id)
    assert approval is not None
    assert approval.status == "cancelled"


async def test_failed_lookup_is_isolated_and_concurrent_completion_wins(
    core_store: SqlCoreStore, db_session: AsyncSession, engine: AsyncMock
) -> None:
    for name in ("unreachable", "completed", "failed"):
        await _queued(core_store, name)
        await core_store.set_pipeline_status(name, "running", hatchet_run_id=name)
    await _make_due(db_session)

    async def lookup(run_id: str) -> str:
        if run_id == "unreachable":
            raise ConnectionError()
        if run_id == "completed":
            await core_store.set_pipeline_status(run_id, "done", hatchet_run_id=run_id)
        return "FAILED"

    engine.aio_get_status.side_effect = lookup
    await worker.reconcile_runs(None, TASK_CONTEXT)
    for name, expected in (("unreachable", "running"), ("completed", "done"), ("failed", "failed")):
        assert await _status(db_session, name) == (expected, 0, name)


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
