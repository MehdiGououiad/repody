"""S3-compatible object storage adapter for ``repody_fraud``."""

import re
from functools import lru_cache

from repody_common.storage import S3ObjectStore
from repody_fraud.schemas.analyses import evidence_storage_prefix
from repody_fraud.settings import get_settings


class S3ArtifactStorage:
    """Fraud-scoped object storage adapter backed by ``S3ObjectStore``."""

    def __init__(self) -> None:
        settings = get_settings()
        self._store = S3ObjectStore(
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key.get_secret_value(),
            bucket=settings.s3_bucket,
            source_buckets=settings.s3_source_buckets.split(","),
        )

    async def ensure_bucket(self) -> None:
        """Create the bucket if missing."""
        await self._store.ensure_bucket()

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await self._store.put_bytes(key, data, content_type)

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        return await self._store.get_bytes(key, bucket=bucket, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        """Remove a temporary object from the Fraud bucket."""
        await self._store.delete_key(key)

    async def delete_attempt_evidence(self, attempt_id: str) -> bool:
        """Delete one page from an abandoned attempt. Return whether the prefix is empty."""
        if re.fullmatch(r"frd-[0-9a-f]{32}", attempt_id) is None:
            raise ValueError("Invalid Fraud attempt ID.")
        return await self._store.delete_prefix_page(evidence_storage_prefix(attempt_id))


@lru_cache
def get_s3_storage() -> S3ArtifactStorage:
    """Return cached S3 storage adapter."""
    return S3ArtifactStorage()
