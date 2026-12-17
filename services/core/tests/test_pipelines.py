"""Tests for durable pipeline API gating, orchestration, and Hatchet child stubs."""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from hatchet_sdk import NonRetryableError
from hatchet_sdk.exceptions import FailedTaskRunExceptionGroup, TaskRunError
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError

from repody_common.contracts import (
    FRAUD_INSPECT_FILE_TASK,
    IDP_DOCUMENT_REFUSED_ERROR,
    IDP_EXTRACT_DOCUMENT_TASK,
    MAX_TASK_PAYLOAD_BYTES,
    ArtifactRef,
    CaseRef,
    ExtractionMeta,
    FraudEvidence,
    FraudEvidenceRef,
    FraudFinding,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef
from repody_core.api.deps import get_dispatcher, get_entitlement_provider, get_store
from repody_core.app.fraud_stage import fraud_stage_record, inspect_sources, restore_fraud_evidence
from repody_core.app.pipelines import (
    build_idp_stage_record,
    check_task_payload,
    execute_pipeline_stages,
)
from repody_core.app.ports import CaseArtifactStorage, CoreStore, StageInvoker
from repody_core.domain.errors import CoreError, DocumentsRefusedError, IncompleteExtractionError
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.infra.queue import APPROVAL_DECIDED_EVENT, HatchetStageInvoker, _run_each
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import (
    FinalizeIdpStageInput,
    FinalizeIdpStageOutput,
    FourEyesGateStage,
    FraudPostVerifyStage,
    FraudPreCheckStage,
    IdpDocumentAssignment,
    IdpDocumentsStage,
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineStageRecord,
    PipelineTaskInput,
    PublishedWorkflowStage,
    StartPipelineRequest,
)
from repody_core.settings import get_settings
from repody_core.worker import (
    PipelineDeadlineExceededError,
    _is_expected_failure,  # pyright: ignore[reportPrivateUsage]
    _is_permanent_error,  # pyright: ignore[reportPrivateUsage]
    build_workflows,
    client_error,
    failure_code,
    wait_for_pipeline_approval,
)


@pytest.mark.parametrize("restrict_deployment", [False, True])
async def test_pipeline_api_enforces_entitlements_and_audits(
    core_store: Any,
    core_gateway: Any,
    entitlement_factory: Any,
    restrict_deployment: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    license_fixture = entitlement_factory(("idp", "fraud") if restrict_deployment else ("idp",))
    settings = get_settings()
    monkeypatch.setattr(settings, "license_token", SecretStr(license_fixture.token))
    monkeypatch.setattr(settings, "license_public_key_pem", license_fixture.public_pem)
    monkeypatch.setattr(settings, "enabled_modules", ("idp",) if restrict_deployment else None)
    idp_only = EnvEntitlementProvider()

    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: idp_only

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        available = await client.get("/v1/platform/modules")
        assert available.json() == {"status": "active", "modules": ["idp"]}

        case_res = await client.post(
            "/v1/cases",
            headers={"X-Dev-User": "alice-maker"},
            json={
                "account_id": "acc-atlas",
                "external_ref": "CASE-100",
                "artifacts": [
                    {
                        "storage_key": "source.pdf",
                        "sha256": "0" * 64,
                        "mime_type": "application/pdf",
                        "byte_size": 100,
                    }
                ],
            },
        )
        assert case_res.status_code == 201
        case_id = case_res.json()["id"]

        # Unlicensed fraud stage must fail with 403 before dispatch.
        denied = await client.post(
            f"/v1/cases/{case_id}/pipelines",
            headers={"X-Dev-User": "alice-maker"},
            json={"stages": [{"kind": "fraud_pre_check"}]},
        )
        assert denied.status_code == 403
        assert "fraud" in denied.json()["detail"].lower()
        assert core_gateway.dispatched == []

        retired = await client.post(
            f"/v1/cases/{case_id}/pipelines",
            headers={"X-Dev-User": "alice-maker"},
            json={"stages": [{"kind": "idp", "workflow_id": "wf-invoices"}]},
        )
        assert retired.status_code == 422
        assert core_gateway.dispatched == []

        stale = await client.post(
            f"/v1/cases/{case_id}/pipelines",
            json={
                "stages": [
                    {"kind": "four_eyes_gate"},
                    {"kind": "four_eyes_gate", "approval_id": "old"},
                ]
            },
        )
        assert stale.status_code == 422
        assert "first stage" in stale.text
        assert core_gateway.dispatched == []

        # Licensed IDP stage dispatches cleanly and records hash-chained audit event.
        started = await client.post(
            f"/v1/cases/{case_id}/pipelines",
            headers={"X-Dev-User": "alice-maker"},
            json={
                "stages": [
                    {
                        "kind": "idp_documents",
                        "documents": [
                            {
                                "artifact_id": case_res.json()["artifacts"][0]["id"],
                                "template": _TEMPLATE.model_dump(mode="json"),
                            }
                        ],
                    }
                ]
            },
        )
        assert started.status_code == 202
        body = started.json()
        assert body["case_id"] == case_id
        assert body["hatchet_run_id"] == "hatchet-1"
        assert len(core_gateway.dispatched) == 1
        assert core_gateway.dispatched[0].pipeline_run_id == body["id"]

        fetched = await client.get(f"/v1/pipelines/{body['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["id"] == body["id"]

        # Account scoping prevents cross-tenant pipeline reads.
        scoped_missing = await core_store.get_pipeline_run(body["id"], account="acc-other")
        assert scoped_missing is None

        verify_res = await client.get("/v1/audit-events/verify")
        assert verify_res.status_code == 200
        assert verify_res.json()["valid"] is True


_SOURCE = ArtifactRef(
    artifact_id="source",
    module="core",
    kind="source_document",
    storage_key="source.pdf",
    sha256="a" * 64,
    mime_type="application/pdf",
    byte_size=128,
)
_TEMPLATE = DocumentDef(id="invoice", document_type="Invoice", markdown_extraction=True)
_EXTRACTION_STAGE = IdpDocumentsStage(
    documents=[IdpDocumentAssignment(artifact_id=_SOURCE.artifact_id, template=_TEMPLATE)],
    locale="en-GB",
)


class _FakeStageInvoker:
    def __init__(
        self,
        *,
        critical_fraud: bool = False,
        fraud_needs_review: bool = False,
        fraud_batch: list[FraudInspectFileOutput] | None = None,
        extraction: IdpExtractDocumentOutput | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.inspect_inputs: list[list[FraudInspectFileInput]] = []
        self._critical = critical_fraud
        self._fraud_review = fraud_needs_review
        self._fraud_batch = fraud_batch
        self._extraction = extraction

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
        self.calls.append("idp_documents")
        assert self._extraction is not None
        return [self._extraction]

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str | None
    ) -> list[FraudInspectFileOutput]:
        self.calls.append("fraud_inspect")
        self.inspect_inputs.append(files)
        if self._fraud_batch is not None:
            return self._fraud_batch
        return [
            FraudInspectFileOutput(
                source_artifact_id=item.source.artifact_id,
                file_sha256=item.source.sha256,
                policy_version="2026.12-lean-v1",
                document_type=item.document_type,
                risk_score=80 if self._critical else (60 if self._fraud_review else 0),
                severity="critical"
                if self._critical
                else ("high" if self._fraud_review else "clean"),
                requires_review=self._critical or self._fraud_review,
                review_codes=["PDF_SIG_INVALID"]
                if self._critical
                else (["PDF_TEXT_COVERED"] if self._fraud_review else []),
            )
            for item in files
        ]


async def _run_stages(
    task_input: PipelineTaskInput,
    *,
    invoker: StageInvoker,
    wait_for_approval: Callable[[PipelineApprovalRequest], Awaitable[PipelineApprovalState]],
    storage: CaseArtifactStorage | None = None,
    records: list[PipelineStageRecord] | None = None,
) -> dict[str, Any]:
    """Run the stages with in-process children, as the worker's child tasks would."""
    saved = records if records is not None else []

    async def record_stage(record: PipelineStageRecord) -> None:
        saved.append(record)

    async def begin_extraction(_stage_index: int) -> bool:
        return True

    async def finalize_idp_stage(payload: FinalizeIdpStageInput) -> FinalizeIdpStageOutput:
        assert storage is not None
        record, summary = await build_idp_stage_record(
            payload, storage=storage, received_at=datetime.now(UTC)
        )
        saved.append(record)
        return summary

    return await execute_pipeline_stages(
        task_input,
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        record_stage=record_stage,
        begin_extraction=begin_extraction,
        finalize_idp_stage=finalize_idp_stage,
    )


async def _stored_extraction(
    storage: CaseArtifactStorage,
    *,
    requires_review: bool = False,
    meta: ExtractionMeta | None = None,
) -> IdpExtractDocumentOutput:
    report = IdpDocumentExtraction(fields={"total": 100}, meta=meta or ExtractionMeta())
    encoded = report.model_dump_json().encode()
    key = "idp-reports/source/report.json"
    bucket = await storage.put(key, encoded, "application/json")
    return IdpExtractDocumentOutput(
        report=ArtifactRef(
            artifact_id="report",
            module="idp",
            kind="json_report",
            storage_key=key,
            bucket=bucket,
            sha256=hashlib.sha256(encoded).hexdigest(),
            mime_type="application/json",
            byte_size=len(encoded),
            source_artifact_id=_SOURCE.artifact_id,
        ),
        pages_processed=1,
        requires_review=requires_review,
    )


async def test_per_document_extraction_passes_verified_fields_to_review_and_fraud(
    monkeypatch: pytest.MonkeyPatch, core_storage: CaseArtifactStorage
) -> None:
    source = ArtifactRef(
        artifact_id="source",
        module="core",
        kind="source_document",
        storage_key="cases/case-1/0/example.pdf",
        sha256="a" * 64,
        mime_type="application/pdf",
        byte_size=128,
    )
    encoded = (
        IdpDocumentExtraction(fields={"amount": 120}, meta=ExtractionMeta())
        .model_dump_json()
        .encode()
    )
    key = "idp-reports/source/report.json"
    bucket = await core_storage.put(key, encoded, "application/json")
    report = ArtifactRef(
        artifact_id="report",
        module="idp",
        kind="json_report",
        storage_key=key,
        bucket=bucket,
        sha256=hashlib.sha256(encoded).hexdigest(),
        mime_type="application/json",
        byte_size=len(encoded),
        source_artifact_id=source.artifact_id,
    )
    template = DocumentDef(id="letter", document_type="Letter", markdown_extraction=True)
    invoker = _FakeStageInvoker(fraud_needs_review=True)
    extract = AsyncMock(
        return_value=[
            IdpExtractDocumentOutput(report=report, pages_processed=1, requires_review=True)
        ]
    )
    monkeypatch.setattr(invoker, "extract_documents", extract)
    records: list[PipelineStageRecord] = []

    approvals: list[str | None] = []

    async def approve(request: PipelineApprovalRequest) -> PipelineApprovalState:
        assert records[0].generated_artifacts == [report]
        assert request.initial_payload is not None
        assert request.initial_payload["idp_report_ids"] == ["report"]
        assert request.initial_payload["extracted_data"] == {"letter_1": {"amount": 120}}
        approvals.append(request.stage_name)
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-1",
            case=CaseRef(case_id="case-1", account_id="account-1", artifacts=[source]),
            stages=[
                IdpDocumentsStage(
                    documents=[IdpDocumentAssignment(artifact_id="source", template=template)],
                    locale="en-GB",
                ),
                FraudPostVerifyStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=approve,
        records=records,
        storage=core_storage,
    )

    assert result["status"] == "completed"
    assert records[0].status == "warning"
    assert approvals == ["idp_review", "fraud_post_verify"]
    assert len(invoker.inspect_inputs) == 1
    assert invoker.inspect_inputs[0][0].source == source
    extract.assert_awaited_once_with(
        [
            IdpExtractDocumentInput(
                account_id="account-1", source=source, template=template, locale="en-GB"
            )
        ],
        stage_id="pipe-1:0",
    )


async def test_pre_check_routes_critical_fraud_to_four_eyes_never_auto_rejects() -> None:
    invoker = _FakeStageInvoker(critical_fraud=True)
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="rejected")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-1",
            case=CaseRef(case_id="case-1", artifacts=[_SOURCE]),
            stages=[
                FraudPreCheckStage(),
                _EXTRACTION_STAGE,
                FraudPostVerifyStage(),
                FourEyesGateStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == "rejected"
    assert invoker.calls == ["fraud_inspect"]
    assert waits == ["pipe-1:review:0"]


async def test_execute_pipeline_chains_stages_and_caches_fraud_inspection(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(extraction=await _stored_extraction(core_storage))
    waits: list[str] = []
    records: list[PipelineStageRecord] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        assert request.initial_payload is not None
        assert request.initial_payload["fraud_analysis_id"] == records[-1].analysis_id
        assert request.initial_payload["idp_report_ids"] == ["report"]
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-2",
            case=CaseRef(
                case_id="case-2", artifacts=[_SOURCE], input_payload={"fraud_analysis_id": "old"}
            ),
            stages=[
                FraudPreCheckStage(),
                _EXTRACTION_STAGE,
                FraudPostVerifyStage(),
                FourEyesGateStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
        records=records,
    )
    assert result["status"] == "completed"
    # Fraud inspection ran once in pre-check and was cached for post-verify on the same file.
    assert invoker.calls == ["fraud_inspect", "idp_documents"]
    assert waits == ["pipe-2:review:3"]
    assert records[0].output["reused_inspection"] is False
    assert "reused_from_stage_index" not in records[0].output
    assert records[2].output["reused_inspection"] is True
    assert records[2].output["reused_from_stage_index"] == 0
    assert records[2].output["reused_from_stage_kind"] == "fraud_pre_check"


async def test_fraud_inspection_reruns_for_different_document_type() -> None:
    invoker = _FakeStageInvoker()
    records: list[PipelineStageRecord] = []

    async def no_review(_request: PipelineApprovalRequest) -> PipelineApprovalState:
        raise AssertionError("no review expected")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-doc-types",
            case=CaseRef(case_id="case-doc-types", artifacts=[_SOURCE]),
            stages=[
                FraudPreCheckStage(document_type="invoice"),
                FraudPostVerifyStage(document_type="payslip"),
            ],
        ),
        invoker=invoker,
        wait_for_approval=no_review,
        records=records,
    )
    assert result["status"] == "completed"
    assert invoker.calls == ["fraud_inspect", "fraud_inspect"]
    assert [batch[0].document_type for batch in invoker.inspect_inputs] == ["invoice", "payslip"]
    assert records[0].analysis_id != records[1].analysis_id
    assert records[0].output["reused_inspection"] is False
    assert records[1].output["reused_inspection"] is False
    assert "reused_from_stage_index" not in records[1].output


async def test_fraud_reuse_after_edited_extracted_values_is_explicit(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(extraction=await _stored_extraction(core_storage))
    records: list[PipelineStageRecord] = []
    seen_payloads: list[dict[str, Any]] = []

    async def approve_with_override(request: PipelineApprovalRequest) -> PipelineApprovalState:
        assert request.initial_payload is not None
        seen_payloads.append(dict(request.initial_payload))
        if len(seen_payloads) == 1:
            assert request.initial_payload["extracted_data"] == {"invoice_1": {"total": 100}}
            return PipelineApprovalState(
                status="approved",
                payload_snapshot={
                    **request.initial_payload,
                    "extracted_data": {"invoice_1": {"total": 999}},
                },
            )
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-edited",
            case=CaseRef(case_id="case-edited", artifacts=[_SOURCE]),
            stages=[
                FraudPreCheckStage(),
                _EXTRACTION_STAGE,
                FourEyesGateStage(),
                FraudPostVerifyStage(),
                FourEyesGateStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=approve_with_override,
        storage=core_storage,
        records=records,
    )
    assert result["status"] == "completed"
    assert invoker.calls == ["fraud_inspect", "idp_documents"]
    assert records[0].output["reused_inspection"] is False
    assert records[2].stage_kind == "fraud_post_verify"
    assert records[2].output["reused_inspection"] is True
    assert records[2].output["reused_from_stage_index"] == 0
    assert records[2].output["reused_from_stage_kind"] == "fraud_pre_check"
    assert seen_payloads[1]["extracted_data"] == {"invoice_1": {"total": 999}}
    assert seen_payloads[1]["fraud_analysis_id"] == records[2].analysis_id


async def test_reused_fraud_stage_preserves_original_inspected_at_in_store(
    core_store: CoreStore,
) -> None:
    case = await core_store.create_case(
        case_id="case-reuse-1",
        actor_sub="alice",
        request=CreateCaseRequest(
            account_id="acc-reuse",
            external_ref="CASE-REUSE",
            input_payload={},
            artifacts=[],
        ),
    )
    task_input = PipelineTaskInput(
        pipeline_run_id="pipe-reuse-1",
        case=CaseRef(case_id=case.id, account_id="acc-reuse", artifacts=[]),
        stages=[FraudPreCheckStage(), FraudPostVerifyStage()],
    )
    run = await core_store.create_pipeline_run(
        pipeline_id="pipe-reuse-1",
        case_id=case.id,
        account_id="acc-reuse",
        stages=[{"kind": "fraud_pre_check"}, {"kind": "fraud_post_verify"}],
        actor_sub="alice",
        dispatch_input=task_input,
    )
    await core_store.record_stage_result(
        PipelineStageRecord(
            pipeline_id=run.id,
            case_id=case.id,
            account_id="acc-reuse",
            stage_index=0,
            stage_kind="fraud_pre_check",
            analysis_id="frd-pre-0",
            risk_score=10,
            severity="clean",
            requires_four_eyes=False,
            output={
                "analysis_id": "frd-pre-0",
                "document_type": "generic",
                "source_filenames": ["invoice.pdf"],
                "reused_inspection": False,
            },
        )
    )
    await core_store.record_stage_result(
        PipelineStageRecord(
            pipeline_id=run.id,
            case_id=case.id,
            account_id="acc-reuse",
            stage_index=1,
            stage_kind="fraud_post_verify",
            analysis_id="frd-post-1",
            risk_score=10,
            severity="clean",
            requires_four_eyes=False,
            output={
                "analysis_id": "frd-post-1",
                "document_type": "generic",
                "source_filenames": ["invoice.pdf"],
                "reused_inspection": True,
                "reused_from_stage_index": 0,
                "reused_from_stage_kind": "fraud_pre_check",
            },
        )
    )

    first = await core_store.get_fraud_analysis("frd-pre-0", account="acc-reuse")
    reused = await core_store.get_fraud_analysis("frd-post-1", account="acc-reuse")
    assert first is not None
    assert reused is not None
    assert first.inspected_at is not None
    assert first.reused_inspection is False
    assert first.reused_from_stage_index is None
    assert reused.reused_inspection is True
    assert reused.reused_from_stage_index == 0
    assert reused.reused_from_stage_kind == "fraud_pre_check"
    assert reused.inspected_at == first.inspected_at

    listed = await core_store.list_fraud_analyses(account="acc-reuse")
    by_id = {item.id: item for item in listed.items}
    assert by_id["frd-pre-0"].reused_inspection is False
    assert by_id["frd-post-1"].reused_inspection is True
    assert by_id["frd-post-1"].inspected_at == first.inspected_at


@pytest.mark.parametrize("status", ["rejected", "returned_to_maker", "timed_out", "invalid"])
async def test_only_approval_can_advance_to_next_stage(status: str) -> None:
    invoker = _FakeStageInvoker()

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        return PipelineApprovalState.model_validate({"status": status})

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-3",
            case=CaseRef(case_id="case-3", artifacts=[_SOURCE]),
            stages=[FourEyesGateStage(), _EXTRACTION_STAGE],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == status
    assert invoker.calls == []


class _FakeStub:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[Any, str | None]] = []

    def create_bulk_run_item(self, *, input: Any, child_key: str | None) -> tuple[Any, str | None]:
        return input, child_key

    async def aio_run_many(
        self,
        items: list[tuple[Any, str | None]],
        *,
        return_exceptions: bool = False,
    ) -> list[Any]:
        assert return_exceptions is True
        self.calls.extend(items)
        if self.name == FRAUD_INSPECT_FILE_TASK:
            return [
                FraudInspectFileOutput(
                    source_artifact_id=item[0].source.artifact_id,
                    file_sha256=item[0].source.sha256,
                    policy_version="2026.12-lean-v1",
                )
                for item in items
            ]
        return [
            IdpExtractDocumentOutput(
                report=ArtifactRef(
                    artifact_id=f"rep-{idx}",
                    module="idp",
                    kind="json_report",
                    storage_key=f"idp/{idx}.json",
                    sha256="b" * 64,
                    mime_type="application/json",
                    byte_size=2,
                    source_artifact_id=item[0].source.artifact_id,
                ),
                pages_processed=1,
                requires_review=False,
            )
            for idx, item in enumerate(items)
        ]


class _FakeStubsClient:
    def __init__(self) -> None:
        self.registered: dict[str, _FakeStub] = {}

    def task(self, *, name: str, **_kwargs: Any) -> _FakeStub:
        stub = _FakeStub(name)
        self.registered[name] = stub
        return stub


class _FakeHatchet:
    def __init__(self) -> None:
        self.stubs = _FakeStubsClient()


async def test_hatchet_stage_invoker_runs_one_child_per_file() -> None:
    fake = _FakeHatchet()
    invoker = HatchetStageInvoker(fake)  # type: ignore[arg-type]

    await invoker.inspect_files([FraudInspectFileInput(source=_SOURCE)], stage_id="pipe:0")
    await invoker.extract_documents(
        [IdpExtractDocumentInput(source=_SOURCE, template=_TEMPLATE)], stage_id="pipe:1"
    )

    assert set(fake.stubs.registered) == {
        IDP_EXTRACT_DOCUMENT_TASK,
        FRAUD_INSPECT_FILE_TASK,
    }
    assert fake.stubs.registered[FRAUD_INSPECT_FILE_TASK].calls[0][1] == "pipe:0:source"
    assert fake.stubs.registered[IDP_EXTRACT_DOCUMENT_TASK].calls[0][1] == "pipe:1:source"


class _FakeDurableContext:
    """A clock that a wait advances to its first condition: the next event, or its sleep."""

    def __init__(self, start: datetime, events_after: list[timedelta] | None = None) -> None:
        self.now = start
        self.events_after = list(events_after or [])
        self.waits: list[Any] = []

    async def aio_now(self) -> datetime:
        return self.now

    async def aio_wait_for(self, condition: Any, *, signal_key: str) -> list[Any]:
        self.waits.append((signal_key, condition))
        sleep, _event = condition.conditions
        event = self.events_after.pop(0) if self.events_after else None
        self.now += min(sleep.duration, event) if event is not None else sleep.duration
        return []


class _FakeApprovalReader:
    def __init__(self, states: list[PipelineApprovalState]) -> None:
        self.states = states
        self.child_keys: list[str] = []
        self.requests: list[PipelineApprovalRequest] = []

    async def aio_run(self, request: PipelineApprovalRequest, child_key: str) -> Any:
        self.child_keys.append(child_key)
        self.requests.append(request)
        return self.states.pop(0)


async def test_approval_waits_once_for_the_decision_event_and_rereads_by_id() -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    ctx = _FakeDurableContext(start, events_after=[timedelta(hours=20)])
    decided = start + timedelta(hours=20)
    reader = _FakeApprovalReader(
        [
            PipelineApprovalState(status="waiting_checker"),
            PipelineApprovalState(status="approved", checker_decided_at=decided),
        ]
    )
    request = PipelineApprovalRequest(
        approval_id="apr-1",
        case_id="case-1",
        account_id=None,
        stage_name="fraud_post_verify",
        initial_payload={"extracted_data": {"total": "1"}},
    )

    state = await wait_for_pipeline_approval(request, ctx, reader, timedelta(hours=72))  # type: ignore[arg-type]

    assert state.status == "approved"
    assert reader.child_keys == ["approval:apr-1:0", "approval:apr-1:1"]
    assert all(r.initial_payload is None for r in reader.requests)  # reads carry only the id
    assert [key for key, _ in ctx.waits] == ["four-eyes:apr-1:0"]
    sleep, event = ctx.waits[0][1].conditions
    assert sleep.duration == timedelta(hours=72)  # the deadline is the only timer
    assert event.event_key == APPROVAL_DECIDED_EVENT
    assert event.scope == "apr-1"
    assert event.expression == "input.decision != 'returned_to_maker'"
    assert event.consider_events_since == start - timedelta(seconds=30)


async def test_a_return_to_the_maker_waits_again_for_the_next_decision() -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    ctx = _FakeDurableContext(start, events_after=[timedelta(hours=1), timedelta(hours=2)])
    reader = _FakeApprovalReader(
        [
            PipelineApprovalState(status="waiting_checker"),
            PipelineApprovalState(status="returned_to_maker"),
            PipelineApprovalState(status="rejected", checker_decided_at=start + timedelta(hours=3)),
        ]
    )
    request = PipelineApprovalRequest(approval_id="apr-3", case_id="case-3", account_id=None)

    state = await wait_for_pipeline_approval(request, ctx, reader, timedelta(hours=72))  # type: ignore[arg-type]

    assert state.status == "rejected"
    second_sleep = ctx.waits[1][1].conditions[0]
    second_event = ctx.waits[1][1].conditions[1]
    assert second_sleep.duration == timedelta(hours=71)  # what is left of the same deadline
    assert second_event.expression == "input.decision != 'returned_to_maker'"
    assert second_event.consider_events_since == start + timedelta(hours=1)


async def test_approval_wait_times_out_at_the_deadline() -> None:
    ctx = _FakeDurableContext(datetime(2026, 12, 1, tzinfo=UTC))
    reader = _FakeApprovalReader([PipelineApprovalState(status="waiting_checker")] * 2)
    request = PipelineApprovalRequest(approval_id="apr-2", case_id="case-2", account_id=None)

    state = await wait_for_pipeline_approval(request, ctx, reader, timedelta(minutes=40))  # type: ignore[arg-type]

    assert state.status == "timed_out"
    assert [condition.conditions[0].duration for _, condition in ctx.waits] == [
        timedelta(minutes=40)
    ]


_CRITICAL = FraudInspectFileOutput(
    source_artifact_id=_SOURCE.artifact_id,
    file_sha256=_SOURCE.sha256,
    policy_version="v1",
    severity="critical",
    risk_score=95,
    requires_review=True,
)
_FINDING = FraudFinding(
    detector="pdf",
    code="test",
    title="Test",
    detail="Test",
    severity="critical",
    source_artifact_id=_SOURCE.artifact_id,
)
_PREVIEW = _SOURCE.model_copy(
    update={
        "artifact_id": "preview",
        "module": "fraud",
        "kind": "page_preview",
        "source_artifact_id": _SOURCE.artifact_id,
    }
)
_OTHER_SOURCE = _SOURCE.model_copy(update={"artifact_id": "other"})
_OTHER_RESULT = _CRITICAL.model_copy(update={"source_artifact_id": "other"})


def test_review_budget_includes_the_complete_utf8_envelope() -> None:
    request = PipelineApprovalRequest(
        approval_id="review", case_id="case", account_id=None, initial_payload={"data": ""}
    )
    room = MAX_TASK_PAYLOAD_BYTES - len(request.model_dump_json().encode())
    request.initial_payload = {"data": "a" * room}
    check_task_payload(request)
    request.initial_payload = {"data": "a" * (room - 1) + chr(233)}
    with pytest.raises(CoreError, match="256 KiB"):
        check_task_payload(request)


async def test_large_fraud_batch_restores_verified_evidence_in_order(
    core_storage: CaseArtifactStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = [_SOURCE.model_copy(update={"artifact_id": f"file-{i}"}) for i in range(20)]
    case = CaseRef(case_id="case", account_id="account", artifacts=sources)
    files: list[FraudInspectFileOutput] = []
    for i, source in enumerate(sources):
        finding = _FINDING.model_copy(
            update={
                "source_artifact_id": source.artifact_id,
                "detail": "x" * (1 if i == 0 else 16000),
            }
        )
        preview = _PREVIEW.model_copy(
            update={"source_artifact_id": source.artifact_id, "artifact_id": f"p-{i}"}
        )
        item = _CRITICAL.model_copy(update={"source_artifact_id": source.artifact_id})
        if i == 0:
            item.findings = [finding]
            item.previews = [preview]
        else:
            data = FraudEvidence(findings=[finding], previews=[preview]).model_dump_json().encode()
            ref = FraudEvidenceRef(
                bucket="audit-documents", sha256=hashlib.sha256(data).hexdigest()
            )
            await core_storage.put(ref.storage_key(source.artifact_id), data, "application/json")
            item.evidence_ref = ref
        files.append(item)
    record = fraud_stage_record(
        case=case,
        artifacts=sources,
        stage=FraudPreCheckStage(),
        pipeline_id="p",
        stage_index=0,
        ordered=files,
    )
    check_task_payload(record)
    restored = await restore_fraud_evidence(
        PipelineStageRecord.model_validate_json(record.model_dump_json()), core_storage
    )
    assert not restored.fraud_files
    assert [f["source_artifact_id"] for f in restored.output["findings"]] == [
        s.artifact_id for s in sources
    ]
    assert restored.output["generated_artifacts"] == [
        a.model_dump(mode="json") for a in restored.generated_artifacts
    ]
    assert len(restored.generated_artifacts) == 20
    assert len(restored.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES
    first = files[1].evidence_ref
    assert first is not None
    with monkeypatch.context() as limits:
        # Each object fits independently. The second read must honor the remaining budget.
        limits.setattr("repody_core.app.fraud_stage._MAX_STORED_EVIDENCE_PER_STAGE", 25000)
        with pytest.raises(ValueError, match="read limit"):
            await restore_fraud_evidence(record, core_storage)
    wrong_file = files[2].model_copy(update={"evidence_ref": first})
    data = await core_storage.get(first.storage_key(files[1].source_artifact_id))
    await core_storage.put(first.storage_key(wrong_file.source_artifact_id), data, "")
    mismatched = record.model_copy(update={"fraud_files": [wrong_file]})
    with pytest.raises(ValueError, match="different source"):
        await restore_fraud_evidence(mismatched, core_storage)
    await core_storage.put(
        first.storage_key(files[1].source_artifact_id), b"{}", "application/json"
    )
    with pytest.raises(ValueError, match="digest mismatch"):
        await restore_fraud_evidence(record, core_storage)


async def test_fraud_matches_identical_files_by_id_and_preserves_case_order() -> None:
    first = _CRITICAL.model_copy(update={"findings": [_FINDING], "previews": [_PREVIEW]})
    invoker = _FakeStageInvoker(fraud_batch=[_OTHER_RESULT, first])
    results = await inspect_sources(
        [_SOURCE, _OTHER_SOURCE], None, "generic", invoker, stage_id="p:0"
    )
    assert results == [first, _OTHER_RESULT]


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param([_CRITICAL], id="partial"),
        pytest.param([_CRITICAL, _CRITICAL], id="duplicate-instead-of-second"),
        pytest.param(
            [_CRITICAL, _OTHER_RESULT.model_copy(update={"policy_version": "v2"})],
            id="mixed-policy",
        ),
    ],
)
async def test_fraud_rejects_inconsistent_multi_file_batches(
    batch: list[FraudInspectFileOutput],
) -> None:
    invoker = _FakeStageInvoker(fraud_batch=batch)
    with pytest.raises(ValueError, match="Fraud"):
        await inspect_sources([_SOURCE, _OTHER_SOURCE], None, "generic", invoker, stage_id="p:0")


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param([], id="missing"),
        pytest.param([_OTHER_RESULT], id="wrong-source"),
        pytest.param([_CRITICAL, _CRITICAL], id="duplicate"),
        pytest.param([_CRITICAL, _OTHER_RESULT], id="unexpected-extra"),
        pytest.param([_CRITICAL.model_copy(update={"file_sha256": "b" * 64})], id="wrong-hash"),
        pytest.param(
            [_CRITICAL.model_copy(update={"contract_version": "99"})], id="wrong-contract"
        ),
        pytest.param([_CRITICAL.model_copy(update={"policy_version": ""})], id="missing-policy"),
        pytest.param([_CRITICAL.model_copy(update={"previews": [_SOURCE]})], id="invalid-preview"),
        pytest.param(
            [
                _CRITICAL.model_copy(
                    update={
                        "findings": [_FINDING.model_copy(update={"source_artifact_id": "other"})]
                    }
                )
            ],
            id="foreign-finding",
        ),
        pytest.param(
            [
                _CRITICAL.model_copy(
                    update={
                        "previews": [_PREVIEW.model_copy(update={"source_artifact_id": "other"})]
                    }
                )
            ],
            id="foreign-preview",
        ),
    ],
)
async def test_invalid_fraud_batch_stops_before_recording_or_extraction(
    batch: list[FraudInspectFileOutput],
) -> None:
    invoker = _FakeStageInvoker(fraud_batch=batch)
    records: list[PipelineStageRecord] = []
    review = AsyncMock(side_effect=AssertionError("Invalid results cannot be reviewed"))
    task_input = PipelineTaskInput(
        pipeline_run_id="pipe-invalid",
        case=CaseRef(case_id="case-invalid", artifacts=[_SOURCE]),
        stages=[FraudPreCheckStage(), _EXTRACTION_STAGE],
    )
    with pytest.raises(ValueError, match="Fraud"):
        await _run_stages(
            task_input,
            invoker=invoker,
            wait_for_approval=review,
            records=records,
        )
    assert not records
    assert invoker.calls == ["fraud_inspect"]
    review.assert_not_awaited()


