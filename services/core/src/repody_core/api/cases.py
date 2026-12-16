"""Domain-agnostic cases and artifact download API routes."""

from datetime import UTC, datetime
from pathlib import Path as FilePath
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, HTTPException, Path, Query, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import StringConstraints, ValidationError
from starlette.background import BackgroundTask

from repody_common.contracts import MAX_CASE_FILES
from repody_core.api.deps import StorageDep, StoreDep, require
from repody_core.app import cases as app_cases
from repody_core.app.case_export import CaseSelection, ExportLanguage, write_case_export
from repody_core.domain.errors import CoreError
from repody_core.domain.identity import CoreUser
from repody_core.schemas.cases import (
    MAX_INPUT_PAYLOAD_BYTES,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CreateCaseRequest,
    SimilarCase,
)

router = APIRouter(prefix="/cases", tags=["cases"])
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STORAGE_UNAVAILABLE = {
    "description": "Document storage is temporarily unavailable.",
    "headers": {
        "Retry-After": {
            "description": "Seconds to wait before retrying.",
            "schema": {"type": "integer", "minimum": 1},
        }
    },
}
MAX_CASE_BYTES = 25 * 1024 * 1024
MAX_MULTIPART_BODY_BYTES = MAX_CASE_BYTES + MAX_INPUT_PAYLOAD_BYTES + 128 * 1024
ResourceId = Annotated[str, Path(min_length=1, max_length=128)]
CaseKey = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None,
    Header(alias="Idempotency-Key"),
]


def detect_upload_mime(data: bytes, name: str) -> str:
    """Validate uploaded document magic bytes (PDF, PNG, JPEG, WebP)."""
    for prefix, kind in (
        (b"%PDF-", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
    ):
        if data.startswith(prefix):
            return kind
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise CoreError(
        415,
        "Upload a PDF, PNG, JPEG, or WebP document.",
        code="file_type",
        params={"name": name},
    )


async def read_case_uploads(files: list[UploadFile]) -> tuple[app_cases.SourceUpload, ...]:
    remaining = MAX_CASE_BYTES
    uploads = []
    for file in files:
        name = file.filename or "source"
        data = await file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise CoreError(
                413,
                "Case documents exceed the 25 MB upload limit.",
                code="files_too_large",
                params={"limit": MAX_CASE_BYTES // 1024**2},
            )
        if not data:
            raise CoreError(
                422, "Uploaded file is empty.", code="file_empty", params={"name": name}
            )
        uploads.append(app_cases.SourceUpload(name, data, detect_upload_mime(data, name)))
    return tuple(uploads)


@router.get("")
async def list_cases(
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
    status: Annotated[
        list[CaseStatus] | None, Query(description="Any of these; all cases without it.")
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=256, description="Text of its reference, id or extracted values."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CaseListResponse:
    """List cases scoped to the caller's account ordered newest first."""
    return await app_cases.list_cases(
        store,
        account_id=user.account,
        statuses=status or (),
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/export",
    response_class=FileResponse,
    responses={200: {"content": {EXCEL: {}}, "description": "The workbook."}},
)
async def export_cases(
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
    status: Annotated[
        list[CaseStatus] | None, Query(description="Any of these; all cases without it.")
    ] = None,
    q: Annotated[str | None, Query(max_length=256)] = None,
    language: ExportLanguage = "en",
) -> FileResponse:
    """The cases of a list with every value read from their documents, as an Excel workbook."""
    folder = TemporaryDirectory(prefix="repody-export-")
    try:
        path = FilePath(folder.name) / "cases.xlsx"
        selection = CaseSelection(user.account, tuple(status or ()), (q or "").strip() or None)
        count = await write_case_export(store, selection, path, language=language)
        await store.record_case_export(account=user.account, actor_sub=user.subject, cases=count)
    except BaseException:
        folder.cleanup()
        raise
    return FileResponse(
        path,
        media_type=EXCEL,
        filename=f"repody-{datetime.now(UTC):%Y-%m-%d}.xlsx",
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(folder.cleanup),
    )


@router.post("", status_code=201)
async def create_case(
    body: CreateCaseRequest,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:write")],
    idempotency_key: CaseKey = None,
) -> CaseResponse:
    """Create a domain-agnostic case (supports zero-document payloads)."""
    return await app_cases.create_case(
        store,
        actor_sub=user.subject,
        account_id=user.account,
        request=body,
        idempotency_key=idempotency_key,
        is_platform_admin=user.is_platform_admin,
    )


@router.get("/{case_id}")
async def get_case(
    case_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> CaseResponse:
    """Retrieve a case scoped to the caller's account."""
    return await app_cases.get_case(store, case_id=case_id, account_id=user.account)


@router.get("/{case_id}/similar")
async def list_similar_cases(
    case_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> list[SimilarCase]:
    """The last 5 other cases with the same document: the same file, or the same values."""
    return await store.similar_cases(case_id, account=user.account, limit=5)


@router.delete("/{case_id}", status_code=204)
async def delete_case(
    case_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:delete")],
) -> None:
    """Delete a case, its documents and everything read from them. This cannot be undone.

    A run still in progress is stopped. The files are removed in the background within minutes;
    the audit trail keeps who deleted the case, when, and the documents' hashes.
    """
    await store.delete_case(case_id, account=user.account, actor_sub=user.subject)


@router.get("/{case_id}/artifacts/{artifact_id}", responses={503: STORAGE_UNAVAILABLE})
async def download_case_artifact(
    case_id: ResourceId,
    artifact_id: ResourceId,
    store: StoreDep,
    storage: StorageDep,
    user: Annotated[CoreUser, require("case:read")],
) -> Response:
    """Download a source or module-generated artifact attached to a case."""
    data, mime_type = await app_cases.get_case_artifact_bytes(
        store,
        storage,
        case_id=case_id,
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


@router.post(
    "/with-files",
    status_code=201,
    responses={
        503: STORAGE_UNAVAILABLE,
        413: {"description": "Case documents or multipart body exceed the size limit."},
        415: {"description": "A document type is unsupported."},
        422: {"description": "Case metadata or the multipart fields are invalid."},
    },
    # FastAPI's documented route limit bounds the request before multipart parsing.
    max_body_size=MAX_MULTIPART_BODY_BYTES,  # NOSONAR(S930)
)
async def upload_case(
    case: Annotated[str, Form()],
    files: Annotated[list[UploadFile], File(min_length=1, max_length=MAX_CASE_FILES)],
    store: StoreDep,
    storage: StorageDep,
    user: Annotated[CoreUser, require("case:write")],
    idempotency_key: CaseKey = None,
) -> CaseResponse:
    """Create a case and store its source documents in the configured bucket."""
    try:
        request = CreateCaseRequest.model_validate_json(case)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid case metadata.") from exc
    return await app_cases.create_case(
        store,
        actor_sub=user.subject,
        account_id=user.account,
        request=request,
        idempotency_key=idempotency_key,
        uploads=await read_case_uploads(files),
        storage=storage,
        is_platform_admin=user.is_platform_admin,
    )
