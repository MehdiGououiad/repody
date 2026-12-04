"""Read a source from object storage and verify its immutable reference."""

import hashlib

from repody_common.contracts import ArtifactRef
from repody_common.storage import ObjectBucketNotAllowedError, ObjectTooLargeError

from repody.app.errors import AppError
from repody.infra.storage import Store


async def read_verified_source(store: Store, source: ArtifactRef, *, max_bytes: int) -> bytes:
    if source.byte_size > max_bytes:
        raise AppError(413, "IDP stage documents exceed the upload size limit.")
    try:
        data = await store.get_bytes(source.storage_key, bucket=source.bucket, max_bytes=max_bytes)
    except ObjectTooLargeError as exc:
        raise AppError(413, "IDP stage documents exceed the upload size limit.") from exc
    except ObjectBucketNotAllowedError as exc:
        raise AppError(422, str(exc)) from exc
    if hashlib.sha256(data).hexdigest() != source.sha256.lower():
        raise AppError(422, f"Artifact {source.artifact_id} SHA-256 mismatch.")
    return data
