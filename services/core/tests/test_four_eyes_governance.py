"""Regression tests for CORE-08 (Four-Eyes & workflow governance bypass) and CORE-09 (unapproved Maker edits)."""

from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from repody_common.ids import new_id
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.app.approvals import (
    create_approval,
    submit_checker_decision,
    submit_maker_review,
)
from repody_core.app.case_export import CaseSelection, write_case_export
from repody_core.domain.case_contents import CaseContents, HeadlineValue
from repody_core.domain.identity import CoreUser
from repody_core.infra.repository import SqlCoreStore
from repody_core.main import create_app
from repody_core.schemas.approvals import (
    CheckerDecisionRequest,
    CreateApprovalRequest,
    FieldOverrideInput,
    MakerSubmitRequest,
)
from repody_core.schemas.cases import ArtifactCreate, CreateCaseRequest
from repody_core.schemas.pipelines import PipelineApprovalRequest, PipelineStageRecord


def _app(
    core_gateway: Any,
    core_storage: Any,
    entitlements: Any,
    user_ref: list[CoreUser],
) -> Any:
    app = create_app()
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    app.dependency_overrides[optional_user] = lambda: user_ref[0]
    return app


def _adhoc_idp_stage(artifact_id: str) -> dict[str, Any]:
    return {
        "stages": [
            {
                "kind": "idp_documents",
                "documents": [
                    {
                        "artifact_id": artifact_id,
                        "template": {"id": "bypass", "markdownExtraction": True},
                    }
                ],
                "rules": [],
            }
        ]
    }