async def test_a_pre_check_that_needs_review_opens_a_gate_before_extraction(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(
        fraud_needs_review=True,
        extraction=await _stored_extraction(core_storage),
    )
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-pre",
            case=CaseRef(case_id="case-pre", artifacts=[_SOURCE]),
            stages=[FraudPreCheckStage(), _EXTRACTION_STAGE],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert result["status"] == "completed"
    assert waits == ["pipe-pre:review:0"]
    assert invoker.calls == ["fraud_inspect", "idp_documents"]


async def test_one_review_when_post_verify_reuses_the_pre_check_analysis(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(
        fraud_needs_review=True,
        extraction=await _stored_extraction(core_storage),
    )
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-once",
            case=CaseRef(case_id="case-once", artifacts=[_SOURCE]),
            stages=[
                FraudPreCheckStage(),
                _EXTRACTION_STAGE,
                FraudPostVerifyStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert waits == ["pipe-once:review:0"]
    assert invoker.calls == ["fraud_inspect", "idp_documents"]


async def test_an_idp_warning_is_reviewed_before_the_run_can_finish(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(
        extraction=await _stored_extraction(core_storage, requires_review=True),
    )
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn",
            case=CaseRef(case_id="case-warn", artifacts=[_SOURCE]),
            stages=[_EXTRACTION_STAGE],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert waits == ["pipe-warn:review:0"]
    assert result["status"] == "completed"


@pytest.mark.parametrize("always_approve", [False, True])
async def test_a_clean_case_finishes_alone_unless_its_workflow_always_asks(
    core_storage: CaseArtifactStorage, always_approve: bool
) -> None:
    waits: list[PipelineApprovalRequest] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request)
        return PipelineApprovalState(status="approved")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-clean",
            case=CaseRef(case_id="case-clean", artifacts=[_SOURCE]),
            stages=[
                FraudPreCheckStage(),
                PublishedWorkflowStage(
                    workflow_id="wf-1",
                    workflow_version=1,
                    documents=_EXTRACTION_STAGE.documents,
                    always_approve=always_approve,
                ),
            ],
        ),
        invoker=_FakeStageInvoker(extraction=await _stored_extraction(core_storage)),
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert result["status"] == "completed"
    assert [(w.approval_id, w.stage_name) for w in waits] == (
        [("pipe-clean:review:1", "four_eyes_gate")] if always_approve else []
    )
    # The approver sees the values that were read.
    assert all(w.initial_payload and w.initial_payload["extracted_data"] for w in waits)


@pytest.mark.parametrize(
    "meta",
    [
        ExtractionMeta(),
        ExtractionMeta(other_kind="bank_statement"),
        ExtractionMeta(invoice_count=2),
    ],
)
async def test_a_rule_cannot_reject_another_kind_of_document_or_several_invoices(
    core_storage: CaseArtifactStorage, meta: ExtractionMeta
) -> None:
    rule = {
        "id": "total",
        "severity": "reject",
        "conditions": [
            {
                "left": {"kind": "field", "field": "total"},
                "operator": ">",
                "right": {"kind": "literal", "value": "1000"},
            }
        ],
    }
    template = {
        "id": "invoice",
        "documentType": "Invoice",
        "schema": [{"name": "total", "templateType": "number"}],
    }
    stage = IdpDocumentsStage.model_validate(
        {"documents": [{"artifact_id": "source", "template": template}], "rules": [rule]}
    )
    records: list[PipelineStageRecord] = []
    await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-kind",
            case=CaseRef(case_id="case-kind", artifacts=[_SOURCE]),
            stages=[stage],
        ),
        invoker=_FakeStageInvoker(
            extraction=await _stored_extraction(
                core_storage, requires_review=meta != ExtractionMeta(), meta=meta
            )
        ),
        wait_for_approval=AsyncMock(return_value=PipelineApprovalState(status="approved")),
        storage=core_storage,
        records=records,
    )
    assert records[0].status == ("warning" if meta != ExtractionMeta() else "failed")


