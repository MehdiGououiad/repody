"""Core-owned Fraud Shield scan submission and report routes (ADR 002)."""

import json
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
)

from repody_common.contracts import FraudSeverity
from repody_core.api.cases import (
    MAX_CASE_FILES,
    MAX_MULTIPART_BODY_BYTES,
    STORAGE_UNAVAILABLE,
    read_case_uploads,
)
from repody_core.api.deps import DispatcherDep, EntitlementDep, StorageDep, StoreDep, require
from repody_core.app import fraud as app_fraud
from repody_core.domain.identity import CoreUser
from repody_core.schemas.cases import MAX_INPUT_PAYLOAD_BYTES
from repody_core.schemas.fraud import (
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudScanJobResponse,
)

FRAUD_LIMIT_RESPONSE = {
    "description": "Hourly fraud scan limit reached for this account.",
    "headers": {
        "Retry-After": {
            "description": "Seconds until capacity is available.",
            "schema": {"type": "integer", "minimum": 1},
        }
    },
}

router = APIRouter(prefix="/fraud", tags=["fraud"])
ResourceId = Annotated[str, Path(min_length=1, max_length=128)]


def _parse_extracted_json(raw: str | None) -> dict[str, Any] | None:
    if raw is None or not raw.strip():
        return None
    if len(raw.encode()) > MAX_INPUT_PAYLOAD_BYTES:
        raise HTTPException(422, f"extracted_data is larger than {MAX_INPUT_PAYLOAD_BYTES} bytes.")
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "extracted_data must be valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(422, "extracted_data must be a JSON object.")
    return parsed


@router.post(
    "/scans",
    status_code=202,
    responses={
        503: STORAGE_UNAVAILABLE,
        429: FRAUD_LIMIT_RESPONSE,
        409: {"description": "The original submission predates request verification."},
        413: {"description": "Uploaded files exceed the size limit."},
        415: {"description": "An uploaded file type is unsupported."},
        422: {"description": "Invalid scan input or Idempotency-Key reused with different inputs."},
    },
    max_body_size=MAX_MULTIPART_BODY_BYTES,  # NOSONAR(S930)
)
async def submit_fraud_scan(
    response: Response,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    storage: StorageDep,
    user: Annotated[CoreUser, require("case:write")],
    files: Annotated[list[UploadFile] | None, File(max_length=MAX_CASE_FILES)] = None,
    extracted_data: Annotated[str | None, Form()] = None,
    case_id: Annotated[str | None, Form(max_length=255)] = None,
    document_type: Annotated[str, Form(min_length=1, max_length=80)] = "generic",
    locale: Annotated[str | None, Form(max_length=35)] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
) -> FraudScanJobResponse:
    """Scan uploaded documents or reuse source documents already attached to a case."""
    parsed_extracted = _parse_extracted_json(extracted_data)
    uploads = await read_case_uploads(files or [])

    job = await app_fraud.submit_fraud_scan(
        store,
        dispatcher,
        entitlements,
        storage,
        actor_sub=user.subject,
        account_id=user.account,
        uploads=uploads,
        extracted_data=parsed_extracted,
        case_id=case_id.strip() if case_id and case_id.strip() else None,
        document_type=document_type,
        locale=locale.strip() if locale and locale.strip() else None,
        idempotency_key=idempotency_key,
        is_platform_admin=user.is_platform_admin,
    )
    # Relative reference resolves cleanly behind both direct Core URLs and the web proxy.
    response.headers["Location"] = f"scans/{job.id}"
    return job


@router.get("/scans/{job_id}")
async def get_fraud_scan_job(
    job_id: ResourceId,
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
    q: Annotated[str | None, Query(max_length=256)] = None,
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
    analysis_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> FraudAnalysisDetail:
    """Fetch a full explainable Fraud Shield report by analysis ID or pipeline ID."""
    return await app_fraud.get_fraud_analysis(
        store, analysis_id=analysis_id, account_id=user.account
    )


@router.get("/analyses/{analysis_id}/artifacts/{artifact_id}", responses={503: STORAGE_UNAVAILABLE})
async def download_fraud_artifact(
    analysis_id: ResourceId,
    artifact_id: ResourceId,
    store: StoreDep,
    storage: StorageDep,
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
            "Content-Disposition": "inline",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )
