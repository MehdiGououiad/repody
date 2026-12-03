"""Every Checker decision's Hatchet event is pushed, even when the first push fails."""

from repody_common.contracts import FourEyesApprovalEvent
from repody_core.app import approvals, cases
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.approvals import (
    CheckerDecisionRequest,
    CreateApprovalRequest,
    MakerSubmitRequest,
)
from repody_core.schemas.cases import CreateCaseRequest


class _Publisher:
    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.pushed: list[FourEyesApprovalEvent] = []

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        if self.fail:
            raise ConnectionError("Hatchet is unreachable")
        self.pushed.append(event)


async def _decided(store: SqlCoreStore, publisher: _Publisher) -> str:
    case = await cases.create_case(
        store, actor_sub="maker", account_id=None, request=CreateCaseRequest()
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
        request=CheckerDecisionRequest(decision="approved"),
    )
    return task.id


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
