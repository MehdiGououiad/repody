"""Identify retries before uploading files or reserving pipeline credits."""

import hashlib
import json
from typing import TYPE_CHECKING

from repody_core.app.ports import SubmissionLookup
from repody_core.domain.errors import InvalidInputError
from repody_core.domain.submission import SubmissionIdentity
from repody_core.schemas.pipelines import PipelineKind, PipelineRunResponse

if TYPE_CHECKING:
    from repody_core.app.cases import SourceUpload


def scoped_key(operation: str, account: str | None, actor: str, key: str) -> str:
    return hashlib.sha256(json.dumps([operation, account, actor, key]).encode()).hexdigest()


def submission_identity(
    key: str | None, uploads: tuple[SourceUpload, ...], **options: object
) -> SubmissionIdentity | None:
    key = (key or "").strip()
    if not key:
        return None
    files = [(upload.file_name, upload.mime_type, upload.sha256) for upload in uploads]
    # Preserve large integer identifiers in extracted data without IEEE 754 rounding.
    try:
        encoded = json.dumps(
            {"files": files, "options": options},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (ValueError, RecursionError) as exc:
        raise InvalidInputError("Submission options must contain valid JSON.") from exc
    return SubmissionIdentity(key, hashlib.sha256(encoded.encode()).hexdigest())


async def find_pipeline_submission(
    store: SubmissionLookup,
    *,
    kind: PipelineKind,
    account: str | None,
    submission: SubmissionIdentity | None,
) -> PipelineRunResponse | None:
    if submission is None:
        return None
    return await store.find_pipeline_by_idempotency_key(
        kind=kind, account=account, submission=submission
    )