def test_only_the_initial_gate_can_reference_an_existing_review() -> None:
    existing = FourEyesGateStage(approval_id="previous")
    StartPipelineRequest(stages=[existing, _EXTRACTION_STAGE, FourEyesGateStage()])
    for previous in (_EXTRACTION_STAGE, FraudPreCheckStage(), FourEyesGateStage()):
        with pytest.raises(ValidationError, match="first stage"):
            StartPipelineRequest(stages=[previous, existing])


async def test_queued_warning_cannot_resume_from_a_previous_approval(
    core_storage: CaseArtifactStorage,
) -> None:
    # A previously accepted task bypasses today's HTTP request validation.
    invoker = _FakeStageInvoker(
        extraction=await _stored_extraction(core_storage, requires_review=True),
    )
    previous = AsyncMock(
        return_value=PipelineApprovalState(
            status="approved", payload_snapshot={"extracted_data": {"total": 1}}
        )
    )
    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="new",
            case=CaseRef(case_id="same", artifacts=[_SOURCE]),
            stages=[_EXTRACTION_STAGE, FourEyesGateStage(approval_id="old")],
        ),
        invoker=invoker,
        wait_for_approval=previous,
        storage=core_storage,
    )
    assert result["status"] == "invalid"
    previous.assert_not_awaited()


async def test_an_idp_warning_is_reviewed_once_at_a_later_explicit_gate(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(
        extraction=await _stored_extraction(core_storage, requires_review=True),
    )
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        assert request.initial_payload is not None
        assert request.initial_payload["idp_report_ids"] == ["report"]
        assert request.initial_payload["extracted_data"] == {"invoice_1": {"total": 100}}
        assert "fraud_analysis_id" not in request.initial_payload
        return PipelineApprovalState(status="approved")

    await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn2",
            case=CaseRef(
                case_id="case-warn2",
                artifacts=[_SOURCE],
                input_payload={"fraud_analysis_id": "old"},
            ),
            stages=[_EXTRACTION_STAGE, FourEyesGateStage()],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert waits == ["pipe-warn2:review:1"]


async def test_a_rejected_idp_warning_ends_the_run_rejected(
    core_storage: CaseArtifactStorage,
) -> None:
    invoker = _FakeStageInvoker(
        extraction=await _stored_extraction(core_storage, requires_review=True),
    )

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        return PipelineApprovalState(status="rejected")

    result = await _run_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn3",
            case=CaseRef(case_id="case-warn3", artifacts=[_SOURCE]),
            stages=[_EXTRACTION_STAGE, FraudPostVerifyStage()],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
        storage=core_storage,
    )
    assert result["status"] == "rejected"
    assert invoker.calls == ["idp_documents"]


