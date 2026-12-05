"""Tests for durable pipeline API gating, orchestration, and Hatchet child stubs."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from hatchet_sdk import DesiredWorkerLabel
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from repody_common.contracts import (
    IDP_CAPPED_EXTRACT_TASK,
    IDP_EXTRACT_DOCUMENT_TASK,
    ArtifactRef,
    CaseRef,
    ExtractionMeta,
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
    IdpDocumentContext,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
    IdpStageInput,
    IdpStageOutput,
)
from repody_common.document_templates import DocumentDef
from repody_core.api.deps import get_dispatcher, get_entitlement_provider, get_store
from repody_core.app.pipelines import execute_pipeline_stages
from repody_core.app.ports import CaseArtifactStorage
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.infra.queue import (
    APPROVAL_DECIDED_EVENT,
    FRAUD_POST_VERIFY_TASK,
    FRAUD_PRE_CHECK_TASK,
    FRAUD_SCAN_TASK,
    IDP_STAGE_TASK,
    HatchetStageInvoker,
)
from repody_core.main import create_app
from repody_core.schemas.pipelines import (
    FourEyesGateStage,
    FraudPostVerifyStage,
    FraudPreCheckStage,
    IdpDocumentAssignment,
    IdpDocumentsStage,
    IdpPipelineStage,
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineStageRecord,
    PipelineTaskInput,
)
from repody_core.settings import get_settings
from repody_core.worker import wait_for_pipeline_approval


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

        # Licensed IDP stage dispatches cleanly and records hash-chained audit event.
        started = await client.post(
            f"/v1/cases/{case_id}/pipelines",
            headers={"X-Dev-User": "alice-maker"},
            json={"stages": [{"kind": "idp", "workflow_id": "wf-invoices"}]},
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


class _FakeStageInvoker:
    def __init__(
        self,
        *,
        critical_pre_check: bool = False,
        pre_check_needs_review: bool = False,
        post_verify_reuses_pre_check: bool = False,
        idp_outcome: Literal["passed", "warning", "failed"] = "passed",
    ) -> None:
        self.calls: list[str] = []
        self.post_verify_inputs: list[FraudPostVerifyInput] = []
        self._critical = critical_pre_check
        self._pre_review = pre_check_needs_review
        self._reuse = post_verify_reuses_pre_check
        self._idp_outcome: Literal["passed", "warning", "failed"] = idp_outcome

    async def run_fraud_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        self.calls.append("fraud_pre_check")
        return FraudPreCheckOutput(
            analysis_id="frd-pre-1",
            risk_score=95 if self._critical else 5,
            severity="critical" if self._critical else "clean",
            short_circuit_recommended=self._critical,
            requires_four_eyes=self._pre_review,
        )

    async def run_idp(self, payload: IdpStageInput) -> IdpStageOutput:
        self.calls.append("idp")
        return IdpStageOutput(
            idp_run_id="run-idp-1",
            outcome=self._idp_outcome,
            extracted_data={"Invoice": {"total": 100}},
            document_context={
                "Invoice": IdpDocumentContext(
                    document_type="Invoice", locale="en-GB", second_read="agreed"
                )
            },
            pages_processed=1,
        )

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
        pytest.fail("Legacy IDP workflows should not invoke the per-document task.")

    async def run_fraud_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        self.calls.append("fraud_post_verify")
        self.post_verify_inputs.append(payload)
        return FraudPostVerifyOutput(
            analysis_id="frd-pre-1" if self._reuse else "frd-post-1",
            risk_score=10,
            severity="low",
            requires_four_eyes=True,
        )

    async def run_fraud_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        self.calls.append("fraud_scan")
        return FraudScanOutput(
            analysis_id="frd-scan-1",
            risk_score=22,
            severity="low",
            document_type=payload.document_type,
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
        IdpDocumentExtraction(fields={"amount": 120}, meta=ExtractionMeta(second_read="agreed"))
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
    invoker = _FakeStageInvoker()
    extract = AsyncMock(
        return_value=[
            IdpExtractDocumentOutput(report=report, pages_processed=1, requires_review=True)
        ]
    )
    monkeypatch.setattr(invoker, "extract_documents", extract)
    records: list[PipelineStageRecord] = []

    async def persist(result: PipelineStageRecord) -> None:
        records.append(result)

    approvals: list[str | None] = []

    async def approve(request: PipelineApprovalRequest) -> PipelineApprovalState:
        assert records[0].generated_artifacts == [report]
        assert request.initial_payload is not None
        assert request.initial_payload["idp_report_ids"] == ["report"]
        assert request.initial_payload["extracted_data"] == {"letter_1": {"amount": 120}}
        approvals.append(request.stage_name)
        return PipelineApprovalState(status="approved")

    result = await execute_pipeline_stages(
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
        on_stage_result=persist,
        storage=core_storage,
    )

    assert result["status"] == "completed"
    assert records[0].status == "warning"
    assert approvals == ["idp_review", "fraud_post_verify"]
    [verification] = invoker.post_verify_inputs
    assert verification.extracted_data == {"letter_1": {"amount": 120}}
    assert verification.document_context == {
        "letter_1": IdpDocumentContext(document_type="Letter", locale="en-GB", second_read="agreed")
    }
    extract.assert_awaited_once_with(
        [IdpExtractDocumentInput(account_id="account-1", source=source, template=template)],
        stage_id="pipe-1:0",
    )


async def test_execute_pipeline_short_circuits_on_critical_fraud() -> None:
    invoker = _FakeStageInvoker(critical_pre_check=True)
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-1",
            case=CaseRef(case_id="case-1"),
            stages=[
                FraudPreCheckStage(short_circuit_on_critical=True),
                IdpPipelineStage(workflow_id="wf-1"),
                FraudPostVerifyStage(),
                FourEyesGateStage(approval_id="apr-1"),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == "short_circuited"
    assert invoker.calls == ["fraud_pre_check"]
    assert waits == []


async def test_execute_pipeline_chains_data_across_all_stages() -> None:
    invoker = _FakeStageInvoker(critical_pre_check=False)
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-2",
            case=CaseRef(case_id="case-2"),
            stages=[
                FraudPreCheckStage(),
                IdpPipelineStage(workflow_id="wf-1"),
                FraudPostVerifyStage(),
                FourEyesGateStage(approval_id="apr-2"),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == "completed"
    assert invoker.calls == ["fraud_pre_check", "idp", "fraud_post_verify"]
    assert waits == ["pipe-2:review:2", "apr-2"]
    assert invoker.post_verify_inputs[0].pre_check_analysis_id == "frd-pre-1"
    assert invoker.post_verify_inputs[0].extracted_data == {"Invoice": {"total": 100}}
    assert invoker.post_verify_inputs[0].document_context == {
        "Invoice": IdpDocumentContext(document_type="Invoice", locale="en-GB", second_read="agreed")
    }


@pytest.mark.parametrize("status", ["rejected", "returned_to_maker", "timed_out", "invalid"])
async def test_only_approval_can_advance_to_next_stage(status: str) -> None:
    invoker = _FakeStageInvoker()

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        return PipelineApprovalState.model_validate({"status": status})

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-3",
            case=CaseRef(case_id="case-3"),
            stages=[FourEyesGateStage(), IdpPipelineStage(workflow_id="wf-1")],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == status
    assert invoker.calls == []


class _FakeStub:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[Any, list[DesiredWorkerLabel] | None, str | None]] = []

    async def aio_run(
        self,
        payload: Any,
        *,
        wait_for_result: bool = True,
        child_key: str | None = None,
        desired_worker_labels: list[DesiredWorkerLabel] | None = None,
    ) -> Any:
        assert wait_for_result is True
        self.calls.append((payload, desired_worker_labels, child_key))
        if self.name == IDP_STAGE_TASK:
            return IdpStageOutput(idp_run_id="run-1", outcome="passed")
        if self.name == FRAUD_PRE_CHECK_TASK:
            return FraudPreCheckOutput(analysis_id="pre-1", risk_score=0, severity="clean")
        if self.name == FRAUD_SCAN_TASK:
            return FraudScanOutput(analysis_id="scan-1", risk_score=0, severity="clean")
        return FraudPostVerifyOutput(
            analysis_id="post-1",
            risk_score=0,
            severity="clean",
            requires_four_eyes=False,
        )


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


async def test_hatchet_stage_invoker_routes_to_expected_pools() -> None:
    fake = _FakeHatchet()
    invoker = HatchetStageInvoker(fake)  # type: ignore[arg-type]

    case = CaseRef(case_id="case-pool")
    await invoker.run_fraud_pre_check(
        FraudPreCheckInput(case=case, artifacts=[], stage_id="pipe:0")
    )
    await invoker.run_idp(
        IdpStageInput(case=case, workflow_id="wf-1", artifacts=[], stage_id="pipe:1")
    )
    await invoker.run_fraud_post_verify(
        FraudPostVerifyInput(case=case, artifacts=[], stage_id="pipe:2")
    )
    await invoker.run_fraud_scan(FraudScanInput(case=case, artifacts=[], stage_id="pipe:3"))

    assert set(fake.stubs.registered) == {
        IDP_CAPPED_EXTRACT_TASK,
        IDP_EXTRACT_DOCUMENT_TASK,
        IDP_STAGE_TASK,
        FRAUD_PRE_CHECK_TASK,
        FRAUD_POST_VERIFY_TASK,
        FRAUD_SCAN_TASK,
    }
    assert fake.stubs.registered[IDP_STAGE_TASK].calls[0][1] == [
        DesiredWorkerLabel(key="pool", value="idp", required=True),
    ]
    assert fake.stubs.registered[FRAUD_PRE_CHECK_TASK].calls[0][1] == [
        DesiredWorkerLabel(key="pool", value="fraud", required=True),
    ]
    assert fake.stubs.registered[FRAUD_POST_VERIFY_TASK].calls[0][1] == [
        DesiredWorkerLabel(key="pool", value="fraud", required=True),
    ]
    assert fake.stubs.registered[FRAUD_SCAN_TASK].calls[0][1] == [
        DesiredWorkerLabel(key="pool", value="fraud", required=True),
    ]

    assert fake.stubs.registered[FRAUD_PRE_CHECK_TASK].calls[0][2] == "pipe:0"
    assert fake.stubs.registered[IDP_STAGE_TASK].calls[0][2] == "pipe:1"
    assert fake.stubs.registered[FRAUD_POST_VERIFY_TASK].calls[0][2] == "pipe:2"
    assert fake.stubs.registered[FRAUD_SCAN_TASK].calls[0][2] == "pipe:3"


class _FakeDurableContext:
    """A clock that a wait advances to its first condition: the next event, or its sleep."""

    def __init__(self, start: datetime, events_after: list[timedelta] | None = None) -> None:
        self.now = start
        self.events_after = list(events_after or [])
        self.waits: list[Any] = []

    async def aio_now(self) -> datetime:
        return self.now

    async def aio_wait_for(self, signal_key: str, condition: Any) -> dict[str, Any]:
        self.waits.append((signal_key, condition))
        sleep, _event = condition.conditions
        event = self.events_after.pop(0) if self.events_after else None
        self.now += min(sleep.duration, event) if event is not None else sleep.duration
        return {}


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
    assert event.consider_events_since == start  # a decision pushed during the read still counts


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
    request = PipelineApprovalRequest(approval_id="apr-3", case_id="case-3")

    state = await wait_for_pipeline_approval(request, ctx, reader, timedelta(hours=72))  # type: ignore[arg-type]

    assert state.status == "rejected"
    second_sleep = ctx.waits[1][1].conditions[0]
    assert second_sleep.duration == timedelta(hours=71)  # what is left of the same deadline


async def test_approval_wait_times_out_at_the_deadline() -> None:
    ctx = _FakeDurableContext(datetime(2026, 12, 1, tzinfo=UTC))
    reader = _FakeApprovalReader([PipelineApprovalState(status="waiting_checker")] * 2)
    request = PipelineApprovalRequest(approval_id="apr-2", case_id="case-2")

    state = await wait_for_pipeline_approval(request, ctx, reader, timedelta(minutes=40))  # type: ignore[arg-type]

    assert state.status == "timed_out"
    assert [condition.conditions[0].duration for _, condition in ctx.waits] == [
        timedelta(minutes=40)
    ]


async def test_a_pre_check_that_needs_review_opens_a_gate_before_extraction() -> None:
    invoker = _FakeStageInvoker(pre_check_needs_review=True)
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-pre",
            case=CaseRef(case_id="case-pre"),
            stages=[FraudPreCheckStage(), IdpPipelineStage(workflow_id="wf-1")],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == "completed"
    assert waits == ["pipe-pre:review:0"]
    assert invoker.calls == ["fraud_pre_check", "idp"]


async def test_one_review_when_post_verify_returns_the_pre_check_analysis() -> None:
    invoker = _FakeStageInvoker(pre_check_needs_review=True, post_verify_reuses_pre_check=True)
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-once",
            case=CaseRef(case_id="case-once"),
            stages=[
                FraudPreCheckStage(),
                IdpPipelineStage(workflow_id="wf-1"),
                FraudPostVerifyStage(),
            ],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert waits == ["pipe-once:review:0"]


async def test_an_idp_warning_is_reviewed_before_the_run_can_finish() -> None:
    invoker = _FakeStageInvoker(idp_outcome="warning")
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn",
            case=CaseRef(case_id="case-warn"),
            stages=[IdpPipelineStage(workflow_id="wf-1")],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert waits == ["pipe-warn:review:0"]
    assert result["status"] == "completed"


async def test_an_idp_warning_is_reviewed_once_at_a_later_explicit_gate() -> None:
    invoker = _FakeStageInvoker(idp_outcome="warning")
    waits: list[str] = []

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        waits.append(request.approval_id)
        return PipelineApprovalState(status="approved")

    await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn2",
            case=CaseRef(case_id="case-warn2"),
            stages=[IdpPipelineStage(workflow_id="wf-1"), FourEyesGateStage(approval_id="apr-9")],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert waits == ["apr-9"]


async def test_a_rejected_idp_warning_ends_the_run_rejected() -> None:
    invoker = _FakeStageInvoker(idp_outcome="warning")

    async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
        return PipelineApprovalState(status="rejected")

    result = await execute_pipeline_stages(
        PipelineTaskInput(
            pipeline_run_id="pipe-warn3",
            case=CaseRef(case_id="case-warn3"),
            stages=[IdpPipelineStage(workflow_id="wf-1"), FraudPostVerifyStage()],
        ),
        invoker=invoker,
        wait_for_approval=wait_for_approval,
    )
    assert result["status"] == "rejected"
    assert invoker.calls == ["idp"]
