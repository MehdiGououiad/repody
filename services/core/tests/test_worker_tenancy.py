"""Per-run worker tasks act inside the run's account: RLS hides every other account's rows."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest
from hatchet_sdk import Context, NonRetryableError

from repody_common.contracts import CaseRef
from repody_common.ids import new_id
from repody_core.app.approvals import resolve_pipeline_approval
from repody_core.app.ports import CoreStore
from repody_core.infra.uow import SqlUnitOfWork
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import (
    PipelineApprovalRequest,
    PipelineStatusUpdate,
    PipelineTaskInput,
)
from repody_core.worker import read_pipeline_approval, record_pipeline_status

TASK_CONTEXT = MagicMock(spec=Context)  # the tasks under test never read it
OWNER = "client-owner"
OTHER = "client-other"


async def _owned_run(store: CoreStore) -> tuple[str, str]:
    case_id, pipeline_id = new_id("case"), new_id("pipe")
    await store.create_case(
        case_id=case_id, actor_sub="maker", request=CreateCaseRequest(account_id=OWNER)
    )
    await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case_id,
        stages=[],
        actor_sub="maker",
        account_id=OWNER,
        credit_holds={},
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=pipeline_id, case=CaseRef(case_id=case_id, account_id=OWNER)
        ),
    )
    return case_id, pipeline_id


async def test_a_status_write_for_another_account_finds_no_run(core_store: CoreStore) -> None:
    _, pipeline_id = await _owned_run(core_store)

    with pytest.raises(NonRetryableError):
        await record_pipeline_status(
            PipelineStatusUpdate(pipeline_id=pipeline_id, account_id=OTHER, status="failed"),
            TASK_CONTEXT,
        )
    run = await core_store.get_pipeline_run(pipeline_id, account=None)
    assert run is not None
    assert run.status == "queued"

    receipt = await record_pipeline_status(
        PipelineStatusUpdate(pipeline_id=pipeline_id, account_id=OWNER, status="running"),
        TASK_CONTEXT,
    )
    assert receipt.accepted


async def test_an_approval_cannot_be_opened_on_another_accounts_case(
    core_store: CoreStore,
) -> None:
    case_id, pipeline_id = await _owned_run(core_store)
    await core_store.set_pipeline_status(pipeline_id, "running")
    approval_id = f"{pipeline_id}:review:0"

    def request(account_id: str) -> PipelineApprovalRequest:
        return PipelineApprovalRequest(
            approval_id=approval_id,
            case_id=case_id,
            account_id=account_id,
            stage_name="four_eyes",
            initial_payload={"total": "1"},
        )

    assert (await read_pipeline_approval(request(OTHER), TASK_CONTEXT)).status == "invalid"
    assert await core_store.get_approval(approval_id) is None

    state = await read_pipeline_approval(request(OWNER), TASK_CONTEXT)
    assert state.status == "waiting_maker"


async def test_concurrent_checkpoint_delivery_creates_one_audit_event(
    core_store: CoreStore,
) -> None:
    case_id, pipeline_id = await _owned_run(core_store)
    await core_store.set_pipeline_status(pipeline_id, "running")
    request = PipelineApprovalRequest(
        approval_id=f"{pipeline_id}:review:0",
        case_id=case_id,
        account_id=OWNER,
        stage_name="four_eyes",
        initial_payload={"total": "1"},
    )
    first, second = await asyncio.gather(
        read_pipeline_approval(request, TASK_CONTEXT),
        read_pipeline_approval(request, TASK_CONTEXT),
    )
    assert first == second
    assert first.status == "waiting_maker"
    assert first.linked
    assert first.payload_snapshot is None
    events = await core_store.list_audit_events(account_id=OWNER, case_id=case_id)
    assert [e.resource_id for e in events if e.action == "approval.created"] == [
        request.approval_id
    ]


async def test_interrupted_open_rolls_back_the_review_and_audit(
    core_store: CoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_id, pipeline_id = await _owned_run(core_store)
    await core_store.set_pipeline_status(pipeline_id, "running")
    request = PipelineApprovalRequest(
        approval_id=f"{pipeline_id}:review:0",
        case_id=case_id,
        account_id=OWNER,
        stage_name="review",
        initial_payload={},
    )

    async def interrupted_open() -> None:
        async with SqlUnitOfWork(tenant_id=OWNER) as worker:
            insert = worker.approvals.create_approval

            async def interrupt(**kwargs: Any) -> None:
                await insert(**kwargs)
                assert await core_store.get_approval(request.approval_id) is None
                raise RuntimeError("interrupted")

            monkeypatch.setattr(worker.approvals, "create_approval", interrupt)
            await resolve_pipeline_approval(worker, request)

    with pytest.raises(RuntimeError, match="interrupted"):
        await interrupted_open()
    assert await core_store.get_approval(request.approval_id) is None
    events = await core_store.list_audit_events(account_id=OWNER, case_id=case_id)
    assert all(event.action != "approval.created" for event in events)
    assert (await read_pipeline_approval(request, TASK_CONTEXT)).linked


@pytest.mark.parametrize("order", ["cancel_first", "open_first", "concurrent"])
async def test_cancellation_cannot_leave_a_signable_checkpoint(
    core_store: CoreStore, order: str
) -> None:
    case_id, pipeline_id = await _owned_run(core_store)
    await core_store.set_pipeline_status(pipeline_id, "running")
    request = PipelineApprovalRequest(
        approval_id=f"{pipeline_id}:review:0",
        case_id=case_id,
        account_id=OWNER,
        stage_name="review",
        initial_payload={"total": 1},
    )

    async def cancel() -> None:
        await core_store.cancel_pipeline_run(pipeline_id, account=OWNER, actor_sub="maker")

    # read_pipeline_approval opens its own account-scoped session, separate from the caller.
    if order == "cancel_first":
        await cancel()
    elif order == "open_first":
        assert (await read_pipeline_approval(request, TASK_CONTEXT)).linked
        run = await core_store.get_pipeline_run(pipeline_id, account=OWNER)
        assert run is not None
        assert (run.status, run.latest_approval_id) == ("waiting_approval", request.approval_id)
        await cancel()
    else:
        await asyncio.gather(read_pipeline_approval(request, TASK_CONTEXT), cancel())

    assert (await read_pipeline_approval(request, TASK_CONTEXT)).status == "invalid"
    task = await core_store.get_approval(request.approval_id)
    if order == "cancel_first":
        assert task is None
    if task is not None:
        assert task.status == "cancelled"
        lookup = request.model_copy(update={"initial_payload": None})
        assert (await read_pipeline_approval(lookup, TASK_CONTEXT)).status == "invalid"
    events = await core_store.list_audit_events(account_id=OWNER, case_id=case_id)
    actions = [event.action for event in events if event.resource_id == request.approval_id]
    assert sorted(actions) == (["approval.cancelled", "approval.created"] if task else [])
