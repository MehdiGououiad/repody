"""Domain-agnostic cases API routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import ValidationError

from repody_core.api.deps import StoreDep, require
from repody_core.app import cases as app_cases
from repody_core.infra.auth import CoreUser
from repody_core.infra.storage import S3CaseStorage, get_case_storage
from repody_core.schemas.cases import (
    CaseListResponse,
    CaseResponse,
    CaseStatusFilter,
    CreateCaseRequest,
)

router = APIRouter(prefix="/cases", tags=["cases"])
MAX_CASE_BYTES = 25 * 1024 * 1024
MAX_CASE_FILES = 20


def _upload_type(data: bytes) -> str:
    for prefix, kind in (
        (b"%PDF-", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"II*\0", "image/tiff"),
        (b"MM\0*", "image/tiff"),
    ):
        if data.startswith(prefix):
            return kind
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise HTTPException(415, "Upload a PDF, PNG, JPEG, TIFF, or WebP document.")


@router.get("")
async def list_cases(
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
    status: Annotated[CaseStatusFilter | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CaseListResponse:
    """List cases scoped to the caller's account ordered newest first."""
    return await app_cases.list_cases(
        store,
        account_id=user.account,
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post("", status_code=201)
async def create_case(
    body: CreateCaseRequest,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:write")],
) -> CaseResponse:
    """Create a domain-agnostic case (supports zero-document payloads)."""
    return await app_cases.create_case(
        store,
        actor_sub=user.subject,
        account_id=user.account,
        request=body,
    )


@router.get("/{case_id}")
async def get_case(
    case_id: str,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> CaseResponse:
    """Retrieve a case scoped to the caller's account."""
    return await app_cases.get_case(store, case_id=case_id, account_id=user.account)


@router.post(
    "/with-files",
    status_code=201,
    responses={
        413: {"description": "Case documents or multipart body exceed the size limit."},
        415: {"description": "A document type is unsupported."},
        422: {"description": "Case metadata or the multipart fields are invalid."},
    },
    # FastAPI's documented route limit bounds the request before multipart parsing.
    max_body_size=MAX_CASE_BYTES + 64 * 1024,  # NOSONAR(S930)
)
async def upload_case(
    case: Annotated[str, Form()],
    files: Annotated[list[UploadFile], File(min_length=1, max_length=MAX_CASE_FILES)],
    store: StoreDep,
    storage: Annotated[S3CaseStorage, Depends(get_case_storage)],
    user: Annotated[CoreUser, require("case:write")],
) -> CaseResponse:
    """Create a case and store its source documents in the configured bucket."""
    try:
        request = CreateCaseRequest.model_validate_json(case)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid case metadata.") from exc
    remaining = MAX_CASE_BYTES
    uploads = []
    for file in files:
        data = await file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise HTTPException(413, "Case documents exceed the 25 MB upload limit.")
        uploads.append(app_cases.SourceUpload(file.filename or "source", data, _upload_type(data)))
    return await app_cases.create_case(
        store,
        actor_sub=user.subject,
        account_id=user.account,
        request=request,
        uploads=tuple(uploads),
        storage=storage,
    )
