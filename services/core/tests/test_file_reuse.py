"""The same file in another case of the same account shows as a finding on its Fraud analysis."""

from repody_common.contracts import ArtifactKind, CaseRef
from repody_core.app.fraud import FILE_REUSED_IN_OTHER_CASE, get_fraud_analysis
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import ArtifactCreate, CreateCaseRequest
from repody_core.schemas.pipelines import FraudScanStage, PipelineStageRecord, PipelineTaskInput

PAYSLIP = "a" * 64
OTHER_FILE = "b" * 64


async def _case(
    store: SqlCoreStore,
    case_id: str,
    account_id: str | None,
    *files: tuple[str, str, ArtifactKind],
) -> None:
    await store.create_case(
        case_id=case_id,
        actor_sub="tester",
        request=CreateCaseRequest(
            account_id=account_id,
            artifacts=[
                ArtifactCreate(
                    kind=kind,
                    storage_key=f"cases/{case_id}/{name}",
                    sha256=sha256,
                    mime_type="application/pdf",
                    byte_size=10,
                )
                for name, sha256, kind in files
            ],
        ),
    )


async def _analysis(store: SqlCoreStore, case_id: str, account_id: str | None) -> None:
    stage = FraudScanStage()
    await store.create_pipeline_run(
        pipeline_id=f"pipe-{case_id}",
        case_id=case_id,
        stages=[stage.model_dump(mode="json")],
        actor_sub="tester",
        account_id=account_id,
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=f"pipe-{case_id}", case=CaseRef(case_id=case_id), stages=[stage]
        ),
    )
    await store.record_stage_result(
        PipelineStageRecord(
            pipeline_id=f"pipe-{case_id}",
            case_id=case_id,
            account_id=account_id,
            stage_index=0,
            stage_kind="fraud_scan",
            analysis_id=f"frd-{case_id}",
            risk_score=0,
            severity="clean",
            requires_four_eyes=False,
            output={"analysis_id": f"frd-{case_id}", "findings": []},
        )
    )


async def test_a_file_in_another_case_of_the_account_is_a_finding(
    core_store: SqlCoreStore,
) -> None:
    await _case(core_store, "case-1", "acct-a", ("payslip.pdf", PAYSLIP, "source_document"))
    await _case(core_store, "case-2", "acct-a", ("copy.pdf", PAYSLIP, "source_document"))
    await _case(core_store, "case-3", "acct-a", ("other.pdf", OTHER_FILE, "source_document"))
    await _case(core_store, "case-4", "acct-b", ("theirs.pdf", PAYSLIP, "source_document"))
    await _analysis(core_store, "case-1", "acct-a")

    detail = await get_fraud_analysis(core_store, analysis_id="frd-case-1", account_id="acct-a")

    assert [f.code for f in detail.findings] == [FILE_REUSED_IN_OTHER_CASE]
    finding = detail.findings[0]
    assert finding.evidence_data == {"kind": "file_reuse", "other_case_ids": ["case-2"]}
    assert "payslip.pdf" in finding.detail
    assert finding.source_artifact_id is not None


async def test_previews_and_the_same_case_are_not_reuse(core_store: SqlCoreStore) -> None:
    await _case(
        core_store,
        "case-1",
        "acct-a",
        ("payslip.pdf", PAYSLIP, "source_document"),
        ("again.pdf", PAYSLIP, "source_document"),
    )
    await _case(core_store, "case-2", "acct-a", ("preview.webp", PAYSLIP, "page_preview"))
    await _analysis(core_store, "case-1", "acct-a")

    detail = await get_fraud_analysis(core_store, analysis_id="frd-case-1", account_id="acct-a")

    assert detail.findings == []