async def test_operator_cannot_bypass_checker_decision_or_mutate_approved_case(
    core_store: SqlCoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    account = "client-gov-1"
    operator = CoreUser("op-1", frozenset({"operator"}), account)
    checker = CoreUser("chk-1", frozenset({"checker"}), account)
    actor = [operator]
    app = _app(core_gateway, core_storage, entitlement_factory(("idp", "fraud")), actor)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Checker-rejected case cannot be overturned by ad-hoc POST /v1/cases/{id}/pipelines.
        rejected_id = new_id("case")
        rejected_case = await core_store.create_case(
            case_id=rejected_id,
            actor_sub=operator.subject,
            request=CreateCaseRequest(
                account_id=account,
                artifacts=[
                    ArtifactCreate(
                        storage_key=f"cases/{rejected_id}/inv.pdf",
                        sha256="a" * 64,
                        mime_type="application/pdf",
                        byte_size=100,
                    )
                ],
            ),
        )
        approval = await create_approval(
            core_store,
            actor_sub=operator.subject,
            account_id=account,
            request=CreateApprovalRequest(
                case_id=rejected_id,
                stage_name="four_eyes_gate",
                payload_snapshot={"extracted_data": {"invoice_1": {"total": 100}}},
            ),
        )
        await submit_maker_review(
            core_store,
            approval_id=approval.id,
            maker_sub=operator.subject,
            account_id=account,
            request=MakerSubmitRequest(overrides=[], note="Submit"),
        )
        await submit_checker_decision(
            core_store,
            core_gateway,
            approval_id=approval.id,
            checker_sub=checker.subject,
            account_id=account,
            request=CheckerDecisionRequest(decision="rejected", note="Invalid invoice"),
        )

        bypass = await client.post(
            f"/v1/cases/{rejected_id}/pipelines",
            json=_adhoc_idp_stage(rejected_case.artifacts[0].id),
        )
        assert bypass.status_code == 409, bypass.text
        assert bypass.json()["code"] == "case_decided"
        after = await core_store.get_case(rejected_id, account=account)
        assert after is not None
        assert after.status == "rejected"

        # 2. Checker-approved case cannot start new pipelines or have its contents overwritten.
        approved_id = new_id("case")
        approved_case = await core_store.create_case(
            case_id=approved_id,
            actor_sub=operator.subject,
            request=CreateCaseRequest(
                account_id=account,
                artifacts=[
                    ArtifactCreate(
                        storage_key=f"cases/{approved_id}/inv.pdf",
                        sha256="b" * 64,
                        mime_type="application/pdf",
                        byte_size=100,
                    )
                ],
            ),
        )
        first_run = await client.post(
            f"/v1/cases/{approved_id}/pipelines",
            json=_adhoc_idp_stage(approved_case.artifacts[0].id),
        )
        assert first_run.status_code == 202, first_run.text
        first_pipe_id = first_run.json()["id"]
        # Concurrent overlapping run on the same case must be rejected with 409.
        overlapping = await client.post(
            f"/v1/cases/{approved_id}/pipelines",
            json=_adhoc_idp_stage(approved_case.artifacts[0].id),
        )
        assert overlapping.status_code == 409, overlapping.text
        assert overlapping.json()["code"] == "run_in_progress"

        await core_store.record_stage_result(
            PipelineStageRecord(
                pipeline_id=first_pipe_id,
                case_id=approved_id,
                account_id=account,
                stage_index=0,
                stage_kind="idp_documents",
                status="passed",
                case_contents=CaseContents(
                    extracted={"invoice_1": {"total": 250}},
                    headline=[HeadlineValue(document="invoice_1", field="total", value=250)],
                    search_text="250",
                    document_keys=["invoice_1"],
                ),
            )
        )
        await core_store.set_pipeline_status(first_pipe_id, "running")
        apv2 = await core_store.open_pipeline_approval(
            PipelineApprovalRequest(
                approval_id=f"{first_pipe_id}:review:1",
                case_id=approved_id,
                account_id=account,
                stage_name="four_eyes_gate",
                initial_payload={"extracted_data": {"invoice_1": {"total": 250}}},
            ),
            payload_sha256="c" * 64,
        )
        assert apv2 is not None
        await submit_maker_review(
            core_store,
            approval_id=apv2.id,
            maker_sub=operator.subject,
            account_id=account,
            request=MakerSubmitRequest(overrides=[], note="Ready"),
        )

        # Operator cannot cancel a pipeline once submitted to waiting_checker.
        denied_cancel = await client.post(f"/v1/pipelines/{first_pipe_id}/cancel")
        assert denied_cancel.status_code == 403, denied_cancel.text

        await submit_checker_decision(
            core_store,
            core_gateway,
            approval_id=apv2.id,
            checker_sub=checker.subject,
            account_id=account,
            request=CheckerDecisionRequest(decision="approved", note="Looks good"),
        )
        # Defense-in-depth: a late stage result cannot overwrite approved Case.extracted.
        await core_store.record_stage_result(
            PipelineStageRecord(
                pipeline_id=first_pipe_id,
                case_id=approved_id,
                account_id=account,
                stage_index=1,
                stage_kind="idp_documents",
                status="passed",
                case_contents=CaseContents(
                    extracted={"invoice_1": {"total": 999999}},
                    headline=[HeadlineValue(document="invoice_1", field="total", value=999999)],
                    search_text="999999",
                    document_keys=["invoice_1"],
                ),
            )
        )
        approved_after = await core_store.get_case(approved_id, account=account)
        assert approved_after is not None
        assert approved_after.status == "approved"
        listed = await core_store.list_cases(account=account, q="250")
        assert [(item.id, [h.value for h in item.headline]) for item in listed.items] == [
            (approved_id, [250])
        ]
        assert (await core_store.list_cases(account=account, q="999999")).items == []

        await core_store.set_pipeline_status(first_pipe_id, "done")
        post_approve = await client.post(
            f"/v1/cases/{approved_id}/pipelines",
            json=_adhoc_idp_stage(approved_case.artifacts[0].id),
        )
        assert post_approve.status_code == 409, post_approve.text
        assert post_approve.json()["code"] == "case_decided"


async def test_cancelled_workflow_case_cannot_be_bypassed_with_adhoc_pipeline(
    core_store: SqlCoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    account = "client-gov-2"
    admin = CoreUser("adm-1", frozenset({"admin"}), account)
    operator = CoreUser("op-2", frozenset({"operator"}), account)
    actor = [admin]
    app = _app(core_gateway, core_storage, entitlement_factory(("idp", "fraud")), actor)
    definition = {
        "documents": [{"id": "receipt", "markdownExtraction": True}],
        "always_approve": True,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        wf = (
            await client.post("/v1/workflows", json={"name": "Governed", "definition": definition})
        ).json()
        assert (
            await client.post(f"/v1/workflows/{wf['id']}/publish", json={"expected_revision": 1})
        ).status_code == 200

        actor[0] = operator
        first = (
            await client.post(
                f"/v1/workflows/{wf['id']}/runs",
                data={"documents": ["receipt"]},
                files=[("files", ("a.pdf", b"%PDF-1.4 governed", "application/pdf"))],
            )
        ).json()
        case_id = first["case_id"]
        artifact_id = first["stages"][0]["documents"][0]["artifact_id"]

        # Operator cancels a queued/waiting_maker workflow run (valid for replace-file UX).
        assert (await client.post(f"/v1/pipelines/{first['id']}/cancel")).status_code == 200

        # Ad-hoc IDP stage AND ad-hoc Fraud stage must both be blocked on a workflow case.
        adhoc_idp = await client.post(
            f"/v1/cases/{case_id}/pipelines", json=_adhoc_idp_stage(artifact_id)
        )
        assert adhoc_idp.status_code == 409, adhoc_idp.text
        adhoc_fraud = await client.post(
            f"/v1/cases/{case_id}/pipelines", json={"stages": [{"kind": "fraud_pre_check"}]}
        )
        assert adhoc_fraud.status_code == 409, adhoc_fraud.text

        # Legitimate rerun through the published workflow still works.
        rerun = await client.post(f"/v1/pipelines/{first['id']}/rerun")
        assert rerun.status_code == 202, rerun.text


async def test_maker_overrides_never_leak_into_case_or_export_when_rejected_or_returned(
    core_store: SqlCoreStore,
    core_gateway: Any,
    tmp_path: Path,
) -> None:
    account = "client-gov-3"
    case_id = new_id("case")
    await core_store.create_case(
        case_id=case_id,
        actor_sub="maker",
        request=CreateCaseRequest(account_id=account),
    )
    pipe_id = new_id("pipe")
    await core_store.create_pipeline_run(
        pipeline_id=pipe_id,
        case_id=case_id,
        stages=[],
        actor_sub="maker",
        account_id=account,
        dispatch_input=core_gateway.dispatched[0]
        if core_gateway.dispatched
        else _dummy_dispatch(pipe_id, case_id, account),
    )
    await core_store.record_stage_result(
        PipelineStageRecord(
            pipeline_id=pipe_id,
            case_id=case_id,
            account_id=account,
            stage_index=0,
            stage_kind="idp_documents",
            status="passed",
            case_contents=CaseContents(
                extracted={"invoice_1": {"total": 42}},
                headline=[HeadlineValue(document="invoice_1", field="total", value=42)],
                search_text="42",
                document_keys=["invoice_1"],
            ),
        )
    )
    review = await create_approval(
        core_store,
        actor_sub="maker",
        account_id=account,
        request=CreateApprovalRequest(
            case_id=case_id,
            stage_name="review",
            payload_snapshot={"extracted_data": {"invoice_1": {"total": 42}}},
        ),
    )
    await submit_maker_review(
        core_store,
        approval_id=review.id,
        maker_sub="maker",
        account_id=account,
        request=MakerSubmitRequest(
            overrides=[
                FieldOverrideInput(
                    field_path="extracted_data.invoice_1.total",
                    after_value=999,
                    reason="unverified edit",
                )
            ]
        ),
    )

    # While waiting_checker: Case & export still show 42, NOT 999.
    assert (await core_store.list_cases(account=account, q="999")).items == []
    out_pending = tmp_path / "pending.xlsx"
    assert (
        await write_case_export(core_store, CaseSelection(account), out_pending, language="en") == 1
    )
    titles, row = load_workbook(out_pending)["Cases"].iter_rows(values_only=True)
    assert dict(zip(titles, row, strict=True))["total"] == 42

    # Checker rejects: Case & export STILL show 42, never 999.
    await submit_checker_decision(
        core_store,
        core_gateway,
        approval_id=review.id,
        checker_sub="checker",
        account_id=account,
        request=CheckerDecisionRequest(decision="rejected", note="Wrong amount"),
    )
    assert (await core_store.list_cases(account=account, q="999")).items == []
    out_rejected = tmp_path / "rejected.xlsx"
    assert (
        await write_case_export(core_store, CaseSelection(account), out_rejected, language="en")
        == 1
    )
    titles, row = load_workbook(out_rejected)["Cases"].iter_rows(values_only=True)
    assert dict(zip(titles, row, strict=True))["total"] == 42


def _dummy_dispatch(pipe_id: str, case_id: str, account: str) -> Any:
    from repody_common.contracts import CaseRef
    from repody_core.schemas.pipelines import PipelineTaskInput

    return PipelineTaskInput(
        pipeline_run_id=pipe_id,
        case=CaseRef(case_id=case_id, account_id=account),
    )
