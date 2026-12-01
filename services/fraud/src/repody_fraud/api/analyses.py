"""Standalone and pipeline-accessible Fraud Shield HTTP routes."""

import json
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Response, UploadFile

from repody_common.contracts import FraudSeverity
from repody_fraud.api.deps import JobsDep, ServiceDep, require
from repody_fraud.infra.auth import FraudUser
from repody_fraud.schemas.analyses import AnalysisResponse, FraudAnalysisListResponse
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.schemas.jobs import ScanJobResponse
from repody_fraud.schemas.policy import normalize_locale
from repody_fraud.settings import get_settings

router = APIRouter(prefix="/analyses", tags=["analyses"])
alias_router = APIRouter(prefix="/fraud/analyses", tags=["analyses"])
MAX_ANALYSIS_FILES = 20
_FORM_OVERHEAD_BYTES = 256 * 1024


@router.get("")
@alias_router.get("", include_in_schema=False)
async def list_analyses(
    service: ServiceDep,
    user: Annotated[FraudUser, require("fraud:read")],
    severity: Annotated[FraudSeverity | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FraudAnalysisListResponse:
    """List Fraud Shield analyses scoped to the caller's account ordered newest first."""
    return await service.list_analyses(
        account_id=user.account,
        severity=severity,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    status_code=202,
    max_body_size=get_settings().max_upload_bytes + _FORM_OVERHEAD_BYTES,  # NOSONAR(S930)
    responses={
        409: {"description": "The idempotency key was already used with different scan input."},
        413: {"description": "Analysis upload exceeds the size limit."},
        422: {"description": "Invalid upload or JSON payload."},
    },
)
async def create_analysis(
    jobs: JobsDep,
    response: Response,
    user: Annotated[FraudUser, require("fraud:write")],
    files: Annotated[list[UploadFile], File(default_factory=list, max_length=MAX_ANALYSIS_FILES)],
    extracted_data: Annotated[str | None, Form()] = None,
    case_id: Annotated[str | None, Form()] = None,
    document_type: Annotated[str, Form()] = "generic",
    locale: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
) -> ScanJobResponse:
    """Accept uploaded PDF/image documents or structured fields for a queued fraud scan."""
    normalized_locale: str | None = None
    if locale is not None and locale.strip():
        normalized_locale = normalize_locale(locale)
        if normalized_locale is None:
            raise ValidationError("locale must be a valid BCP-47 tag (for example en-GB or fr-FR).")

    parsed_data: dict[str, Any] | None = None
    if extracted_data:
        try:
            loaded = json.loads(extracted_data)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"extracted_data must be valid JSON: {exc}") from None
        if not isinstance(loaded, dict):
            raise ValidationError("extracted_data JSON must be an object.")
        parsed_data = loaded

    blobs: list[tuple[str, bytes, str]] = []
    remaining = get_settings().max_upload_bytes
    for item in files:
        raw = await item.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            raise HTTPException(413, "Analysis documents exceed the total upload size limit.")
        mime = item.content_type or "application/octet-stream"
        blobs.append((item.filename or "document", raw, mime))

    job = await jobs.submit(
        files=blobs,
        extracted_data=parsed_data,
        account_id=user.account,
        case_id=case_id,
        document_type=document_type,
        locale=normalized_locale,
        idempotency_key=idempotency_key,
    )
    response.headers["Location"] = f"analyses/jobs/{job.id}"
    response.headers["Cache-Control"] = "no-store"
    return job


@router.get("/jobs/{job_id}")
async def get_analysis_job(
    job_id: str,
    jobs: JobsDep,
    response: Response,
    user: Annotated[FraudUser, require("fraud:read")],
) -> ScanJobResponse:
    """Fetch the state of a standalone scan in the caller's account."""
    response.headers["Cache-Control"] = "no-store"
    return await jobs.get(job_id, user.account)


@router.post("/jobs/{job_id}/cancel")
async def cancel_analysis_job(
    job_id: str,
    jobs: JobsDep,
    response: Response,
    user: Annotated[FraudUser, require("fraud:write")],
) -> ScanJobResponse:
    """Cancel a queued or running scan and return its current state."""
    response.headers["Cache-Control"] = "no-store"
    return await jobs.cancel(job_id, user.account)


@router.get("/{analysis_id}")
async def get_analysis(
    analysis_id: str,
    service: ServiceDep,
    user: Annotated[FraudUser, require("fraud:read")],
) -> AnalysisResponse:
    """Fetch an analysis report scoped to the caller's account."""
    return await service.get_analysis(analysis_id, account_id=user.account)


@router.get(
    "/{analysis_id}/artifacts/{artifact_id}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "Forensic evidence PNG."}},
)
async def get_artifact(
    analysis_id: str,
    artifact_id: str,
    service: ServiceDep,
    user: Annotated[FraudUser, require("fraud:read")],
) -> Response:
    """Download a forensic heatmap or PDF revision diff artifact."""
    data, mime_type = await service.get_artifact_bytes(
        analysis_id, artifact_id, account_id=user.account
    )
    return Response(
        data,
        media_type=mime_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )
