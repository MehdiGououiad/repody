"""Core-owned Fraud Shield scan submission and report read use cases (ADR 014)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from repody_common.contracts import FraudFinding, FraudSeverity
from repody_common.ports import EntitlementProvider
from repody_common.storage import ObjectAccessDeniedError, ObjectNotFoundError
from repody_core.app import cases as app_cases
from repody_core.app import pipelines as app_pipelines
from repody_core.app.ports import CaseArtifactStorage, CoreStore, PipelineDispatcher
from repody_core.domain.errors import (
    CoreError,
    DuplicatePipelineSubmissionError,
    ForbiddenError,
    NotFoundError,
)
from repody_core.schemas.cases import CreateCaseRequest, FileReuse
from repody_core.schemas.fraud import (
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudScanJobResponse,
)
from repody_core.schemas.pipelines import (
    FraudScanStage,
    PipelineRunResponse,
    StartPipelineRequest,
)
from repody_core.settings import get_settings


def _pipeline_to_scan_job(run: PipelineRunResponse) -> FraudScanJobResponse:
    analysis_id = next(
        (stage.analysis_id for stage in reversed(run.stage_results) if stage.analysis_id),
        None,
    )
    return FraudScanJobResponse(
        id=run.id,
        case_id=run.case_id,
        pipeline_id=run.id,
        status=run.status,
        analysis_id=analysis_id,
        error=run.error,
        created_at=run.created_at,
    )


async def _create_scan_case(
    store: CoreStore,
    storage: CaseArtifactStorage,
    *,
    actor_sub: str,
    account_id: str | None,
    uploads: tuple[app_cases.SourceUpload, ...],
    extracted_data: dict[str, Any] | None,
    external_ref: str | None,
    is_platform_admin: bool,
) -> Any:
    payload: dict[str, Any] = {"extracted_data": extracted_data} if extracted_data else {}
    return await app_cases.create_case(
        store,
        actor_sub=actor_sub,
        account_id=account_id,
        request=CreateCaseRequest(external_ref=external_ref, input_payload=payload),
        uploads=uploads,
        storage=storage,
        is_platform_admin=is_platform_admin,
        commit=False,
        record_audit=False,
    )


async def submit_fraud_scan(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    actor_sub: str,
    account_id: str | None,
    uploads: tuple[app_cases.SourceUpload, ...],
    extracted_data: dict[str, Any] | None = None,
    case_id: str | None = None,
    document_type: str = "generic",
    locale: str | None = None,
    idempotency_key: str | None = None,
    is_platform_admin: bool = False,
) -> FraudScanJobResponse:
    """Submit a Fraud Shield scan as a one-stage Core pipeline (ADR 014)."""
    if not entitlements.current().has_module("fraud"):
        raise ForbiddenError("Module 'fraud' is not enabled and licensed for this installation.")
    if not uploads and case_id is None:
        raise CoreError(422, "Provide a document file or a case with a source document.")

    case = (
        await app_cases.get_case(store, case_id=case_id, account_id=account_id)
        if case_id is not None and not uploads
        else None
    )
    clean_idem = (idempotency_key or "").strip() or None
    scan_account = case.account_id if case is not None else account_id
    existing = await app_pipelines.find_pipeline_submission(
        store, kind="fraud_scan", account=scan_account, idempotency_key=clean_idem
    )
    if existing is not None:
        return _pipeline_to_scan_job(existing)

    hourly_limit = get_settings().fraud_scans_per_hour
    if scan_account is not None and not is_platform_admin and hourly_limit > 0:
        recent_count = await store.count_recent_fraud_scans(
            account=scan_account,
            since=datetime.now(UTC) - timedelta(hours=1),
        )
        if recent_count >= hourly_limit:
            raise CoreError(429, "Hourly fraud scan limit reached for this account.")

    created_new_case = case is None
    if case is None:
        case = await _create_scan_case(
            store,
            storage,
            actor_sub=actor_sub,
            account_id=account_id,
            uploads=uploads,
            extracted_data=extracted_data,
            external_ref=case_id,
            is_platform_admin=is_platform_admin,
        )

    try:
        run, task_input = await app_pipelines.prepare_pipeline(
            store,
            entitlements,
            case_id=case.id,
            actor_sub=actor_sub,
            account_id=account_id,
            request=StartPipelineRequest(
                stages=[FraudScanStage(document_type=document_type, locale=locale)]
            ),
            kind="fraud_scan",
            idempotency_key=clean_idem,
            is_platform_admin=is_platform_admin,
            record_case_created_audit=created_new_case,
            case_artifact_count=len(case.artifacts),
        )
    except DuplicatePipelineSubmissionError as exc:
        if uploads:
            await app_cases.cleanup_source_uploads(storage, case)
        return _pipeline_to_scan_job(exc.existing)
    except Exception:
        if uploads:
            await app_cases.cleanup_source_uploads(storage, case)
        raise
    run = await app_pipelines.dispatch_prepared_pipeline(store, dispatcher, run, task_input)
    return _pipeline_to_scan_job(run)


async def get_fraud_scan_job(
    store: CoreStore,
    *,
    job_id: str,
    account_id: str | None,
) -> FraudScanJobResponse:
    run = await app_pipelines.get_pipeline(store, pipeline_id=job_id, account_id=account_id)
    return _pipeline_to_scan_job(run)


async def list_fraud_analyses(
    store: CoreStore,
    *,
    account_id: str | None,
    severity: FraudSeverity | None = None,
    q: str | None = None,
    requires_four_eyes: bool | None = None,
    limit: int = 25,
    offset: int = 0,
) -> FraudAnalysisListResponse:
    clean_q = q.strip() if q and q.strip() else None
    return await store.list_fraud_analyses(
        account=account_id,
        severity=severity,
        q=clean_q,
        requires_four_eyes=requires_four_eyes,
        limit=limit,
        offset=offset,
    )


FILE_REUSED_IN_OTHER_CASE = "FILE_REUSED_IN_OTHER_CASE"


def _file_reuse_finding(reuse: FileReuse) -> FraudFinding:
    count = len(reuse.other_case_ids)
    return FraudFinding(
        detector="core_file_reuse",
        code=FILE_REUSED_IN_OTHER_CASE,
        severity="medium",
        signal_class="corroborating",
        signal_family="file_reuse",
        confidence=1.0,
        title="Same file in another case",
        detail=(
            f"{reuse.filename} was also submitted in {count} other case"
            f"{'' if count == 1 else 's'} of this account: {', '.join(reuse.other_case_ids)}."
        ),
        source_artifact_id=reuse.artifact_id,
        evidence_data={"kind": "file_reuse", "other_case_ids": reuse.other_case_ids},
    )


async def get_fraud_analysis(
    store: CoreStore,
    *,
    analysis_id: str,
    account_id: str | None,
) -> FraudAnalysisDetail:
    """The stored analysis, plus a finding for each file other cases of its account also hold.

    Reuse is read when the analysis is, so a file submitted again later shows on both cases.
    Fraud keeps no state (ADR 015), so this cross-case check is Core's.
    """
    detail = await store.get_fraud_analysis(analysis_id, account=account_id)
    if detail is None:
        raise NotFoundError(f"Analysis {analysis_id} was not found.")
    reused = await store.find_reused_source_files(detail.case_id, account_id=detail.account_id)
    if not reused:
        return detail
    return detail.model_copy(
        update={"findings": [*detail.findings, *(_file_reuse_finding(r) for r in reused)]}
    )


async def get_fraud_artifact_bytes(
    store: CoreStore,
    storage: CaseArtifactStorage,
    *,
    analysis_id: str,
    artifact_id: str,
    account_id: str | None,
) -> tuple[bytes, str]:
    detail = await get_fraud_analysis(store, analysis_id=analysis_id, account_id=account_id)
    target = next((a for a in detail.generated_artifacts if a.artifact_id == artifact_id), None)
    if target is not None:
        try:
            data = await storage.get(
                target.storage_key,
                bucket=target.bucket,
                max_bytes=app_cases.MAX_ARTIFACT_READ_BYTES,
            )
        except ObjectNotFoundError as exc:
            raise NotFoundError(f"Artifact {artifact_id} was not found in storage.") from exc
        except ObjectAccessDeniedError as exc:
            raise ForbiddenError("Artifact storage access denied.") from exc
        except ValueError as exc:
            raise CoreError(400, str(exc)) from exc
        return data, target.mime_type
    return await app_cases.get_case_artifact_bytes(
        store,
        storage,
        case_id=detail.case_id,
        artifact_id=artifact_id,
        account_id=account_id,
    )