def _child_failure(exc_type: str, message: str) -> FailedTaskRunExceptionGroup:
    trace = 'Traceback (most recent call last):\n  File "/app/src/repody_idp/worker.py", line 87\n'
    return FailedTaskRunExceptionGroup(
        "Workflow run failed",
        [TaskRunError(exc=message, exc_type=exc_type, trace=trace, task_run_external_id="t-1")],
    )


class _FailingStub(_FakeStub):
    def __init__(self, name: str, outcomes: list[Any]) -> None:
        super().__init__(name)
        self.outcomes = outcomes

    async def aio_run_many(
        self, items: list[tuple[Any, str | None]], *, return_exceptions: bool = False
    ) -> list[Any]:
        return self.outcomes


async def test_only_known_pre_read_failures_count_as_refusals() -> None:
    refused = _child_failure(IDP_DOCUMENT_REFUSED_ERROR, "The PDF requires a password to open.")
    items = [IdpExtractDocumentInput(source=_SOURCE, template=_TEMPLATE)]

    stub = _FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [refused])
    with pytest.raises(DocumentsRefusedError, match="requires a password"):
        await _run_each(stub, items, stage_id="pipe:0")  # type: ignore[arg-type]

    # A failure after the model read pages is not a refusal: the stage may be charged.
    other = _child_failure("NonRetryableError", "The model returned no Markdown.")
    with pytest.raises(FailedTaskRunExceptionGroup):
        await _run_each(_FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [other]), items, stage_id="p:0")  # type: ignore[arg-type]

    mixed = _FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [refused, other])
    with pytest.raises(FailedTaskRunExceptionGroup) as caught:
        await _run_each(mixed, items * 2, stage_id="p:0")  # type: ignore[arg-type]
    assert caught.value is other


