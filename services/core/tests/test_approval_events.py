"""Every Checker decision's Hatchet event is pushed, even when the first push fails."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from hatchet_sdk import Context

from repody_common.contracts import CaseRef, FourEyesApprovalEvent, FourEyesDecision
from repody_core import worker
from repody_core.app import approvals, cases
from repody_core.app.ports import EventPublisher
from repody_core.infra import queue
from repody_core.infra.repos.approvals import ApprovalsRepo
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.approvals import (
    CheckerDecisionRequest,
    CreateApprovalRequest,
    MakerSubmitRequest,
)
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import PipelineTaskInput


class _Publisher:
    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.pushed: list[FourEyesApprovalEvent] = []

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        if self.fail:
            raise ConnectionError("Hatchet is unreachable")
        self.pushed.append(event)


async def _decided(
    store: SqlCoreStore,
    publisher: EventPublisher,
    decision: FourEyesDecision = "approved",
    *,
    pipeline_id: str | None = None,
) -> str:
    case = await cases.create_case(
        store, actor_sub="maker", account_id=None, request=CreateCaseRequest()
    )
    if pipeline_id is not None:
        await store.create_pipeline_run(
            pipeline_id=pipeline_id,
            case_id=case.id,
            stages=[],
            actor_sub="maker",
            account_id=None,
            credit_holds={},
            dispatch_input=PipelineTaskInput(
                pipeline_run_id=pipeline_id, case=CaseRef(case_id=case.id)
            ),
        )
    task = await approvals.create_approval(
        store,
        actor_sub="system",
        account_id=None,
        request=CreateApprovalRequest(case_id=case.id, stage_name="gate"),
    )
    await approvals.submit_maker_review(
        store,
        approval_id=task.id,
        maker_sub="maker",
        account_id=None,
        request=MakerSubmitRequest(),
    )
    await approvals.submit_checker_decision(
        store,
        publisher,
        approval_id=task.id,
        checker_sub="checker",
        account_id=None,
        request=CheckerDecisionRequest(decision=decision, note="Checked"),
    )
    return task.id


async def test_disabled_publisher_leaves_decision_for_recovery(
    core_store: SqlCoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = MagicMock(hatchet_enabled=False)
    monkeypatch.setattr(queue, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    client = MagicMock()
    client.events.aio_push = AsyncMock()
    monkeypatch.setattr(queue, "hatchet", lambda: client)
    approval_id = await _decided(core_store, queue.HatchetEventPublisher())
    await worker.recover_dispatches(None, MagicMock(spec=Context))
    client.events.aio_push.assert_not_awaited()
    [pending] = await core_store.pending_decision_events(10)
    assert pending.approval_id == approval_id

    settings.hatchet_enabled = True
    await worker.recover_dispatches(None, MagicMock(spec=Context))
    client.events.aio_push.assert_awaited_once_with(
        event_key=queue.APPROVAL_DECIDED_EVENT,
        scope=approval_id,
        payload=pending.model_dump(mode="json"),
    )
    assert await core_store.pending_decision_events(10) == []


async def test_lost_acknowledgement_redelivers_the_committed_decision(
    core_store: SqlCoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _decided(core_store, _Publisher(fail=True))
    [event] = await core_store.pending_decision_events(10)
    publisher = _Publisher(fail=False)
    with monkeypatch.context() as patch:
        patch.setattr(
            ApprovalsRepo, "mark_decision_event_pushed", AsyncMock(side_effect=ConnectionError)
        )
        await worker._deliver_decision(publisher, event)

    await worker._recover_decisions(publisher)
    assert publisher.pushed == [event, event]
    assert await core_store.pending_decision_events(10) == []


async def test_slow_decision_does_not_block_dispatch_and_cancellation_keeps_it_pending(
    core_store: SqlCoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval_id = await _decided(core_store, _Publisher(fail=True))
    queued_case = await cases.create_case(
        core_store, actor_sub="maker", account_id=None, request=CreateCaseRequest()
    )
    await core_store.create_pipeline_run(
        pipeline_id="queued",
        case_id=queued_case.id,
        stages=[],
        actor_sub="maker",
        account_id=None,
        credit_holds={},
        dispatch_input=PipelineTaskInput(
            pipeline_run_id="queued", case=CaseRef(case_id=queued_case.id)
        ),
    )
    started = asyncio.Event()
    dispatched = asyncio.Event()

    async def slow_push(_event: FourEyesApprovalEvent) -> None:
        started.set()
        await asyncio.Event().wait()

    async def dispatch(item: PipelineTaskInput) -> None:
        assert item.pipeline_run_id == "queued"
        await started.wait()
        dispatched.set()

    gateway = MagicMock(publish_approval_decision=slow_push, dispatch_pipeline=dispatch)
    monkeypatch.setattr(worker, "HatchetEventPublisher", lambda: gateway)
    monkeypatch.setattr(worker, "get_settings", lambda: MagicMock(hatchet_enabled=True))
    async with asyncio.TaskGroup() as group:
        task = group.create_task(worker.recover_dispatches(None, MagicMock(spec=Context)))
        await asyncio.wait_for(dispatched.wait(), timeout=3)
        task.cancel()
    assert task.cancelled()
    [pending] = await core_store.pending_decision_events(10)
    assert pending.approval_id == approval_id


async def test_a_pushed_decision_leaves_nothing_pending(core_store: SqlCoreStore) -> None:
    publisher = _Publisher(fail=False)
    approval_id = await _decided(core_store, publisher)
    assert [e.approval_id for e in publisher.pushed] == [approval_id]
    assert await core_store.pending_decision_events(10) == []


async def test_a_failed_push_stays_pending_until_the_cron_pushes_it(
    core_store: SqlCoreStore,
) -> None:
    approval_id = await _decided(core_store, _Publisher(fail=True))

    pending = await core_store.pending_decision_events(10)
    assert [(e.approval_id, e.decision, e.maker_sub, e.checker_sub) for e in pending] == [
        (approval_id, "approved", "maker", "checker")
    ]
    await core_store.mark_decision_event_pushed(approval_id, pending[0].decided_at)
    assert await core_store.pending_decision_events(10) == []


async def test_cancelled_return_does_not_block_recovery_of_other_decisions(
    core_store: SqlCoreStore,
) -> None:
    offline = _Publisher(fail=True)
    returned = await _decided(core_store, offline, "returned_to_maker", pipeline_id="run")
    [event] = await core_store.pending_decision_events(1)
    assert event.approval_id == returned
    await core_store.set_pipeline_status("run", "waiting_approval", latest_approval_id=returned)
    await core_store.cancel_pipeline_run("run", account=None, actor_sub="maker")
    closed = await core_store.get_approval(returned)
    assert closed is not None
    assert closed.status == "cancelled"
    assert closed.checker_decided_at == event.decided_at

    next_id = await _decided(core_store, offline)
    [pending] = await core_store.pending_decision_events(1)
    assert pending.approval_id == next_id
