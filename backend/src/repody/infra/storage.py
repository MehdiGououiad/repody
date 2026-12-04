"""Configure the shared S3 adapter for IDP and expose its test seam."""

from functools import lru_cache
from typing import BinaryIO, Protocol

import structlog
from repody_common.storage import S3ObjectStore

from repody.settings import get_settings

log = structlog.get_logger(__name__)


class Store(Protocol):
    async def put_file(self, key: str, file: BinaryIO, content_type: str) -> None: ...
    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes: ...
    async def delete_keys(self, keys: list[str]) -> list[dict[str, str]]: ...


_override: Store | None = None


@lru_cache
def _s3() -> S3ObjectStore:
    settings = get_settings()
    return S3ObjectStore(
        endpoint_url=settings.s3_endpoint_url,
        region=settings.s3_region,
        access_key=settings.s3_access_key,
        secret_key=settings.s3_secret_key.get_secret_value(),
        bucket=settings.s3_bucket,
        source_buckets=settings.s3_source_buckets,
    )


def get_store() -> Store:
    return _override or _s3()


async def delete_stored_objects(keys: list[str]) -> None:
    if errors := await get_store().delete_keys(keys):
        log.error(
            "storage_delete_failed",
            count=len(errors),
            codes=sorted({error.get("Code") or "Unknown" for error in errors}),
        )


def use_store(store: Store | None) -> None:
    """Swap the store (tests use an in-memory one; None restores S3)."""
    global _override
    _override = store
