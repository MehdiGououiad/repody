"""Deleting a case: its rows go at once, its runs and files soon after, and the audit trail stays."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from hatchet_sdk import Context
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import ArtifactRef, CaseRef
from repody_core import worker
from repody_core.api.deps import get_case_storage, get_store, optional_user
from repody_core.app.approvals import verify_stored_audit_chain
from repody_core.app.pipelines import acknowledge_dispatch
from repody_core.app.ports import CaseArtifactStorage
from repody_core.domain.errors import NotFoundError
from repody_core.domain.identity import CoreUser
from repody_core.infra.repository import SqlCoreStore
from repody_core.main import create_app
from repody_core.schemas.cases import ArtifactCreate, CaseResponse, CreateCaseRequest
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.schemas.pipelines import FraudScanStage, PipelineStageRecord, PipelineTaskInput

TASK_CONTEXT = MagicMock(spec=Context)
ACCOUNT = "client-atlas"


async def _case(store: SqlCoreStore, case_id: str, *, run: str | None = "running") -> CaseResponse:
    """A case with a document, a run and what the run recorded."""
    document = ArtifactCreate(
        storage_key=f"cases/{case_id}/0/id.png", sha256="a" * 64, mime_type="image/png", byte_size=1
    )
    case = await store.create_case(
        case_id=case_id,
        actor_sub="maker",
        request=CreateCaseRequest(account_id=ACCOUNT, artifacts=[document]),
    )
    if run is None:
        return case
    pipeline_id, stage = f"pipe-{case_id}", FraudScanStage()
    await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case_id,
        stages=[stage.model_dump(mode="json")],
        actor_sub="maker",
        account_id=ACCOUNT,
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=pipeline_id,
            case=CaseRef(case_id=case_id, account_id=ACCOUNT),
            stages=[stage],
        ),
    )
    await store.set_pipeline_hatchet_run(pipeline_id=pipeline_id, hatchet_run_id=f"h-{case_id}")
    source = case.artifacts[0].id
    await store.record_stage_result(
        PipelineStageRecord(
            pipeline_id=pipeline_id,
            case_id=case_id,
            account_id=ACCOUNT,
            stage_index=0,
            stage_kind=stage.kind,
            status="completed",
            output={"name": "private"},
            generated_artifacts=[
                ArtifactRef(
                    artifact_id=f"old-{case_id}",
                    module="fraud",
                    kind="page_preview",
                    storage_key=f"fraud/old-layout/{source}/page.webp",
                    bucket="audit-documents",
                    sha256="b" * 64,
                    mime_type="image/webp",
                    byte_size=1,
                    source_artifact_id=source,
                )
            ],
        )
    )
    await store.create_approval(
        approval_id=f"appr-{case_id}",
        case_id=case_id,
        stage_name="four_eyes_gate",
        payload_snapshot={"name": "private"},
        payload_sha256="c" * 64,
        actor_sub="maker",
        account_id=ACCOUNT,
    )
    if run == "done":
        await store.set_pipeline_status(pipeline_id, "done", hatchet_run_id=f"h-{case_id}")
    return case


async def _call(store: SqlCoreStore, storage: Any, role: str, client: str, method: str, path: str):
    app = create_app()
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_case_storage] = lambda: storage
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        subject="boss", roles=frozenset({role}), client=client
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        return await http.request(method, path)


def _engine(monkeypatch: pytest.MonkeyPatch, status: str) -> MagicMock:
    runs = MagicMock(aio_get_status=AsyncMock(return_value=status), aio_cancel=AsyncMock())
    monkeypatch.setattr(worker, "hatchet", lambda: MagicMock(runs=runs))
    runs.children = AsyncMock()
    monkeypatch.setattr(worker, "cancel_started_runs", runs.children)
    return runs


async def _age(session: AsyncSession, age: timedelta) -> None:
    """Let ``age`` pass for the deleted case."""
    await session.execute(
        text(
            "UPDATE deleted_cases SET deleted_at = deleted_at - CAST(:age AS interval),"
            " runs_stopped_at = runs_stopped_at - CAST(:age AS interval)"
        ),
        {"age": age},
    )
    await session.commit()


async def _count(session: AsyncSession, table: str) -> int:
    return (await session.scalar(text(f"SELECT count(*) FROM {table}"))) or 0  # noqa: S608


async def test_an_administrator_deletes_a_case_and_its_files(
    core_store: SqlCoreStore,
    core_storage: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = await _case(core_store, "gone")
    kept = await _case(core_store, "kept", run="done")
    for item in (case, kept):
        source = item.artifacts[0].id
        for key in (
            f"cases/{item.id}/0/id.png",
            f"cases/{item.id}/rules/r.json",
            f"idp-reports/{source}/never-recorded.json",
            f"fraud/{source}/policy/page.webp",
            f"fraud/old-layout/{source}/page.webp",
        ):
            await core_storage.put(key, b"x", "image/png")

    call = (core_store, core_storage)
    path = f"/v1/cases/{case.id}"
    for role, client, expected in (("operator", ACCOUNT, 403), ("admin", "client-other", 404)):
        assert (await _call(*call, role, client, "DELETE", path)).status_code == expected
    assert (await _call(*call, "admin", ACCOUNT, "DELETE", path)).status_code == 204
    for method in ("GET", "DELETE"):
        assert (await _call(*call, "admin", ACCOUNT, method, path)).status_code == 404

    for table in (
        "cases",
        "artifacts",
        "pipeline_runs",
        "pipeline_stage_results",
        "approval_tasks",
    ):
        rows = 2 if table == "artifacts" else 1  # the kept case's
        assert await _count(db_session, table) == rows, table
    await db_session.commit()

    # The run is stopped first, however long that takes; then its last writes can land.
    monkeypatch.setattr(worker, "get_case_storage", lambda: core_storage)
    runs = _engine(monkeypatch, "RUNNING")
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    runs.aio_cancel.assert_awaited_once_with("h-gone")
    assert len(core_storage.objects) == 10
    await _age(db_session, timedelta(minutes=30))
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    assert len(core_storage.objects) == 10  # still running

    runs = _engine(monkeypatch, "CANCELLED")
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    runs.children.assert_awaited_once_with(runs, "h-gone")
    assert len(core_storage.objects) == 10  # the runs it started were only now told to stop
    source = case.artifacts[0].id
    await core_storage.put(f"idp-reports/{source}/last-write.json", b"x", "application/json")
    await _age(db_session, timedelta(minutes=3))
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    assert len(core_storage.objects) == 5
    assert not [key for _, key in core_storage.objects if "/gone/" in key or source in key]
    assert await _count(db_session, "deleted_cases") == 0

    events = await core_store.list_audit_events(account_id=ACCOUNT, case_id=case.id)
    actions = {event.action: event for event in events}
    assert actions["case.deleted"].actor_sub == "boss"
    assert actions["case.deleted"].detail == {"document_sha256": ["a" * 64]}
    assert actions["case.files_deleted"].detail == {"file_count": 6}
    assert "private" not in str([event.detail for event in events])
    assert (await verify_stored_audit_chain(core_store)).valid


async def test_a_storage_failure_is_retried_and_a_lost_run_does_not_keep_the_files(
    core_store: SqlCoreStore,
    core_storage: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = await _case(core_store, "gone")
    await core_storage.put("cases/gone/0/id.png", b"x", "image/png")
    await core_store.delete_case(case.id, account=ACCOUNT, actor_sub="boss")
    runs = _engine(monkeypatch, "RUNNING")
    runs.aio_get_status.side_effect = LookupError("unknown run")

    broken = AsyncMock(spec=CaseArtifactStorage, delete_prefix=AsyncMock(side_effect=OSError))
    monkeypatch.setattr(worker, "get_case_storage", lambda: broken)
    await _age(db_session, timedelta(hours=2))
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    await _age(db_session, timedelta(minutes=3))
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    assert await _count(db_session, "deleted_cases") == 1
    await db_session.commit()

    monkeypatch.setattr(worker, "get_case_storage", lambda: core_storage)
    await worker.clean_deleted_cases(None, TASK_CONTEXT)
    assert not core_storage.objects
    assert await _count(db_session, "deleted_cases") == 0


async def test_deleting_case_settles_started_extraction_holds_and_cancels_late_dispatch(
    core_store: SqlCoreStore,
) -> None:
    """CORE-03 & CORE-10(1): started holds debit on delete; unstarted holds release; late dispatch cancels."""
    account = "client-del-credits"
    await core_store.grant_credits(
        CreditGrantRequest(account_id=account, amount=10, note="seed"),
        request_key="grant-del-1",
        actor_sub="admin",
    )

    # 1. Started extraction hold (5 pages) must be settled on delete (no free GPU loop).
    started_case = await core_store.create_case(
        case_id="case-started",
        actor_sub="maker",
        request=CreateCaseRequest(account_id=account),
    )
    await core_store.create_pipeline_run(
        pipeline_id="pipe-started",
        case_id=started_case.id,
        stages=[],
        actor_sub="maker",
        account_id=account,
        credit_holds={0: 5},
        dispatch_input=PipelineTaskInput(
            pipeline_run_id="pipe-started",
            case=CaseRef(case_id=started_case.id, account_id=account),
        ),
    )
    assert await core_store.begin_credit_stage("pipe-started", 0)
    await core_store.delete_case(started_case.id, account=account, actor_sub="boss")
    [usage_after_started] = await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=10, offset=0
    )
    assert (
        usage_after_started.balance,
        usage_after_started.held,
        usage_after_started.available,
        usage_after_started.pages_charged,
    ) == (5, 0, 5, 5)

    # 2. Unstarted queued hold (3 pages) releases at 0 debit, and late acknowledge_dispatch cancels Hatchet.
    queued_case = await core_store.create_case(
        case_id="case-queued",
        actor_sub="maker",
        request=CreateCaseRequest(account_id=account),
    )
    await core_store.create_pipeline_run(
        pipeline_id="pipe-queued",
        case_id=queued_case.id,
        stages=[],
        actor_sub="maker",
        account_id=account,
        credit_holds={0: 3},
        dispatch_input=PipelineTaskInput(
            pipeline_run_id="pipe-queued", case=CaseRef(case_id=queued_case.id, account_id=account)
        ),
    )
    await core_store.delete_case(queued_case.id, account=account, actor_sub="boss")
    [usage_after_queued] = await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=10, offset=0
    )
    assert (usage_after_queued.balance, usage_after_queued.held, usage_after_queued.available) == (
        5,
        0,
        5,
    )

    dispatcher = MagicMock(cancel_pipeline=AsyncMock())
    with pytest.raises(NotFoundError):
        await acknowledge_dispatch(core_store, dispatcher, "pipe-queued", "hatchet-late-1")
    dispatcher.cancel_pipeline.assert_awaited_once_with("hatchet-late-1")