async def test_refusal_cannot_hide_a_mismatched_or_over_limit_result() -> None:
    item = IdpExtractDocumentInput(source=_SOURCE, template=_TEMPLATE, page_limit=1)
    other = item.model_copy(update={"source": _SOURCE.model_copy(update={"artifact_id": "other"})})
    refused = _child_failure(IDP_DOCUMENT_REFUSED_ERROR, "Unreadable.")
    [read] = await _FakeStub(IDP_EXTRACT_DOCUMENT_TASK).aio_run_many(
        [(item, None)], return_exceptions=True
    )
    stub = _FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [refused, read])
    with pytest.raises(ValueError, match="different source"):
        await _run_each(stub, [item, other], stage_id="p:0")  # type: ignore[arg-type]
    stub.outcomes = [refused, read.model_copy(update={"pages_processed": 2})]
    with pytest.raises(ValueError, match="page limit"):
        await _run_each(stub, [other, item], stage_id="p:0")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("sla_hours", "clock_hours", "starts"),
    [(1, [0, 2], 0), (1, [0, 1, 2], 1), (None, [0, 100], 1)],
)
async def test_credit_and_dispatch_deadlines_preserve_older_history(
    sla_hours: int | None, clock_hours: list[int], starts: int
) -> None:
    client = MagicMock()
    children: dict[str, AsyncMock] = {}

    def register(*, name: str, **_kwargs: Any) -> Any:
        children[name] = AsyncMock()
        children[name].aio_run.return_value.accepted = True
        return lambda _fn: children[name]

    client.task.side_effect = register
    build_workflows(client)
    execute = client.workflow.return_value.durable_task.return_value.call_args.args[0]
    ctx = MagicMock(workflow_run_id="hatchet-id")
    now = datetime(2026, 12, 10, tzinfo=UTC)
    ctx.aio_now = AsyncMock(side_effect=[now + timedelta(hours=h) for h in clock_hours])
    task = PipelineTaskInput(
        pipeline_run_id="metered",
        case=CaseRef(case_id="case", artifacts=[_SOURCE]),
        stages=[_EXTRACTION_STAGE],
        idp_page_limit=10,
        approval_sla_hours=sla_hours,
    )
    with pytest.raises(NonRetryableError, match="deadline"):
        await execute(task, ctx)
    assert children["core.begin_extraction_credit"].aio_run.await_count == starts
    client.stubs.task.return_value.aio_run_many.assert_not_called()
    assert ctx.aio_now.await_count == len(clock_hours)
    assert children["core.pipeline_status"].aio_run.call_args.args[0].status == "failed"


