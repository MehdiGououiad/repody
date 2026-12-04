"""Core-owned Fraud Shield scan submission and report routes (ADR 014)."""

import json
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)

from repody_common.contracts import FraudSeverity
from repody_core.api.cases import MAX_CASE_BYTES, MAX_CASE_FILES, detect_upload_mime
from repody_core.api.deps import DispatcherDep, EntitlementDep, StoreDep, require
from repody_core.app import cases as app_cases
from repody_core.app import fraud as app_fraud
from repody_core.infra.auth import CoreUser
from repody_core.infra.storage import S3CaseStorage, get_case_storage
from repody_core.schemas.cases import MAX_INPUT_PAYLOAD_BYTES
from repody_core.schemas.fraud import (
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudScanJobResponse,
)

router = APIRouter(prefix="/fraud", tags=["fraud"])


def _parse_extracted_json(raw: str | None) -> dict[str, Any] | None:
    if raw is None or not raw.strip():
        return None
    if len(raw.encode()) > MAX_INPUT_PAYLOAD_BYTES:
        raise HTTPException(422, f"extracted_data is larger than {MAX_INPUT_PAYLOAD_BYTES} bytes.")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, "extracted_data must be valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(422, "extracted_data must be a JSON object.")
    return parsed


@router.post(
    "/scans",
    status_code=202,
    responses={
        413: {"description": "Uploaded files exceed the size limit."},
        415: {"description": "An uploaded file type is unsupported."},
        422: {"description": "Neither files nor valid extracted_data JSON were supplied."},
    },
    max_body_size=MAX_CASE_BYTES + 64 * 1024,  # NOSONAR(S930)
)
async def submit_fraud_scan(
    response: Response,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    storage: Annotated[S3CaseStorage, Depends(get_case_storage)],
    user: Annotated[CoreUser, require("case:write")],
    files: Annotated[list[UploadFile] | None, File(max_length=MAX_CASE_FILES)] = None,
    extracted_data: Annotated[str | None, Form()] = None,
    case_id: Annotated[str | None, Form(max_length=255)] = None,
    document_type: Annotated[str, Form(min_length=1, max_length=80)] = "generic",
    locale: Annotated[str | None, Form(max_length=35)] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
) -> FraudScanJobResponse:
    """Accept documents and/or extracted fields and run a single-stage Fraud Shield pipeline."""
    parsed_extracted = _parse_extracted_json(extracted_data)
    remaining = MAX_CASE_BYTES
    uploads: list[app_cases.SourceUpload] = []
    for file in files or []:
        data = await file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise HTTPException(413, "Scan documents exceed the 25 MB upload limit.")
        if not data:
            raise HTTPException(422, f"{file.filename or 'file'} is empty.")
        uploads.append(
            app_cases.SourceUpload(file.filename or "source", data, detect_upload_mime(data))
        )

    job = await app_fraud.submit_fraud_scan(
        store,
        dispatcher,
        entitlements,
        storage,
        actor_sub=user.subject,
        account_id=user.account,
        uploads=tuple(uploads),
        extracted_data=parsed_extracted,
        case_id=case_id.strip() if case_id and case_id.strip() else None,
        document_type=document_type,
        locale=locale.strip() if locale and locale.strip() else None,
        idempotency_key=idempotency_key,
        is_platform_admin=user.is_platform_admin,
    )
    response.headers["Location"] = f"/v1/fraud/scans/{job.id}"
    return job


@router.get("/scans/{job_id}")
async def get_fraud_scan_job(
    job_id: str,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> FraudScanJobResponse:
    """Read the status of a Fraud Shield scan job."""
    return await app_fraud.get_fraud_scan_job(store, job_id=job_id, account_id=user.account)


@router.get("/analyses")
async def list_fraud_analyses(
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
    severity: Annotated[FraudSeverity | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    requires_four_eyes: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FraudAnalysisListResponse:
    """List Fraud Shield reports stored in Core with severity and Four-Eyes facets."""
    return await app_fraud.list_fraud_analyses(
        store,
        account_id=user.account,
        severity=severity,
        q=q,
        requires_four_eyes=requires_four_eyes,
        limit=limit,
        offset=offset,
    )


@router.get("/analyses/{analysis_id}")
async def get_fraud_analysis(
    analysis_id: str,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> FraudAnalysisDetail:
    """Fetch a full explainable Fraud Shield report by analysis ID or pipeline ID."""
    return await app_fraud.get_fraud_analysis(
        store, analysis_id=analysis_id, account_id=user.account
    )


@router.get("/analyses/{analysis_id}/artifacts/{artifact_id}")
async def download_fraud_artifact(
    analysis_id: str,
    artifact_id: str,
    store: StoreDep,
    storage: Annotated[S3CaseStorage, Depends(get_case_storage)],
    user: Annotated[CoreUser, require("case:read")],
) -> Response:
    """Download a forensic heatmap, revision diff, or page preview artifact."""
    data, mime_type = await app_fraud.get_fraud_artifact_bytes(
        store,
        storage,
        analysis_id=analysis_id,
        artifact_id=artifact_id,
        account_id=user.account,
    )
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )
