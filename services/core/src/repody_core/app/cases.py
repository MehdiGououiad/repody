"""Use cases for domain-agnostic cases, artifacts, and operational platform summaries."""

import hashlib
import re
from asyncio import CancelledError, to_thread
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

import structlog

from repody_common.contracts import MAX_CASE_FILES, ArtifactRef
from repody_common.entitlements import LicenseStatus
from repody_common.ids import new_id
from repody_common.storage import ObjectAccessDeniedError, ObjectNotFoundError
from repody_core.app.page_count import count_pages
from repody_core.app.ports import CaseArtifactStorage, CoreStore
from repody_core.app.submissions import scoped_key, submission_identity
from repody_core.domain.errors import (
    CommitUnconfirmedError,
    ConflictError,
    CoreError,
    ForbiddenError,
    NotFoundError,
)
from repody_core.schemas.audit import PlatformSummaryResponse
from repody_core.schemas.cases import (
    ArtifactCreate,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CreateCaseRequest,
)

log = structlog.get_logger(__name__)
MAX_ARTIFACT_READ_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True)
class SourceUpload:
    file_name: str
    data: bytes
    mime_type: str

    @cached_property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


async def cleanup_stored_keys(storage: CaseArtifactStorage, case_id: str, keys: list[str]) -> None:
    for key in keys:
        try:
            await storage.delete(key)
        except Exception:  # cleanup is best effort; the upload error is what matters
            log.warning("case_upload_cleanup_failed", case_id=case_id, key=key, exc_info=True)


async def store_source_uploads(
    storage: CaseArtifactStorage | None,
    case_id: str,
    uploads: tuple[SourceUpload, ...],
    *,
    folder: str = "",
) -> tuple[list[ArtifactCreate], list[str]]:
    """Return verified artifact metadata and uploaded keys, cleaning up on write error."""
    if not uploads:
        return [], []
    if storage is None:
        raise RuntimeError("Source document storage is not configured.")
    artifacts: list[ArtifactCreate] = []
    stored: list[str] = []
    try:
        for index, upload in enumerate(uploads):
            raw_name = upload.file_name.replace("\\", "/").rsplit("/", 1)[-1]
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip(".")[:120] or "source"
            key = f"cases/{case_id}/{folder}{index}/{safe_name}"
            # A failed PUT may have written the object before losing its response.
            stored.append(key)
            bucket = await storage.put(key, upload.data, upload.mime_type)
            artifacts.append(
                ArtifactCreate(
                    storage_key=key,
                    bucket=bucket,
                    sha256=upload.sha256,
                    mime_type=upload.mime_type,
                    byte_size=len(upload.data),
                    page_count=await to_thread(
                        count_pages, upload.data, upload.mime_type, raw_name
                    ),
                )
            )
    except (Exception, CancelledError):
        await cleanup_stored_keys(storage, case_id, stored)
        raise
    return artifacts, stored


_store_source_uploads = store_source_uploads


async def create_case(
    store: CoreStore,
    *,
    actor_sub: str,
    account_id: str | None,
    request: CreateCaseRequest,
    idempotency_key: str | None = None,
    uploads: tuple[SourceUpload, ...] = (),
    storage: CaseArtifactStorage | None = None,
    is_platform_admin: bool = False,
    commit: bool = True,
    record_audit: bool = True,
) -> CaseResponse:
    """Create a case with optional artifacts, JSON payload, or both."""
    if not is_platform_admin and request.artifacts:
        raise ForbiddenError("Upload case documents to attach them to a client case.")
    account = request.account_id if is_platform_admin else account_id
    submission = None
    if idempotency_key:
        submission = submission_identity(
            scoped_key("case", account, actor_sub, idempotency_key),
            uploads,
            case=request.model_dump(mode="json", exclude={"account_id"}),
        )
    if submission is not None:
        existing = await store.find_case_submission(
            account=account, actor_sub=actor_sub, submission=submission
        )
        if existing is not None:
            return existing
    case_id = new_id("case")
    uploaded_artifacts, uploaded_keys = await _store_source_uploads(storage, case_id, uploads)
    scoped_request = request.model_copy(
        update={
            "account_id": account,
            "artifacts": [*request.artifacts, *uploaded_artifacts],
        }
    )
    try:
        result = await store.create_case(
            case_id=case_id,
            actor_sub=actor_sub,
            request=scoped_request,
            submission=submission,
            commit=commit,
            record_audit=record_audit,
        )
    except CommitUnconfirmedError:
        raise
    except Exception:
        if storage is not None and uploaded_keys:
            await cleanup_stored_keys(storage, case_id, uploaded_keys)
        raise
    if result.id != case_id and storage is not None:
        await cleanup_stored_keys(storage, case_id, uploaded_keys)
    return result


async def change_documents(
    store: CoreStore,
    storage: CaseArtifactStorage,
    *,
    case: CaseResponse,
    actor_sub: str,
    replaces: list[str],
    uploads: tuple[SourceUpload, ...],
) -> tuple[dict[str, str], list[str], list[str]]:
    """Put the first uploads in the place of the documents ``replaces`` names, and add the others.

    In the caller's transaction. Returns the new document for each one replaced, the ones added,
    and the stored keys to remove if the transaction does not finish.
    """
    current = {artifact.id for artifact in case.artifacts if artifact.is_current_source}
    if len(set(replaces)) != len(replaces):
        raise CoreError(422, "Replace each document only once.")
    if not current.issuperset(replaces):
        raise CoreError(422, "Only a current document of this case can be replaced.")
    if len(current) + len(uploads) - len(replaces) > MAX_CASE_FILES:
        raise CoreError(422, f"A case holds at most {MAX_CASE_FILES} documents.")
    # Their own folder: the files already there keep their name and place.
    artifacts, stored = await _store_source_uploads(
        storage, case.id, uploads, folder=f"{new_id('change')}/"
    )
    try:
        replaced, added = await store.change_documents(
            case.id,
            actor_sub=actor_sub,
            replacements=dict(zip(replaces, artifacts, strict=False)),
            added=artifacts[len(replaces) :],
        )
    except Exception:
        await cleanup_stored_keys(storage, case.id, stored)
        raise
    return replaced, added, stored


async def cleanup_source_uploads(storage: CaseArtifactStorage, case: CaseResponse) -> None:
    """Remove objects stored for a new case when its transaction could not finish."""
    keys = [a.storage_key for a in case.artifacts if a.kind == "source_document"]
    await cleanup_stored_keys(storage, case.id, keys)


async def get_case(store: CoreStore, *, case_id: str, account_id: str | None) -> CaseResponse:
    """Fetch a case scoped to ``account_id`` (or raise 404)."""
    case = await store.get_case(case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} was not found.")
    return case


async def get_case_artifact_bytes(
    store: CoreStore,
    storage: CaseArtifactStorage,
    *,
    case_id: str,
    artifact_id: str,
    account_id: str | None,
) -> tuple[bytes, str]:
    """Download an authenticated case or module-generated artifact from S3."""
    artifact = await store.get_artifact(case_id, artifact_id, account=account_id)
    if artifact is None:
        raise NotFoundError(f"Artifact {artifact_id} was not found.")
    return await read_verified_artifact(storage, artifact)


async def read_verified_artifact(
    storage: CaseArtifactStorage, artifact: ArtifactCreate | ArtifactRef
) -> tuple[bytes, str]:
    """Read an already authorized object and verify it against its recorded receipt."""
    try:
        data = await storage.get(
            artifact.storage_key,
            bucket=artifact.bucket,
            max_bytes=MAX_ARTIFACT_READ_BYTES,
        )
    except ObjectNotFoundError as exc:
        raise NotFoundError("Artifact was not found in storage.") from exc
    except ObjectAccessDeniedError as exc:
        raise ForbiddenError("Artifact storage access denied.") from exc
    except ValueError as exc:
        raise CoreError(400, str(exc)) from exc
    if (
        len(data) != artifact.byte_size
        or hashlib.sha256(data).hexdigest() != artifact.sha256.lower()
    ):
        raise ConflictError("Stored artifact does not match the recorded evidence.")
    return data, artifact.mime_type


async def list_cases(
    store: CoreStore,
    *,
    account_id: str | None,
    statuses: Sequence[CaseStatus] = (),
    q: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> CaseListResponse:
    """List cases visible to ``account_id`` ordered newest first."""
    clean_q = q.strip() if q and q.strip() else None
    return await store.list_cases(
        account=account_id,
        statuses=statuses,
        q=clean_q,
        limit=limit,
        offset=offset,
    )


async def get_platform_summary(
    store: CoreStore,
    *,
    account_id: str | None,
    license_status: LicenseStatus,
) -> PlatformSummaryResponse:
    """Return operational case/approval/audit counts and verified license status."""
    counts = await store.get_platform_counts(account=account_id)
    return PlatformSummaryResponse(
        total_cases=counts.total_cases,
        pending_maker=counts.pending_maker,
        waiting_checker=counts.waiting_checker,
        approved=counts.approved,
        rejected=counts.rejected,
        resolved_cases=counts.resolved_cases,
        audit_events_total=counts.audit_events_total,
        license_status=license_status,
    )