@pytest.mark.parametrize("read_count", [0, 1, 2])
async def test_refusals_fail_the_run_but_only_read_pages_are_metered(read_count: int) -> None:
    sources = [
        _SOURCE.model_copy(update={"artifact_id": f"doc-{i}"}) for i in range(read_count + 1)
    ]
    stage = IdpDocumentsStage(
        documents=[
            IdpDocumentAssignment(artifact_id=s.artifact_id, template=_TEMPLATE) for s in sources
        ],
        locale="en-GB",
    )
    read = await _FakeStub(IDP_EXTRACT_DOCUMENT_TASK).aio_run_many(
        [(IdpExtractDocumentInput(source=s, template=_TEMPLATE), None) for s in sources[1:]],
        return_exceptions=True,
    )
    refused = _child_failure(IDP_DOCUMENT_REFUSED_ERROR, "The PDF requires a password to open.")
    stub = _FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [refused, *read])
    invoker = HatchetStageInvoker(_FakeHatchet())  # type: ignore[arg-type]
    invoker._extract_stub = stub  # type: ignore[assignment]
    records: list[PipelineStageRecord] = []

    async def no_review(_request: PipelineApprovalRequest) -> PipelineApprovalState:
        raise AssertionError("no review expected")

    with pytest.raises(DocumentsRefusedError):
        await _run_stages(
            PipelineTaskInput(
                pipeline_run_id="pipe-refused",
                case=CaseRef(case_id="case-refused", artifacts=sources),
                stages=[stage],
                idp_page_limit=30,
            ),
            invoker=invoker,
            wait_for_approval=no_review,
            records=records,
        )
    [record] = records
    assert (record.status, record.metered_pages) == ("failed", read_count)
    assert record.output["pages_processed"] == read_count
    assert record.output["error"] == "The PDF requires a password to open."


