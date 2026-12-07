"""S3-compatible object storage adapter for the ``repody_idp`` worker."""

from functools import lru_cache

from repody_common.storage import S3ObjectStore
from repody_idp.settings import get_settings


class S3ReportStorage:
    """IDP-scoped object storage adapter backed by ``S3ObjectStore``."""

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

    @property
    def bucket(self) -> str:
        return self._store.bucket

    async def ensure_bucket(self) -> None:
        await self._store.ensure_bucket()

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> str:
        return await self._store.put_bytes(key, data, content_type)

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        return await self._store.get_bytes(key, bucket=bucket, max_bytes=max_bytes)


@lru_cache
def get_s3_storage() -> S3ReportStorage:
    """Return cached S3 storage adapter."""
    return S3ReportStorage()