async def test_technical_failure_preserves_confirmed_pages_without_exposing_worker_errors() -> None:
    item = IdpExtractDocumentInput(source=_SOURCE, template=_TEMPLATE)
    [read] = await _FakeStub(IDP_EXTRACT_DOCUMENT_TASK).aio_run_many(
        [(item, None)], return_exceptions=True
    )
    failed = _child_failure("RuntimeError", "private infrastructure failure")
    stub = _FailingStub(IDP_EXTRACT_DOCUMENT_TASK, [read, failed])
    invoker = HatchetStageInvoker(_FakeHatchet())  # type: ignore[arg-type]
    invoker._extract_stub = stub  # type: ignore[assignment]
    records: list[PipelineStageRecord] = []
    sources = [_SOURCE, _OTHER_SOURCE]
    stage = IdpDocumentsStage(
        documents=[
            IdpDocumentAssignment(artifact_id=s.artifact_id, template=_TEMPLATE) for s in sources
        ],
        locale="en-GB",
    )
    with pytest.raises(IncompleteExtractionError) as caught:
        await _run_stages(
            PipelineTaskInput(
                pipeline_run_id="p",
                case=CaseRef(case_id="case", artifacts=sources),
                stages=[stage],
                idp_page_limit=10,
            ),
            invoker=invoker,
            wait_for_approval=AsyncMock(),
            records=records,
        )
    [record] = records
    assert (record.status, record.metered_pages) == ("failed", 1)
    assert "private" not in record.model_dump_json()
    assert caught.value.pages_processed == 1
    assert caught.value.__cause__ is failed
    assert "private" not in client_error(caught.value)


def test_the_client_sees_one_line_never_the_child_traceback() -> None:
    failure = _child_failure(IDP_DOCUMENT_REFUSED_ERROR, "The PDF requires a password to open.")
    assert client_error(failure) == "The PDF requires a password to open."
    assert client_error(DocumentsRefusedError("Unreadable.")) == "Unreadable."
    assert failure_code(DocumentsRefusedError("Unreadable.")) == "document_refused"
    assert failure_code(failure) == "document_refused"
    assert failure_code(_child_failure("StorageUnavailableError", "")) == "service_unavailable"
    assert failure_code(RuntimeError("")) == "failed"
    assert client_error(RuntimeError("")) == "Pipeline stage failed."
    private = "http://storage.internal/private-key"
    assert client_error(RuntimeError(private)) == "Pipeline stage failed."
    assert client_error(_child_failure("RuntimeError", private)) == "Pipeline stage failed."
    assert client_error(_child_failure("ReportWriteError", private)) == (
        "The extraction report could not be verified."
    )
    assert client_error(_child_failure("StorageUnavailableError", private)) == (
        "Document storage is temporarily unavailable."
    )


def test_only_unexpected_failures_are_reported_to_bugsink() -> None:
    """Refused documents and passed deadlines are outcomes; a ValueError in our code is a fault."""
    assert _is_expected_failure(DocumentsRefusedError("Unreadable."))
    assert _is_expected_failure(PipelineDeadlineExceededError("late"))
    assert not _is_expected_failure(ValueError("bad payload"))
    assert not _is_expected_failure(RuntimeError("boom"))
    assert _is_permanent_error(ValueError("bad payload"))
    assert not _is_permanent_error(RuntimeError("boom"))


async def test_maker_override_rejects_unicode_digits_and_oversized_snapshot() -> None:
    from repody_core.app.approvals import apply_field_override, submit_maker_review
    from repody_core.domain.errors import InvalidInputError
    from repody_core.schemas.approvals import (
        ApprovalTaskResponse,
        FieldOverrideInput,
        MakerSubmitRequest,
    )
    from repody_core.schemas.cases import CaseResponse

    with pytest.raises(InvalidInputError, match="not an item of the list"):
        apply_field_override({"items": ["a", "b"]}, "items.²", "c")

    now = datetime.now(UTC)
    task = ApprovalTaskResponse(
        id="apr-big",
        case_id="case-big",
        stage_name="four_eyes_gate",
        status="waiting_maker",
        payload_snapshot={"note": "ok"},
        payload_sha256="0" * 64,
        maker_sub=None,
        maker_note="",
        maker_decided_at=None,
        checker_sub=None,
        checker_note="",
        checker_decided_at=None,
        created_at=now,
        updated_at=now,
    )
    case = CaseResponse(
        id="case-big",
        account_id="acc-1",
        external_ref=None,
        input_payload={},
        status="waiting_maker",
        created_by="maker",
        created_at=now,
        updated_at=now,
    )
    store = MagicMock()
    store.get_approval = AsyncMock(return_value=task)
    store.get_case = AsyncMock(return_value=case)

    request = MakerSubmitRequest(
        overrides=[FieldOverrideInput(field_path="note", after_value="x" * 270_000, reason="pad")]
    )
    with pytest.raises(InvalidInputError, match="256 KiB"):
        await submit_maker_review(
            store,
            approval_id="apr-big",
            maker_sub="maker",
            account_id="acc-1",
            request=request,
        )
    store.apply_maker_review.assert_not_called()


def test_active_stage_cursor_tracks_progress_and_clears_when_done() -> None:
    from repody_core.infra.models import PipelineRun
    from repody_core.infra.repos.pipelines import (
        _set_active_stage,  # pyright: ignore[reportPrivateUsage]
    )

    now = datetime.now(UTC)
    run = PipelineRun(
        id="pipe-prog",
        case_id="case-prog",
        account_id="acc-1",
        stages=[{"kind": "fraud_pre_check"}, {"kind": "published_idp_workflow"}],
        status="queued",
        created_at=now,
    )

    _set_active_stage(run, 0, now)
    assert run.current_stage_index == 0
    assert run.current_stage_kind == "fraud_pre_check"
    assert run.stage_started_at == now

    later = now + timedelta(seconds=12)
    _set_active_stage(run, 1, later)
    assert run.current_stage_index == 1
    assert run.current_stage_kind == "published_idp_workflow"
    assert run.stage_started_at == later

    _set_active_stage(run, 2, later)
    assert run.current_stage_index is None
    assert run.current_stage_kind is None
    assert run.stage_started_at is None
